"""Drehgeber-Einheit (encoders.py): Rohwerte -> Ereignisse, Fehler ohne Absturz, Controller-Belegung."""
import time

import pytest

from pynth import encoders
from pynth.controller import ENC_DETENTS_FULL, Controller
from pynth.encoders import EncoderBinding, EncoderPoller, Unit, parse_units, wrap32
from pynth.params import ParamStore


class FakeBus:
    """Register der Einheit im Speicher; fail = so viele Lesezugriffe werfen OSError."""

    def __init__(self, bulk_ok=True):
        self.counters = [0] * 8
        self.buttons = [1] * 8              # 1 = losgelassen (Ruhewert wird erkannt)
        self.switch = 1                     # 1 = Ebene Baenke
        self.fail = 0
        self.bulk_ok = bulk_ok
        self.reads = 0

    def read(self, addr, reg, n):
        self.reads += 1
        if self.fail:
            self.fail -= 1
            raise OSError(110, "Connection timed out")
        if n > 4 and not self.bulk_ok:
            raise OSError(121, "Remote I/O error")
        if reg < 0x20:
            raw = b"".join(c.to_bytes(4, "little", signed=True) for c in self.counters)
            return raw[reg:reg + n]
        if 0x50 <= reg < 0x58:
            return bytes(self.buttons[reg - 0x50:reg - 0x50 + n])
        if reg == 0x60:
            return bytes([self.switch])
        raise AssertionError(hex(reg))

    def write(self, addr, reg, data):     # LEDs: hier egal
        pass

    def close(self):
        pass


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def make_poller(bus, units=((3, 0x41),), switch=False):
    """got sammelt die Ereignisse; Schalter-Ereignisse nur mit switch=True (jede erste Runde meldet eins)."""
    got = []
    clock = Clock()
    p = EncoderPoller(units, lambda u, ev: got.append((u.index, ev)) if switch or ev[0] != "switch" else None,
                      bus_factory=lambda n: bus, clock=clock)
    return p, got, clock


def test_parse_units():
    assert parse_units(None) is None                          # automatisch
    assert parse_units("0x41") == ((None, 0x41),)
    assert parse_units("3:0x41, 4:0x41") == ((3, 0x41), (4, 0x41))
    assert parse_units("off") == ()
    with pytest.raises(ValueError):
        parse_units("0x4c0")


def test_units_default_one_per_own_bus():
    have = {"/dev/i2c-1", "/dev/i2c-3", "/dev/i2c-4"}
    assert encoders.resolve_units(None, exists=have.__contains__) == ((3, 0x41), (4, 0x41))
    assert encoders.resolve_units(None, exists={"/dev/i2c-1"}.__contains__) == ((1, 0x41),)
    assert encoders.resolve_units(((None, 0x41), (5, 0x42)), bus=1, exists=have.__contains__) == ((1, 0x41), (5, 0x42))
    assert encoders.resolve_units(None, bus=1, exists=have.__contains__) == ((1, 0x41),)


def test_each_unit_reads_its_own_bus():
    buses = {3: FakeBus(), 4: FakeBus()}
    got = []
    p = EncoderPoller(((3, 0x41), (4, 0x41)), lambda u, ev: got.append((u.index, ev)) if ev[0] != "switch" else None,
                      bus_factory=buses.__getitem__, clock=Clock())
    p.poll_once()
    buses[4].counters[2] = 2
    p.poll_once()
    assert got == [(1, ("turn", 2, 2, False))]
    buses[4].fail = 1                                           # Encoder 2 haengt: Encoder 1 laeuft weiter
    buses[3].counters[0] = 2
    p.poll_once()
    assert got[-1] == (0, ("turn", 0, 2, False)) and not p.units[1].online


def test_wrap32_over_overflow():
    assert wrap32(-2 ** 31 - (2 ** 31 - 1)) == 1


def test_turn_press_switch_events():
    bus = FakeBus()
    p, got, _ = make_poller(bus, switch=True)
    p.poll_once()                            # erste Runde: nur die Schalterstellung (Ebene)
    assert got == [(0, ("switch", 1))]
    got.clear()
    bus.counters[2] = 4
    bus.switch = 0
    p.poll_once()
    assert got == [(0, ("turn", 2, 4, False)), (0, ("switch", 0))]
    got.clear()
    bus.buttons[0] = 0                       # druecken: sofort, nicht erst beim Loslassen
    p.poll_once()
    assert got == [(0, ("press", 0))]
    bus.buttons[0] = 1
    p.poll_once()
    assert got == [(0, ("press", 0)), (0, ("release", 0))]


def test_press_counts_even_if_knob_wobbles():
    bus = FakeBus()
    p, got, _ = make_poller(bus)
    p.poll_once()
    bus.buttons[1] = 0
    bus.counters[1] = -2                     # beim Druecken leicht verdreht
    p.poll_once()
    assert got == [(0, ("turn", 1, -2, True)), (0, ("press", 1))]


def test_errors_back_off_and_rebaseline_without_jump():
    bus = FakeBus()
    p, got, clock = make_poller(bus)
    p.poll_once()
    assert p.units[0].online
    bus.fail = 1
    p.poll_once()                            # Timeout: kein Absturz, Pause
    u = p.units[0]
    assert not u.online and u.retry_at > clock.t
    bus.counters[0] = 1000                   # Einheit neu gestartet o.ae.
    reads = bus.reads
    p.poll_once()                            # noch in der Pause: gar nicht lesen
    assert bus.reads == reads
    clock.t = u.retry_at
    p.poll_once()                            # wieder da: neu einlesen, nichts melden
    p.poll_once()
    assert u.online and got == []


def test_backoff_grows_and_is_capped():
    bus = FakeBus()
    bus.fail = 10 ** 6
    p, _, clock = make_poller(bus)
    waits = []
    for _ in range(12):
        p.poll_once()
        waits.append(p.units[0].retry_at - clock.t)
        clock.t = p.units[0].retry_at
    assert waits[0] == encoders.BACKOFF_START and waits[1] > waits[0]
    assert max(waits) == encoders.BACKOFF_MAX


def test_reads_only_small_single_registers():
    bus = FakeBus(bulk_ok=False)              # Lesen am Stueck haengt die Einheit auf: nie versuchen
    p, got, _ = make_poller(bus)
    p.poll_once()
    bus.counters[7] = 2
    p.poll_once()
    assert p.units[0].online and got == [(0, ("turn", 7, 2, False))]


def test_unit_ignores_huge_jump():
    u = Unit(0x41)
    u.update([0] * 8, bytes([1] * 8), 0)
    assert u.update([10 ** 6] + [0] * 7, bytes([1] * 8), 0) == []


def test_failing_unit_does_not_block_second_unit():
    class TwoBus(FakeBus):
        def read(self, addr, reg, n):
            if addr == 0x41:
                raise OSError(121, "Remote I/O error")
            return super().read(addr, reg, n)
    bus = TwoBus()
    p, got, _ = make_poller(bus, ((3, 0x41), (3, 0x42)))
    p.poll_once()
    bus.counters[0] = 2
    p.poll_once()
    assert got == [(1, ("turn", 0, 2, False))]


# ----------------------------- Controller -----------------------------
def ctrl(tmp_path):
    ps = ParamStore()
    return ps, Controller(ps, tmp_path / "controller.json")


def test_nudge_relative_and_faster_when_turned_fast(tmp_path):
    ps, c = ctrl(tmp_path)
    ps.set("mix.osc1", 0.5)
    c.nudge_param("mix.osc1", 6)
    assert ps.values["mix.osc1"] == pytest.approx(0.5 + 6 / ENC_DETENTS_FULL)
    c.nudge_param("mix.osc1", -6, accel=3)
    assert ps.values["mix.osc1"] == pytest.approx(0.5 - 12 / ENC_DETENTS_FULL)
    c.nudge_param("mix.osc1", -1000)
    assert ps.values["mix.osc1"] == 0.0


def test_nudge_follows_changes_from_elsewhere(tmp_path):
    ps, c = ctrl(tmp_path)
    c.nudge_param("mix.osc1", 3)
    ps.set("mix.osc1", 0.9)                  # Web-UI oder Preset
    c.nudge_param("mix.osc1", 3)
    assert ps.values["mix.osc1"] == pytest.approx(0.9 + 3 / ENC_DETENTS_FULL)


def test_nudge_steps_choices_one_per_detent(tmp_path):
    ps, c = ctrl(tmp_path)
    ps.set("osc1.wave", "sine")
    c.nudge_param("osc1.wave", 0.5)          # halbe Raste: noch nichts
    assert ps.values["osc1.wave"] == "sine"
    c.nudge_param("osc1.wave", 0.5)
    assert ps.values["osc1.wave"] == "saw"
    c.nudge_param("osc1.wave", 10)
    assert ps.values["osc1.wave"] == "triangle"
    c.nudge_param("osc1.octave", -1)
    assert ps.values["osc1.octave"] == -1


def test_missing_bus_backs_off_quietly():
    def no_bus(n):
        raise FileNotFoundError(2, "No such file or directory", f"/dev/i2c-{n}")
    p = EncoderPoller(((3, 0x41),), lambda u, ev: None, bus_factory=no_bus)
    p.poll_once()                             # Bus fehlt: wie ein Lesefehler, Pause, kein Absturz
    assert not p.units[0].online and p.units[0].retry_at > 0


def test_thread_polls_and_stops():
    bus = FakeBus()
    got = []
    p = EncoderPoller(((3, 0x41),), lambda u, ev: got.append(ev), bus_factory=lambda n: bus)
    p.start()
    t0 = time.monotonic()
    while not p.units[0].online and time.monotonic() - t0 < 2:
        time.sleep(0.01)
    p.stop()
    assert p.units[0].online and not p._thread.is_alive()


def test_i2c_reads_with_separate_write_and_read_without_holding_gil(monkeypatch):
    """Register schreiben, warten, lesen; Adresse per ioctl mit Zahl (gibt den GIL frei, anders als
    smbus2.i2c_rdwr, das bei Timeouts Web und Audio bis zu 1 s anhielt)."""
    calls = []
    monkeypatch.setattr(encoders.os, "open", lambda path, flags: calls.append(("open", path)) or 7)
    monkeypatch.setattr(encoders.fcntl, "ioctl", lambda fd, req, arg: calls.append(("ioctl", req, arg)))
    monkeypatch.setattr(encoders.os, "write", lambda fd, b: calls.append(("write", bytes(b))) or len(b))
    monkeypatch.setattr(encoders.os, "read", lambda fd, n: calls.append(("read", n)) or bytes(range(n)))
    i2c = encoders.I2C(1, sleep=lambda s: calls.append(("sleep", s)))
    assert i2c.read(0x41, 0x50, 1) == b"\x00"
    assert i2c.read(0x41, 0x04, 4) == bytes(range(4))
    assert calls == [("open", "/dev/i2c-1"), ("ioctl", encoders.I2C_SLAVE, 0x41),
                     ("write", b"\x50"), ("sleep", encoders.SLOW[0]), ("read", 1), ("sleep", encoders.SLOW[1]),
                     ("write", b"\x04"), ("sleep", encoders.SLOW[0]), ("read", 4), ("sleep", encoders.SLOW[1])]
    monkeypatch.setattr(encoders.os, "read", lambda fd, n: b"")
    with pytest.raises(OSError):
        i2c.read(0x41, 0x60, 1)
    calls.clear()
    monkeypatch.setattr(encoders.os, "write", lambda fd, b: calls.append(("write", bytes(b))) or len(b))
    i2c.write(0x41, 0x70, b"\x01\x02\x03")
    assert calls == [("write", b"\x70\x01\x02\x03"), ("sleep", encoders.SLOW[1])]
    fast = encoders.I2C(3, sleep=lambda s: None, fast=True)
    assert fast.gaps == encoders.FAST and fast.slow_down() and fast.gaps == encoders.SLOW
    assert not fast.slow_down()


def test_auto_bus_prefers_own_bus():
    assert encoders.auto_bus(lambda p: p == "/dev/i2c-3") == 3
    assert encoders.auto_bus(lambda p: False) == 1


def test_accel_fine_when_slow_bigger_when_fast():
    assert encoders.accel(1) == encoders.accel(-2) == 1
    assert encoders.accel(4) == 3
    assert encoders.accel(50) == encoders.ACCEL_MAX


def test_fast_bus_slows_down_after_error():
    class Bus(FakeBus):
        gaps = encoders.FAST

        def slow_down(self):
            was, self.gaps = self.gaps != encoders.SLOW, encoders.SLOW
            return was
    bus = Bus()
    bus.fail = 1
    p, _, _ = make_poller(bus)
    p.poll_once()
    assert bus.gaps == encoders.SLOW


def test_bank_colors_match_web_ui():
    import re
    from pathlib import Path
    css = (Path(__file__).resolve().parent.parent / "web" / "app.css").read_text()
    web = dict(re.findall(r"--b([0-3]):(#[0-9a-fA-F]{6})", css))
    assert [web[str(i)].lower() for i in range(4)] == list(encoders.BANK_COLORS)
    pale = dict(re.findall(r"--b([0-3])p:(#[0-9a-fA-F]{6})", css))
    assert [pale[str(i)].lower() for i in range(4)] == [encoders.pale(c) for c in encoders.BANK_COLORS]


def test_voice_count_limits_poly_voices():
    from pynth.engine import Engine
    ps = ParamStore()
    ps.set("voice.count", 2)
    eng = Engine(ps, 44100)
    for n in (60, 64, 67):
        eng.note_on(n, 100)
    eng.render(256)
    assert sum(v.active for v in eng.voices.list) == 2


def test_transpose_shifts_pitch_without_breaking_note_off():
    from pynth.engine import Engine
    ps = ParamStore()
    eng = Engine(ps, 44100)
    eng.note_on(60, 100)
    eng.render(256)
    ps.set("voice.transpose", 7)              # waehrend die Note klingt
    eng.render(256)
    eng.note_off(60)
    eng.render(256)
    assert all(v.released or not v.active for v in eng.voices.list)


def test_transpose_raises_pitch_by_semitones():
    import numpy as np
    from pynth.engine import Engine

    def peak(tr):
        ps = ParamStore()
        for k, v in {"osc1.wave": "sine", "mix.osc2": 0.0, "fx.analog": 0.0, "fx.reverb_mix": 0.0,
                     "filter.cutoff": 18000, "voice.transpose": tr}.items():
            ps.set(k, v)
        eng = Engine(ps, 44100)
        eng.note_on(57, 100)                  # A3 = 220 Hz
        x = np.concatenate([eng.render(512) for _ in range(40)])[4096:]
        spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
        return np.argmax(spec) * 44100 / len(x)
    assert peak(12) / peak(0) == pytest.approx(2.0, rel=0.03)


# ----------------------------- Belegung (LAYOUT, #139) -----------------------------
def binding(tmp_path, presets=("Init", "Bass", "Lead")):
    ps, c = ctrl(tmp_path)
    cmds, panics, loaded = [], [], []
    c.on_transport = cmds.append

    def load(name):
        loaded.append(name)
        ps.preset_name = name
    b = EncoderBinding(c, panic=lambda: panics.append(1), presets=lambda: list(presets), load_preset=load)
    return ps, b, cmds, panics, loaded


def knob_of(page, enc, what):
    """(Knopf-Index, Eintrag) in LAYOUT, wo `what` gedreht (oder gedrueckt gedreht) wird."""
    for k, knob in enumerate(encoders.LAYOUT[page][enc]):
        if what in (knob[0], knob[2]):
            return k
    raise AssertionError(what)


def test_layout_every_param_once_and_known():
    from pynth.params import PARAMS
    ids = {p.id for p in PARAMS}
    seen = []
    for page in encoders.LAYOUT.values():
        for enc in page:
            assert len(enc) == 8
            for turn, press, alt in enc:
                for x in (turn, alt):
                    if x and not x.startswith("@"):
                        assert x in ids, x
                        seen.append(x)
                if alt:                           # druecken loest dort erst beim Loslassen aus
                    assert press not in encoders.TRANSPORT_LABELS
    assert len(seen) == len(set(seen)), "Regler doppelt belegt"


def test_green_turn_and_push_turn_and_transport(tmp_path):
    ps, b, cmds, _, _ = binding(tmp_path)
    e1, e2 = Unit(0x41, 0, 3), Unit(0x41, 1, 4)
    for u in (e1, e2):
        b(u, ("switch", 1))
    ps.set("mix.osc1", 0.5)
    ps.set("osc1.wave", "sine")
    b(e1, ("turn", 0, 2, False))                  # drehen: Osc 1 Mix
    assert ps.values["mix.osc1"] > 0.5 and ps.values["osc1.wave"] == "sine"
    mix = ps.values["mix.osc1"]
    b(e1, ("press", 0))
    b(e1, ("turn", 0, 2, True))                   # gedrueckt drehen: Osc 1 Welle, eine Raste = eine Option
    b(e1, ("release", 0))                         # gedreht: Loslassen setzt nichts zurueck
    assert ps.values["osc1.wave"] == "saw" and ps.values["mix.osc1"] == mix
    b(e1, ("press", 0))
    b(e1, ("release", 0))                         # nur getippt: zurueck auf den Standard
    assert ps.values["mix.osc1"] == ps.params["mix.osc1"].default
    for k in (5, 6, 7):                           # Stop/Play/Rec sofort beim Druecken
        b(e1, ("press", k))
    assert cmds == ["stop", "play", "record"]
    cmds.clear()
    b(e1, ("press", 4))
    b(e1, ("turn", 4, 2, True))                   # Knopf 5 gedrueckt: Takte
    b(e1, ("turn", 4, -4, True))
    b(e1, ("release", 4))
    assert cmds == ["bar_add", "bar_remove", "bar_remove"]
    cut = ps.values["filter.cutoff"]
    b(e2, ("turn", 0, 2, False))                  # Encoder 2 hat seine eigene Belegung
    assert ps.values["filter.cutoff"] > cut


def test_toggle_remembers_value(tmp_path):
    ps, b, _, _, _ = binding(tmp_path)
    e2 = Unit(0x41, 1, 4)
    b(e2, ("switch", 1))
    k = knob_of("green", 1, "fx.delay")
    ps.set("fx.delay", 0.4)
    b(e2, ("press", k))
    b(e2, ("release", k))
    assert ps.values["fx.delay"] == 0
    b(e2, ("press", k))
    b(e2, ("release", k))
    assert ps.values["fx.delay"] == pytest.approx(0.4)
    b(e2, ("press", k))                           # an aus: ohne gemerkten Wert die Mitte
    b(e2, ("release", k))
    b._last_on.clear()
    b(e2, ("press", k))
    b(e2, ("release", k))
    assert ps.values["fx.delay"] == pytest.approx(0.5)


def test_red_page_global_arp_and_presets(tmp_path):
    ps, b, _, panics, loaded = binding(tmp_path)
    e1, e2 = Unit(0x41, 0, 3), Unit(0x41, 1, 4)
    for u in (e1, e2):
        b(u, ("switch", 0))
    b(e1, ("press", 0))                           # Master druecken: Panic, sofort
    assert panics == [1]
    modes = []
    for _ in range(3):
        b(e1, ("press", 1))
        modes.append((ps.values["voice.mode"], ps.values["voice.legato"]))
    assert modes == [("mono", "off"), ("mono", "on"), ("poly", "on")]
    b(e2, ("press", 0))
    assert ps.values["arp.on"] == "on"
    b(e2, ("turn", 0, 2, False))                  # drehen: aus -> an -> Hold
    assert ps.values["arp.on"] == "hold"
    b(e2, ("press", 0))
    assert ps.values["arp.on"] == "off"
    k = knob_of("red", 1, encoders.PRESET)
    b(e2, ("turn", k, 2, False))                  # blaettern laedt nichts
    assert loaded == [] and b.view(e2)["preset"] == "Bass"
    b(e2, ("turn", k, 20, False))                 # am Ende bleiben
    b(e2, ("press", k))
    assert loaded == ["Lead"]


def test_single_unit_gets_encoder_1_layout(tmp_path):
    ps, b, _, _, _ = binding(tmp_path)
    u = Unit(0x41, 0, 3)
    b(u, ("switch", 1))
    assert b.layout(u) == encoders.LAYOUT["green"][0]
    b(u, ("switch", 0))
    assert b.layout(u) == encoders.LAYOUT["red"][0]


def test_leds_unit_color_and_red_page(tmp_path):
    ps, b, _, _, _ = binding(tmp_path)
    e1, e2 = Unit(0x41, 0, 3), Unit(0x41, 1, 4)
    b(e1, ("switch", 1))
    b(e2, ("switch", 1))
    orange, blue, green, pink = (encoders.rgb(c) for c in encoders.BANK_COLORS)
    assert b.leds(e1) == [orange] * 4 + [blue] * 4 + [encoders.rgb(encoders.SWITCH_GREEN)]
    assert b.leds(e2)[:8] == [green] * 4 + [pink] * 4
    b(e1, ("switch", 0))
    dim = encoders.rgb("#ffffff", encoders.RED_DIM)
    bright = encoders.rgb("#ffffff", encoders.RED_ON)
    assert b.leds(e1)[6] == dim and b.leds(e1)[8] == encoders.rgb(encoders.SWITCH_RED)
    ps.set("looper.click", "on")
    assert b.leds(e1)[6] == bright


def test_leds_written_only_on_change(tmp_path):
    class LedBus(FakeBus):
        def __init__(self):
            super().__init__()
            self.writes = []

        def write(self, addr, reg, data):
            self.writes.append((addr, reg, bytes(data)))
    ps, b, _, _, _ = binding(tmp_path)
    bus = LedBus()
    p = EncoderPoller(((3, 0x41),), b, bus_factory=lambda n: bus, clock=Clock())
    p.poll_once()
    assert len(bus.writes) == 9
    bus.writes.clear()
    p.poll_once()
    assert bus.writes == []
    bus.switch = 0                                # rote Seite: neue Farben
    p.poll_once()
    p.poll_once()
    assert len(bus.writes) == 9


def test_view_per_unit_with_held_knob(tmp_path):
    """Encoder-Ansicht der Web-UI: je Einheit Seite, Belegung, gehaltener Knopf; nur Aenderungen melden."""
    ps, b, _, _, _ = binding(tmp_path)
    buses, seen = {3: FakeBus(), 4: FakeBus()}, []
    p = EncoderPoller(((3, 0x41), (4, 0x41)), b, bus_factory=buses.__getitem__, clock=Clock(), on_view=seen.append)
    assert p.view() == {"units": [{"online": False}, {"online": False}]}
    p.poll_once()
    p.poll_once()
    assert len(seen) == 1
    u1, u2 = seen[-1]["units"]
    assert u1["page"] == "green" and u1["encoder"] == 1 and u2["encoder"] == 2
    assert u1["knobs"][0] == {"id": "mix.osc1", "alt": "osc1.wave", "press": None, "on": False}
    assert u1["knobs"][4]["alt"] == "looper.bars"                     # Takte: Wert zeigen
    assert u1["knobs"][7]["press"] == "● Rec"
    assert u2["knobs"][6] == {"id": "fx.delay", "alt": "fx.delay_time", "press": "aus", "on": False}
    buses[3].buttons[0] = 0                                           # Knopf 1 halten
    p.poll_once()
    assert seen[-1]["units"][0]["held"] == 0
    buses[4].switch = 0
    p.poll_once()
    assert seen[-1]["units"][1]["page"] == "red" and seen[-1]["units"][1]["preset"] == ps.preset_name
    n = len(seen)
    p.poll_once()
    assert len(seen) == n
