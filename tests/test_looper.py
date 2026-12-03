"""Looper-Szenarien. Takt: sr 1000, 120 BPM -> 1 Schlag = 500 Samples, 1 Takt = 2000 Samples.

Eingaben wirken am Blockanfang (Block 100 Samples), Zeiten werden auf 1 Sample genau verglichen (TOL): durch Rundung der Schlag-Position kann
eine Note am Schleifenanfang ein Sample frueher, am Ende des vorigen Blocks, kommen.
"""
import pytest

from pynth import ctrlconfig, looper
from pynth.looper import Looper, LooperReporter

SR, BPM, BEAT = 1000, 120.0, 500
BAR = 4 * BEAT
TOL = 1


class Rig:
    """Faehrt den Looper wie die Engine: Befehle/Eingaben am Blockanfang, dann tick()."""

    def __init__(self, bars=1, quantize="off", block=100):
        self.lp = Looper(SR)
        self.bars, self.quantize, self.block = bars, quantize, block
        self.t = 0                      # Samples seit Start
        self.out = []                   # (absolutes Sample, kind, note)
        self.clicks = []

    def run(self, samples):
        end = self.t + samples
        while self.t < end:
            ev, cl = self.lp.tick(self.block, BPM, self.bars, self.quantize, click=False)
            self.out += [(self.t + off, kind, note) for off, kind, note, _ in ev]
            self.clicks += [self.t + off for off, _ in cl]
            self.t += self.block

    def cmd(self, c):
        return self.lp.command(c)

    def play(self, kind, note, vel=100):
        self.lp.capture(kind, note, vel)

    def notes_on(self, since=None):
        return [(t, n) for t, k, n in self.out if k == "on" and (since is None or t >= since - TOL)]


def record_one_bar(rig, notes):
    """Record, warten, dann notes = [(sample im Takt, kind, note)] einspielen. Die erste Note
    startet die Aufnahme, liegt also bei 0."""
    assert notes[0][:2] == (0, "on")
    rig.cmd("record")
    assert rig.lp.state == "armed"
    rig.run(BAR)                                    # kein Vorzaehler: wartet, egal wie lange
    assert rig.lp.state == "armed" and rig.clicks == []
    start = rig.t
    for at, kind, note in notes:
        rig.run(start + at - rig.t)
        rig.play(kind, note)
        assert rig.lp.state == "recording"
    rig.run(start + BAR - rig.t)
    return start


def test_record_starts_with_first_note_then_plays_back():
    rig = Rig()
    start = record_one_bar(rig, [(0, "on", 60), (BEAT, "off", 60), (2 * BEAT, "on", 64), (3 * BEAT, "off", 64)])
    assert rig.lp.state == "playing"
    assert rig.clicks == []                        # kein Vorzaehler, Click ist aus
    rig.run(BAR)
    got = rig.notes_on()[:2]
    assert [n for _, n in got] == [60, 64]
    assert got[0][0] == pytest.approx(start + BAR, abs=TOL)
    assert got[1][0] == pytest.approx(start + BAR + 2 * BEAT, abs=TOL)
    assert rig.lp.info()["notes"] == 2


def test_stop_keeps_loop_and_play_restarts():
    rig = Rig()
    record_one_bar(rig, [(0, "on", 60), (BEAT, "off", 60)])
    assert rig.cmd("stop") is True                 # Schleifen-Noten muessen verstummen
    assert rig.lp.state == "stopped"
    rig.out = []
    rig.run(BAR)
    assert rig.notes_on() == []
    rig.cmd("play")
    t0 = rig.t
    rig.run(BAR)
    assert [x for x in rig.notes_on() if x[0] < t0 + BAR - TOL] == [(t0, 60)]


def test_clear_empties():
    rig = Rig()
    record_one_bar(rig, [(0, "on", 60), (BEAT, "off", 60)])
    rig.cmd("clear")
    assert rig.lp.state == "empty"
    assert rig.lp.info()["notes"] == 0


def test_overdub_adds_notes_from_next_pass():
    rig = Rig()
    record_one_bar(rig, [(0, "on", 60), (BEAT, "off", 60)])
    rig.cmd("record")                              # playing -> overdub
    assert rig.lp.state == "overdub"
    rig.run(2 * BEAT)
    rig.play("on", 67)
    rig.run(BEAT)
    rig.play("off", 67)
    rig.run(BAR - 3 * BEAT)
    rig.cmd("record")                              # overdub beenden
    assert rig.lp.state == "playing"
    t0 = rig.t
    rig.run(BAR)
    assert sorted(n for t, n in rig.notes_on(since=t0) if t < t0 + BAR - TOL) == [60, 67]
    assert rig.lp.info()["notes"] == 2


def test_quantize_moves_onset_keeps_length_and_is_reversible():
    rig = Rig()
    start = record_one_bar(rig, [(0, "on", 48), (50, "off", 48),
                                 (BEAT + 100, "on", 60), (2 * BEAT + 100, "off", 60)])
    rig.quantize = "1/4"
    rig.run(BAR)
    on = [(t, k) for t, k, n in rig.out if n == 60]
    t_on = next(t for t, k in on if k == "on")
    t_off = next(t for t, k in on if k == "off" and t > t_on)
    assert t_on == pytest.approx(start + BAR + BEAT, abs=TOL)    # aufs Raster gerueckt
    assert t_off - t_on == pytest.approx(BEAT, abs=TOL)         # Laenge bleibt
    rig.quantize = "off"
    rig.out = []
    rig.run(BAR)
    t60 = next(t for t, n in rig.notes_on() if n == 60)
    assert t60 % BAR == pytest.approx((start + BEAT + 100) % BAR, abs=TOL)   # Original zurueck


def test_fewer_bars_mutes_notes_more_bars_brings_them_back():
    rig = Rig(bars=2)
    rig.cmd("record")
    rig.run(BAR)
    start = rig.t
    rig.play("on", 60)                             # startet die Aufnahme
    rig.run(BEAT)
    rig.play("off", 60)
    rig.run(BAR - BEAT + BEAT)                     # zweiter Takt, Schlag 2
    rig.play("on", 72)
    rig.run(BEAT)
    rig.play("off", 72)
    rig.run(start + 2 * BAR - rig.t)
    assert rig.lp.info()["notes"] == 2
    rig.bars = 1
    rig.run(BAR)
    assert rig.lp.info()["notes"] == 1
    rig.bars = 2
    rig.out = []
    rig.run(2 * BAR)
    assert sorted(n for _, n in rig.notes_on()) == [60, 72]


def test_no_hanging_notes_after_stop():
    rig = Rig()
    record_one_bar(rig, [(0, "on", 60), (BAR - 150, "off", 60)])
    rig.run(BEAT)                                  # 60 klingt gerade
    sounding = {n for _, k, n in rig.out if k == "on"} - {n for _, k, n in rig.out if k == "off"}
    assert rig.cmd("stop") is True                 # Engine nimmt dann alle Schleifen-Noten weg
    assert rig.lp._sounding == set()
    assert sounding <= {60}


def test_pedal_holds_note_until_release():
    rig = Rig()
    rig.cmd("play")                                # leer: nur Click
    start = rig.t
    rig.cmd("record")                              # overdub
    rig.play("pedal", 0, True)
    rig.play("on", 60)
    rig.run(BEAT)
    rig.play("off", 60)                            # Pedal haelt
    rig.run(BEAT)
    rig.play("pedal", 0, False)                    # jetzt erst Note-Off
    rig.run(BAR - 2 * BEAT - (rig.t - start) % BAR + BAR)
    rig.cmd("record")
    rig.out = []
    rig.run(BAR)
    t_on = next(t for t, k, n in rig.out if k == "on")
    t_off = next(t for t, k, n in rig.out if k == "off")
    assert t_off - t_on == pytest.approx(2 * BEAT, abs=rig.block)


def test_reporter_sends_last_state_with_fresh_position():
    """#65: Der Looper legt Meldungen nur ab; der Reporter schickt pro Abfrage den letzten
    Stand, mit der Position zum Sendezeitpunkt (nicht der vom Wechsel)."""
    rig = Rig(bars=1)
    sent = []
    rep = LooperReporter(rig.lp, sent.append)
    assert not rep.check()
    rig.cmd("record")
    rig.cmd("record")                               # abbrechen
    rig.cmd("play")                                 # drei Wechsel vor der naechsten Abfrage
    rig.run(300)
    assert rep.check()
    assert [i["state"] for i in sent] == ["playing"]
    assert sent[0]["pos"] == pytest.approx(300 / BEAT)
    assert not rep.check()
    rig.run(BAR)                                    # Schleifenanfang: neu abgleichen
    assert rep.check() and len(sent) == 2


class _GuardList(list):
    """Liste, die meldet, wenn sie ausserhalb der Aufnahme an Ort und Stelle geaendert wird."""
    lp = None

    def _check(self):
        if self.lp.state not in ("countin", "recording"):
            raise AssertionError(f"events im Zustand {self.lp.state} in place geaendert")

    def _wrap(name):
        def method(self, *a, **kw):
            self._check()
            return getattr(list, name)(self, *a, **kw)
        return method

    for _n in ("append", "extend", "insert", "remove", "pop", "clear", "sort", "reverse",
               "__setitem__", "__delitem__", "__iadd__"):
        locals()[_n] = _wrap(_n)
    del _n, _wrap


def test_saved_copy_is_safe_while_audio_thread_runs(monkeypatch):
    """#109: loopfile.save (Haupt-Thread) kopiert Looper.events ohne Lock. Das geht nur, weil
    der Audio-Thread events ausserhalb von Vorzaehler/Aufnahme nie an Ort und Stelle aendert,
    sondern nur neu zuweist. Prueft genau diese Regel ueber alle Befehle."""
    class Guarded(Looper):
        def __setattr__(self, name, value):
            if name == "events":
                g = _GuardList(value)
                g.lp = self
                value = g
            super().__setattr__(name, value)
    rig = Rig(bars=1)
    rig.lp = Guarded(SR)
    record_one_bar(rig, [(0, "on", 60), (BEAT, "off", 60)])
    snaps = [rig.lp.saved()]
    rig.cmd("record")                               # Overdub
    rig.run(BEAT)
    rig.play("on", 62)
    rig.run(BEAT)
    rig.play("off", 62)
    rig.run(BAR)                                    # Durchlauf: Overdub-Noten kommen dazu
    snaps.append(rig.lp.saved())
    rig.quantize = "1/4"
    rig.run(BEAT)
    rig.bars = 2
    rig.run(BAR)
    rig.cmd("stop")
    rig.cmd("play")
    rig.run(BEAT)
    snaps.append(rig.lp.saved())
    rig.cmd("clear")
    snaps.append(rig.lp.saved())
    rig.cmd("record")                               # wartet auf den Ton: alte Fassung gilt noch
    assert rig.lp.saved() == snaps[-1]
    rig.play("on", 64)                              # neue Aufnahme: in place erlaubt, saved() wartet
    assert rig.lp.saved() is None
    assert [len(s[1]) for s in snaps] == [2, 4, 4, 0]
    assert all(type(s[1]) is list for s in snaps)   # Kopie, nicht die Liste des Loopers


def test_bars_after_stays_in_range():
    assert looper.bars_after("bar_add", 4) == 5 and looper.bars_after("bar_remove", 4) == 3
    assert looper.bars_after("bar_remove", 1) == 1 and looper.bars_after("bar_add", looper.MAX_BARS) == looper.MAX_BARS
    assert set(looper.BAR_STEPS) <= set(ctrlconfig.TRANSPORT)      # Looper-Tasten kennen Takt +/-


def test_record_waits_for_first_note_and_replaces_old_loop_only_then():
    rig = Rig()
    record_one_bar(rig, [(0, "on", 60), (BEAT, "off", 60)])
    rig.cmd("stop")
    rig.cmd("record")
    rig.play("off", 60)                             # Loslassen allein startet nichts
    rig.play("pedal", 0, True)
    rig.run(2 * BAR)
    assert rig.lp.state == "armed" and rig.lp.pos == 0.0 and rig.lp.info()["notes"] == 1
    rig.cmd("stop")                                 # abbrechen: alte Schleife bleibt
    assert rig.lp.state == "stopped" and rig.lp.info()["notes"] == 1
    rig.cmd("record")
    rig.run(BEAT)
    rig.play("on", 67)
    start = rig.t
    rig.run(BEAT)
    rig.play("off", 67)                             # Pedal (vor dem Ton getreten) haelt
    rig.run(BEAT)
    rig.play("pedal", 0, False)
    rig.run(start + BAR - rig.t)
    assert rig.lp.state == "playing" and rig.lp.info()["notes"] == 1
    rig.out = []
    rig.run(2 * BAR)
    on = next(t for t, k, n in rig.out if k == "on")
    off = next(t for t, k, n in rig.out if k == "off" and t > on)
    assert {n for _, n in rig.notes_on()} == {67}
    assert (on - start + TOL) % BAR <= 2 * TOL                    # der erste Ton ist die Eins
    assert off - on == pytest.approx(2 * BEAT, abs=TOL)


def test_first_note_mid_block_is_the_one():
    """Arp-Noten liegen mitten im Block: die Aufnahme startet genau dort, nicht am Blockanfang."""
    lp = Looper(SR)
    lp.command("record")
    lp.capture("on", 60, 100, at=0.1)
    assert lp.state == "recording" and lp.events[0][0] == pytest.approx(0.0)
    lp.tick(100, BPM, 1)                            # 100 Samples = 0,2 Schlaege, Ton bei 0,1
    assert lp.pos == pytest.approx(0.1)
