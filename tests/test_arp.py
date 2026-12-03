"""Arpeggiator (arp.py): Muster, Tempo, Hold, Umschalten, Gleichlauf mit dem Looper."""
from pynth.arp import Arp
from pynth.engine import Engine
from pynth.params import ParamStore

SR = 44100
STEP_1_8 = SR // 4                 # 1/8 bei 120 BPM = 0,25 s


def make(**kw):
    p = dict(ParamStore().values)
    p.update({"arp.on": "on", **kw})
    a = Arp(SR, seed=1)
    a.update(p)
    return a, p


def run(a, p, blocks, n=512, pos=None):
    """Alle Note-Ons [(Sample ab Start, Note)]."""
    out = []
    for i in range(blocks):
        out += [(i * n + off, note) for off, kind, note, _ in a.tick(n, p, pos) if kind == "on"]
    return out


def test_up_pattern_on_the_beat():
    a, p = make()
    for n in (64, 60, 67):
        a.key("on", n, 100)
    ons = run(a, p, 100)                            # ~1,16 s
    assert [n for _, n in ons[:4]] == [60, 64, 67, 60]
    assert [t for t, _ in ons[:4]] == [0, STEP_1_8, 2 * STEP_1_8, 3 * STEP_1_8]


def test_patterns_and_octaves():
    a, _ = make()
    for n in (60, 64):
        a.key("on", n, 100)
    assert a.pattern("up", 2) == [60, 64, 72, 76]
    assert a.pattern("down", 1) == [64, 60]
    assert a.pattern("updown", 2) == [60, 64, 72, 76, 72, 64]


def test_gate_half_step_and_no_hanging_note():
    a, p = make(**{"arp.rate": "1/4"})
    a.key("on", 60, 100)
    ev = []
    for i in range(200):
        ev += [(i * 512 + off, kind) for off, kind, *_ in a.tick(512, p)]
    on, off = ev[0], ev[1]
    assert on == (0, "on") and off[1] == "off" and abs(off[0] - SR // 4) <= 1
    a.key("off", 60)
    tail = [k for _, k, *_ in a.tick(SR, p)] + [k for _, k, *_ in a.tick(SR, p)]
    assert "on" not in tail and a.playing is None


def test_hold_keeps_running_and_new_chord_replaces():
    a, p = make(**{"arp.on": "hold"})
    a.key("on", 60, 100)
    a.key("on", 64, 100)
    a.key("off", 60)
    a.key("off", 64)
    assert sorted({n for _, n in run(a, p, 100)}) == [60, 64]      # laeuft nach dem Loslassen weiter
    a.key("on", 70, 100)                                            # neuer Anschlag: neuer Akkord
    assert {n for _, n in run(a, p, 100)} == {70}


def test_switching_moves_held_keys():
    p = dict(ParamStore().values)
    a = Arp(SR)
    a.key("on", 60, 90)
    p["arp.on"] = "on"
    assert a.update(p) == [("off", 60, 0)]          # direkt gespielte Taste verstummt
    a.tick(512, p)
    p["arp.on"] = "off"
    ev = a.update(p)
    assert ("off", 60, 0) in ev and ev[-1] == ("on", 60, 90)    # Arp-Note aus, Taste klingt wieder


def test_follows_running_looper_grid():
    a, p = make()
    a.key("on", 60, 100)
    ons = run(a, p, 1, n=SR, pos=0.3)              # Looper steht bei Schlag 0,3
    assert ons[0][0] == round(0.2 * SR / 2)        # erster Schritt auf Schlag 0,5


def test_engine_routes_keys_and_looper_records_arp():
    params = ParamStore()
    params.set("arp.on", "on")
    params.set("arp.rate", "1/4")
    eng = Engine(params, SR, seed=1)
    eng.looper.command("record")
    eng.looper.tick(int(4 * SR / 2), 120.0, 4)     # wartet: die erste Arp-Note startet die Aufnahme
    eng.note_on(60, 100)
    eng.note_on(64, 100)
    for _ in range(int(2.1 * SR / 512)):            # ~4 Schlaege
        eng.render(512)
    ons = [(round(e[0], 2), e[3]) for e in eng.looper.events if e[2] == "on"]
    assert [n for _, n in ons[:4]] == [60, 64, 60, 64]
    assert all(abs(t - round(t)) < 0.02 for t, _ in ons)   # auf den Schlaegen, nicht auf Blockanfaengen
    assert len(eng.voices.active()) <= 2


def test_off_by_default_changes_nothing():
    params = ParamStore()
    eng = Engine(params, SR, seed=1)
    eng.note_on(60, 100)
    eng.render(512)
    assert [v.note for v in eng.voices.active()] == [60]


def _play_and_release(params, eng, keys, blocks_held):
    for n in keys:
        eng.note_on(n, 100)
    for _ in range(blocks_held):
        eng.render(512)
    for n in keys:
        eng.note_off(n)


def test_release_during_arp_note_leaves_nothing_hanging():
    """Regression: Tasten los, waehrend eine Arp-Note klang -> Note-Off ging verloren (Absturz im Block)."""
    params = ParamStore()
    params.set("arp.on", "on")
    eng = Engine(params, SR, seed=1)
    _play_and_release(params, eng, [60, 64], 3)            # mitten im ersten Schritt loslassen
    for _ in range(20):
        eng.render(512)
    assert not [v for v in eng.voices.active() if not v.released]


def test_hold_then_off_silences():
    """Paul: Arp mit Hold gespielt, wieder auf aus -> nichts darf weiterklingen."""
    params = ParamStore()
    params.set("arp.on", "hold")
    eng = Engine(params, SR, seed=1)
    _play_and_release(params, eng, [60, 64, 67], 30)
    for _ in range(30):
        eng.render(512)
    assert sorted(eng.arp.notes()) == [60, 64, 67]                  # Hold: laeuft weiter
    params.set("arp.on", "off")
    for _ in range(5):
        eng.render(512)
    assert not [v for v in eng.voices.active() if not v.released]


def test_old_hold_mapping_moves_to_arp_control():
    from pynth.params import DROPPED, RENAMED_CONTROLS
    assert "arp.hold" in DROPPED and RENAMED_CONTROLS["arp.hold"] == "arp.on"
