"""Looper-Schleife ueberlebt Neustart und Ausschalten (#95): loop.json, gesichert im Haupt-Thread."""
import json
from types import SimpleNamespace

from pynth import app
from pynth.loopfile import LoopFile
from pynth.looper import Looper
from test_looper import BAR, BEAT, SR, TOL, Rig, record_one_bar


def recorded(tmp_path):
    rig = Rig()
    start = record_one_bar(rig, [(0, "on", 60), (BEAT, "off", 60), (2 * BEAT, "on", 64), (3 * BEAT, "off", 64)])
    rig.cmd("stop")
    return rig, start, LoopFile(tmp_path / "loop.json", rig.lp)


def test_loop_survives_restart_and_starts_stopped(tmp_path):
    rig, _, lf = recorded(tmp_path)
    lf.save()
    assert (tmp_path / "loop.json").exists()

    rig2 = Rig()
    LoopFile(tmp_path / "loop.json", rig2.lp).load(bars=1)
    assert rig2.lp.state == "stopped"               # bereit, kein Auto-Play
    assert rig2.lp.events == rig.lp.events
    rig2.run(BAR)
    assert rig2.out == []                           # spielt nicht von selbst
    rig2.cmd("play")
    t0 = rig2.t
    rig2.run(BAR)
    assert [(t - t0, n) for t, n in rig2.notes_on() if t < t0 + BAR - TOL] == [(0, 60), (2 * BEAT, 64)]
    rig2.cmd("record")                              # Overdub: neue Noten bekommen neue Nummern
    rig2.play("on", 67)
    assert rig2.lp.pending[-1][1] > max(e[1] for e in rig.lp.events)


def test_saves_only_when_changed(tmp_path, monkeypatch):
    rig, _, lf = recorded(tmp_path)
    writes = []
    from pynth import loopfile
    real = loopfile.save_json
    monkeypatch.setattr(loopfile, "save_json", lambda *a, **k: (writes.append(1), real(*a, **k)))
    lf.save()
    lf.save()
    rig.run(BAR)                                    # gestoppt: nichts aendert sich
    lf.save()
    assert len(writes) == 1
    rig.bars = 2                                    # Takte aendern: Noten bleiben gleich, kein Schreiben
    rig.run(BAR)
    lf.save()
    assert len(writes) == 1
    rig.cmd("clear")
    lf.save()
    assert len(writes) == 2
    assert json.loads((tmp_path / "loop.json").read_text())["events"] == []


def test_unfinished_recording_keeps_last_loop(tmp_path):
    rig, _, lf = recorded(tmp_path)
    lf.save()
    before = (tmp_path / "loop.json").read_text()
    rig.cmd("record")
    rig.run(BAR)                                    # wartet auf den ersten Ton
    rig.play("on", 70)                              # Aufnahme laeuft
    assert rig.lp.state == "recording"
    lf.save()
    assert (tmp_path / "loop.json").read_text() == before
    rig.play("off", 70)
    rig.run(BAR)                                    # Durchlauf fertig -> Schleife spielt
    lf.save()
    notes = [e[3] for e in json.loads((tmp_path / "loop.json").read_text())["events"]]
    assert notes == [70, 70]


def test_broken_or_odd_file_starts_empty(tmp_path):
    (tmp_path / "loop.json").write_text("{kaputt")
    lp = Looper(SR)
    LoopFile(tmp_path / "loop.json", lp).load()
    assert lp.state == "empty" and lp.events == []

    (tmp_path / "loop.json").write_text(json.dumps({"version": 1, "events": [
        [0.0, 1, "on", 60, 100, 1], [1.0, 2, "off", 60, 0, 1],
        [0.5, 3, "on", 200, 100, 3], ["x", 4, "on", 60, 1, 4], [1.0, 5, "jump", 60, 0, 5], [-1, 6, "on", 1, 1, 6]]}))
    LoopFile(tmp_path / "loop.json", lp).load()
    assert lp.events == [(0.0, 1, "on", 60, 100, 1), (1.0, 2, "off", 60, 0, 1)]
    assert lp.state == "stopped"


def test_app_loads_and_saves_loop(tmp_path):
    args = SimpleNamespace(data=tmp_path, preset=None, samplerate=44100, blocksize=512, no_midi=True)
    a = app.build(args)
    assert a.engine.looper.state == "empty"
    a.engine.looper.restore([(0.0, 1, "on", 60, 100, 1), (1.0, 2, "off", 60, 0, 1)])
    a.engine.looper.rev += 1                        # wie nach einer fertigen Aufnahme
    a.save_all()                                    # Ausschalten/Neustart aus der Web-UI
    b = app.build(args)
    assert b.engine.looper.state == "stopped"
    assert b.engine.looper.events == a.engine.looper.events
