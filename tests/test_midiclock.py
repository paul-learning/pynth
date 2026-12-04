"""Looper-Sync an eine MIDI-Clock (midiclock.py, Looper.follow, Verdrahtung in midi.py / Engine)."""
import random

import pytest

from pynth import midiclock
from pynth.engine import Engine
from pynth.looper import BEATS_PER_BAR, Looper
from pynth.midiclock import TICKS, MidiClock
from pynth.params import ParamStore

SR = 48000


def feed(clock, bpm, beats, t0=0.0, port="Scarlett", jitter=0.0, rng=random.Random(1)):
    """beats Schlaege Clock-Ticks ab t0, Ankunft mit +-jitter s Zittern. Liefert die Zeit danach."""
    dt = 60.0 / bpm / TICKS
    n = int(beats * TICKS)
    for i in range(n):
        clock.message("clock", port, t=t0 + i * dt + rng.uniform(-jitter, jitter))
    return t0 + n * dt


@pytest.fixture
def rig():
    params = ParamStore()
    params.set("looper.sync", "midi")
    cmds = []
    return MidiClock(params, cmds.append), params, cmds


def test_tempo_geglaettet_trotz_zittern(rig):
    clock, params, _ = rig
    t = feed(clock, 125.0, 8, jitter=0.002)
    bpm, beats = clock.now(t)
    assert bpm == pytest.approx(125.0, abs=0.3)
    assert beats is None                                  # kein Start: nur Tempo
    assert params.values["looper.bpm"] == 125


def test_regler_wird_ohne_sync_nicht_angefasst(rig):
    clock, params, cmds = rig
    params.set("looper.sync", "off")
    feed(clock, 100.0, 4)
    clock.message("start", "Scarlett", t=10.0)
    assert params.values["looper.bpm"] == 120 and cmds == []


def test_start_stop_steuern_looper_und_position(rig):
    clock, _, cmds = rig
    t = feed(clock, 120.0, 4)
    note = clock.message("start", "Scarlett", t=t)
    assert cmds == ["play"] and "Start" in str(note)
    t = feed(clock, 120.0, 2.5, t0=t)
    assert clock.now(t)[1] == pytest.approx(2.5, abs=0.01)
    clock.message("stop", "Scarlett", t=t)
    assert cmds == ["play", "stop"] and clock.now(t)[1] is None
    clock.message("continue", "Scarlett", t=t)             # ohne Song Position: dort weiter
    assert cmds[-1] == "play"
    t = feed(clock, 120.0, 1, t0=t)
    assert clock.now(t)[1] == pytest.approx(3.5, abs=0.01)
    clock.message("songpos", "Scarlett", songpos=4, t=t)   # Song Position: 4 Sechzehntel = Schlag 1
    clock.message("continue", "Scarlett", t=t)
    assert clock.now(t)[1] == pytest.approx(1.0, abs=0.01)


def test_zweite_quelle_wird_ignoriert_bis_erste_schweigt(rig):
    clock, _, cmds = rig
    t = feed(clock, 120.0, 2, port="Scarlett")
    assert clock.message("start", "Keyboard", t=t) is None and cmds == []
    feed(clock, 90.0, 4, t0=t + 1.0, port="Keyboard")      # Scarlett still: Keyboard uebernimmt
    assert clock.port == "Keyboard"


def test_ohne_ticks_keine_clock(rig):
    clock, _, _ = rig
    t = feed(clock, 120.0, 2)
    assert clock.now(t + midiclock.TIMEOUT + 0.1) is None


def test_erster_ton_startet_aufnahme_im_takt_der_clock():
    """Record wartet auf den ersten Ton; die Schleife beginnt auf der Eins des Takts der
    Clock, in dem der Ton liegt, und der Ton bleibt an seiner Stelle."""
    lp = Looper(SR)
    lp.command("record")
    lp.follow(120.0, 9.3)                                  # Clock steht bei Schlag 1.3 im Takt
    lp.tick(256, 120.0)
    assert lp.state == "armed"
    lp.follow(120.0, 9.3 + 256 * 2.0 / SR)
    lp.capture("on", 60, 100, at=0.1)                      # Arp-Note mitten im Block
    assert lp.state == "recording"
    assert lp.events[0][0] == pytest.approx(1.3 + 256 * 2.0 / SR + 0.1)
    lp.tick(256, 120.0)
    assert lp.follow(120.0, 9.3 + 512 * 2.0 / SR) == pytest.approx(120.0)   # passt schon


def test_live_ton_nimmt_die_clock_stelle_des_laufenden_blocks():
    """Live-Noten kommen vor follow() an: der Looper rechnet die Clock vom letzten Block weiter."""
    lp = Looper(SR)
    lp.command("record")
    lp.follow(120.0, 4.0 + 2.5)
    lp.tick(480, 120.0)                                    # 480 Samples = 0,02 Schlaege
    lp.capture("on", 60, 100)
    assert lp.events[0][0] == pytest.approx(2.52)
    lp = Looper(SR)                                        # ohne Clock: der Ton ist die Eins
    lp.command("record")
    lp.tick(480, 120.0)
    lp.capture("on", 60, 100)
    assert lp.events[0][0] == 0.0


def test_ton_knapp_vor_der_eins_zaehlt_als_eins():
    lp = Looper(SR)
    lp.command("record")
    lp.follow(120.0, 8.0 + 3.9)                            # kurz vor der Eins: kurzer Vorzaehler
    lp.capture("on", 60, 100)
    assert lp.state == "countin" and lp.pos == pytest.approx(-0.1)
    while lp.state == "countin":
        lp.tick(256, 120.0)
    assert lp.state == "recording" and lp.events[0][0] == 0.0


def test_play_springt_an_die_stelle_im_takt_und_bleibt_dran():
    lp = Looper(SR)
    lp.restore([(0.5, 1, "on", 60, 100, 1), (0.6, 2, "off", 60, 0, 1),
                (2.75, 3, "on", 62, 100, 3), (2.85, 4, "off", 62, 0, 3)])
    lp.command("play")
    beats, n = 6.5, 256                                    # Clock steht bei Schlag 2.5 im Takt
    lp.tick(n, lp.follow(120.0, beats))
    beats += n * 2.0 / SR
    assert lp.pos == pytest.approx(beats % BEATS_PER_BAR, abs=1e-3)
    played = []
    for _ in range(int(SR * 4 / n)):                       # Drum-Machine etwas schneller: Looper zieht nach
        ev, _ = lp.tick(n, lp.follow(121.0, beats))
        played += [e[2] for e in ev if e[1] == "on"]
        beats += n * 121.0 / 60.0 / SR
    err = (beats - lp.pos + 2) % BEATS_PER_BAR - 2
    assert abs(err) < 0.01
    assert played[0] == 62                                 # Note auf 0.5 lag vor dem Einstieg


def test_engine_nimmt_tempo_von_der_clock():
    params = ParamStore()
    eng = Engine(params, SR, seed=1)

    class Fixed:
        def now(self, t):
            return 90.0, None
    eng.clock = Fixed()
    eng.looper_cmd("play")
    eng.render(512)
    assert eng.looper.bpm == 120.0                         # Sync aus: BPM-Regler
    params.set("looper.sync", "midi")
    eng.render(512)
    assert eng.looper.bpm == pytest.approx(90.0)


def test_midi_leitet_clock_weiter(tmp_path):
    from test_midi import FakeEngine, Msg
    from pynth.midi import MidiManager
    from pynth.midimap import MidiMap

    params = ParamStore()
    got = []
    midi = MidiManager(FakeEngine(), params.bus, MidiMap(params, tmp_path / "midi_map.json"))
    midi.on_clock = lambda *a: got.append(a)
    midi._on_message(Msg("clock"), "Scarlett")
    midi._on_message(Msg("start"), "Scarlett")
    midi._on_message(Msg("songpos", pos=16), "Scarlett")
    assert got == [("clock", "Scarlett", 0), ("start", "Scarlett", 0), ("songpos", "Scarlett", 16)]
    assert not any("clock" in line for line in midi.log)   # 24x pro Viertel: nicht im Monitor
