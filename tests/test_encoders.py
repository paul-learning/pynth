"""Drehgeber-Einheit (encoders.py): Rohwerte -> Ereignisse, Fehler ohne Absturz, Controller-Belegung."""
import time

import pytest

from pynth import encoders
from pynth.controller import ENC_DETENTS_FULL, Controller
from pynth.encoders import EncoderBinding, EncoderPoller, Unit, parse_addresses, wrap32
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


def make_poller(bus, addrs=(0x41,), switch=False):
    """got sammelt die Ereignisse; Schalter-Ereignisse nur mit switch=True (jede erste Runde meldet eins)."""
    got = []
    clock = Clock()
    p = EncoderPoller(addrs, lambda u, ev: got.append((u.index, ev)) if switch or ev[0] != "switch" else None,
                      bus_factory=lambda: bus, clock=clock)
    p._bus = bus
    return p, got, clock


def test_parse_addresses():
    assert parse_addresses("0x41") == (0x41,)
    assert parse_addresses("0x41, 0x42") == (0x41, 0x42)
    assert parse_addresses("off") == ()
    with pytest.raises(ValueError):
        parse_addresses("0x4c0")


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
    assert got == [(0, ("press", 0))]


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
    p, got, _ = make_poller(bus, (0x41, 0x42))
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
    c.assign(0, 0, "mix.osc1")
    ps.set("mix.osc1", 0.5)
    c.nudge(0, 0, 6)
    assert ps.values["mix.osc1"] == pytest.approx(0.5 + 6 / ENC_DETENTS_FULL)
    c.nudge(0, 0, -6, accel=3)
    assert ps.values["mix.osc1"] == pytest.approx(0.5 - 12 / ENC_DETENTS_FULL)
    c.nudge(0, 0, -1000)
    assert ps.values["mix.osc1"] == 0.0


def test_nudge_follows_changes_from_elsewhere(tmp_path):
    ps, c = ctrl(tmp_path)
    c.assign(0, 0, "mix.osc1")
    c.nudge(0, 0, 3)
    ps.set("mix.osc1", 0.9)                  # Web-UI oder Preset
    c.nudge(0, 0, 3)
    assert ps.values["mix.osc1"] == pytest.approx(0.9 + 3 / ENC_DETENTS_FULL)


def test_nudge_steps_choices_one_per_detent(tmp_path):
    ps, c = ctrl(tmp_path)
    c.assign(0, 1, "osc1.wave")
    c.assign(0, 2, "osc1.octave")
    ps.set("osc1.wave", "sine")
    c.nudge(0, 1, 0.5)                       # halbe Raste: noch nichts
    assert ps.values["osc1.wave"] == "sine"
    c.nudge(0, 1, 0.5)
    assert ps.values["osc1.wave"] == "saw"
    c.nudge(0, 1, 10)
    assert ps.values["osc1.wave"] == "triangle"
    c.nudge(0, 2, -1)
    assert ps.values["osc1.octave"] == -1


def test_binding_banks_press_switch_and_second_unit(tmp_path):
    ps, c = ctrl(tmp_path)
    c.assign(1, 0, "mix.osc1")
    c.assign(2, 0, "mix.osc2")
    b = EncoderBinding(c, 4)
    first, second = Unit(0x41, 0), Unit(0x42, 1)
    b(first, ("press", 1))                   # Knopf 2 tippen = Bank 2
    assert c.bank == 1
    b(first, ("press", 6))                   # Knopf 7: keine Bank
    assert c.bank == 1
    before = ps.values["mix.osc1"], ps.values["mix.osc2"]
    b(first, ("turn", 0, 2, False))          # erste Einheit: aktive Bank (2)
    b(second, ("turn", 0, 2, False))         # zweite Einheit: naechste Bank (3)
    assert ps.values["mix.osc1"] > before[0] and ps.values["mix.osc2"] > before[1]
    b(first, ("switch", 1))                  # Schalter wechselt nur die Ebene, nicht die Bank
    assert c.bank == 1


def test_thread_without_i2c_ends_quietly():
    def no_bus():
        raise FileNotFoundError(2, "No such file or directory", "/dev/i2c-1")
    p = EncoderPoller((0x41,), lambda u, ev: None, bus_factory=no_bus)
    p.start()
    p._thread.join(timeout=2)
    assert not p._thread.is_alive()
    p.stop()


def test_thread_polls_and_stops():
    bus = FakeBus()
    got = []
    p = EncoderPoller((0x41,), lambda u, ev: got.append(ev), bus_factory=lambda: bus)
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


def test_knobs_6_to_8_drive_looper_and_5_held_changes_bars(tmp_path):
    ps, c = ctrl(tmp_path)
    cmds = []
    c.on_transport = cmds.append
    c.assign(0, 4, "mix.osc1")
    ps.set("mix.osc1", 0.5)
    b = EncoderBinding(c, 4)
    u = Unit(0x41, 0)
    for k in (5, 6, 7):
        b(u, ("press", k))
    assert cmds == ["stop", "play", "record"]
    cmds.clear()
    b(u, ("press", 4))                       # Knopf 5 druecken allein: nichts
    b(u, ("turn", 4, 2, True))               # gedrueckt rechts: Takt +
    b(u, ("turn", 4, 1, True))               # halbe Raste: noch nichts
    b(u, ("turn", 4, -5, True))              # 2 Rasten zurueck (Rest verrechnet)
    assert cmds == ["bar_add", "bar_remove", "bar_remove"]
    assert ps.values["mix.osc1"] == 0.5      # Regler auf Knob 5 bleibt
    b(u, ("turn", 4, 2, False))              # losgelassen: wieder der Regler
    assert ps.values["mix.osc1"] > 0.5


def test_bank_colors_match_web_ui():
    import re
    from pathlib import Path
    css = (Path(__file__).resolve().parent.parent / "web" / "app.css").read_text()
    web = dict(re.findall(r"--b([0-3]):(#[0-9a-fA-F]{6})", css))
    assert [web[str(i)].lower() for i in range(4)] == list(encoders.BANK_COLORS)
    pale = dict(re.findall(r"--b([0-3])p:(#[0-9a-fA-F]{6})", css))
    assert [pale[str(i)].lower() for i in range(4)] == [encoders.pale(c) for c in encoders.BANK_COLORS]


def test_leds_show_bank_color_and_are_written_only_on_change(tmp_path):
    class LedBus(FakeBus):
        def __init__(self):
            super().__init__()
            self.writes = []

        def write(self, addr, reg, data):
            if self.fail:
                self.fail -= 1
                raise OSError(110, "Connection timed out")
            self.writes.append((addr, reg, bytes(data)))
    ps, c = ctrl(tmp_path)
    bus = LedBus()
    b = EncoderBinding(c, 4)
    p = EncoderPoller((0x41,), b, bus_factory=lambda: bus, clock=Clock())
    p._bus = bus
    p.poll_once()
    orange = bytes(encoders.rgb(encoders.BANK_COLORS[0]))
    pale = bytes(encoders.rgb(encoders.pale(encoders.BANK_COLORS[0])))   # Knopf 5-8 heller
    green = bytes(encoders.rgb(encoders.SWITCH_BANKS))
    assert pale != orange
    assert bus.writes == ([(0x41, 0x70 + 3 * i, orange) for i in range(4)]
                          + [(0x41, 0x70 + 3 * i, pale) for i in range(4, 8)] + [(0x41, 0x70 + 24, green)])
    assert max(orange) <= 255 * encoders.LED_BRIGHTNESS + 1        # gedimmt
    bus.writes.clear()
    p.poll_once()
    assert bus.writes == []                                         # nichts geaendert: nichts schreiben
    c.set_bank(1)
    p.poll_once()
    blue = bytes(encoders.rgb(encoders.BANK_COLORS[1]))
    pale_blue = bytes(encoders.rgb(encoders.pale(encoders.BANK_COLORS[1])))
    assert [w[2] for w in bus.writes] == [blue] * 4 + [pale_blue] * 4      # Schalter bleibt gruen



def global_binding(tmp_path):
    ps, c = ctrl(tmp_path)
    panics = []
    b = EncoderBinding(c, 4, panic=lambda: panics.append(1))
    u = Unit(0x41, 0)
    b(u, ("switch", 0))                      # Schalter auf 0: Ebene global
    return ps, c, b, u, panics


def test_global_layer_turns_fixed_params_not_banks(tmp_path):
    ps, c, b, u, _ = global_binding(tmp_path)
    c.assign(0, 0, "mix.osc1")
    vol, osc1 = ps.values["master.volume"], ps.values["mix.osc1"]
    b(u, ("turn", 0, 4, False))
    assert ps.values["master.volume"] > vol and ps.values["mix.osc1"] == osc1
    b(u, ("turn", 4, 6, False))              # 3 Rasten = +3 Halbtoene
    assert ps.values["voice.transpose"] == 3
    b(u, ("turn", 1, -4, False))             # Stimmen 8 -> 6
    assert ps.values["voice.count"] == 6
    b(u, ("press", 0))                       # Knopf 1 in global: keine Bank, sondern alle Noten aus
    assert c.bank == 0
    b(u, ("switch", 1))                      # zurueck auf Baenke
    b(u, ("turn", 0, 2, False))
    assert ps.values["mix.osc1"] > osc1


def test_global_layer_presses(tmp_path):
    ps, c, b, u, panics = global_binding(tmp_path)
    b(u, ("press", 0))
    assert panics == [1]
    modes = []
    for _ in range(3):
        b(u, ("press", 1))
        modes.append((ps.values["voice.mode"], ps.values["voice.legato"]))
    assert modes == [("mono", "off"), ("mono", "on"), ("poly", "on")]
    ps.set("glide.time", 0.3)
    b(u, ("press", 2))
    assert ps.values["glide.time"] == 0
    b(u, ("press", 2))
    assert ps.values["glide.time"] == pytest.approx(0.3)
    arp = []
    for _ in range(3):
        b(u, ("press", 3))
        arp.append(ps.values["arp.on"])
    assert arp == ["on", "hold", "off"]
    ps.set("voice.transpose", 5)
    b(u, ("press", 4))
    assert ps.values["voice.transpose"] == 0
    b(u, ("press", 7))
    assert ps.values["looper.click"] == "on"
    b(u, ("press", 5))                       # ohne Funktion: nichts passiert
    b(u, ("press", 6))


def test_global_leds_white_brighter_when_on_and_switch_red(tmp_path):
    ps, c, b, u, _ = global_binding(tmp_path)
    leds = b.leds(u)
    dim, bright = encoders.rgb("#ffffff", encoders.GLOBAL_DIM), encoders.rgb("#ffffff", encoders.GLOBAL_ON)
    assert leds[:8] == [dim] * 8 and leds[8] == encoders.rgb(encoders.SWITCH_GLOBAL)
    ps.set("arp.on", "on")
    ps.set("looper.click", "on")
    leds = b.leds(u)
    assert leds[3] == bright and leds[7] == bright and leds[0] == dim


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


def test_view_follows_switch_and_reports_only_changes(tmp_path):
    """Encoder-Ansicht der Web-UI: Schalter 1 = Baenke, 0 = Ebene global mit Druck-Texten; nur Aenderungen melden."""
    ps, c = ctrl(tmp_path)
    bus, seen = FakeBus(), []
    p = EncoderPoller((0x41,), EncoderBinding(c, 4), bus_factory=lambda: bus, clock=Clock(), on_view=seen.append)
    p._bus = bus
    assert p.view() == {"online": False, "layer": "banks"}          # noch nie gelesen
    p.poll_once()
    p.poll_once()
    assert seen == [{"online": True, "layer": "banks"}]
    bus.switch = 0
    p.poll_once()
    v = seen[-1]
    assert v["layer"] == "global" and p.view() == v
    assert [k["id"] for k in v["knobs"]] == [pid for pid, _ in encoders.GLOBAL_LAYER]
    assert v["knobs"][3] == {"id": "arp.mode", "press": "Arp aus", "on": False}
    assert v["knobs"][5]["press"] is None                           # Knopf 6: Druecken ohne Funktion
    ps.set("arp.on", "hold")                                        # auch von woanders geaendert
    p.poll_once()
    assert seen[-1]["knobs"][3] == {"id": "arp.mode", "press": "Arp Hold", "on": True}
    n = len(seen)
    p.poll_once()
    assert len(seen) == n
    bus.switch = 1
    p.poll_once()
    assert seen[-1] == {"online": True, "layer": "banks"}
