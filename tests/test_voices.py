"""Stimmen-Zuteilung (voices.py): Stealing, Pedal, Looper-Stimmen getrennt von live."""
import numpy as np

from pynth.params import ParamStore
from pynth.voices import MAX_VOICES, Voices


def make():
    return Voices(44100, np.random.default_rng(1)), dict(ParamStore().values)


def test_ninth_note_steals_oldest():
    vs, p = make()
    for n in range(60, 60 + MAX_VOICES + 1):
        vs.note_on(n, 100, p)
    notes = sorted(v.note for v in vs.active())
    assert len(notes) == MAX_VOICES and 60 not in notes and 60 + MAX_VOICES in notes


def test_pedal_holds_until_released():
    vs, p = make()
    vs.note_on(60, 100, p)
    vs.set_pedal(True, p)
    vs.note_off(60, p)
    assert not vs.active()[0].released
    vs.set_pedal(False, p)
    assert vs.active()[0].released


def test_looper_voices_do_not_touch_live_notes():
    vs, p = make()
    vs.note_on(60, 100, p, src=0)
    vs.note_on(60, 100, p, src=1)              # gleiche Note vom Looper: eigene Stimme
    assert len(vs.active()) == 2
    vs.release_looper(p)
    assert [v.released for v in vs.active() if v.src == 0] == [False]


def test_mono_last_note_wins_and_returns_to_held_key():
    vs, p = make()
    p["voice.mode"] = "mono"
    vs.note_on(60, 100, p)
    vs.note_on(64, 100, p)
    assert [v.note for v in vs.active()] == [64]        # eine Stimme, neue Taste uebernimmt
    vs.note_off(64, p)
    act = vs.active()
    assert [v.note for v in act] == [60] and not act[0].released    # zurueck zur gehaltenen Taste
    vs.note_off(60, p)
    assert vs.active()[0].released


def test_mono_legato_keeps_envelope_running():
    vs, p = make()
    p["voice.mode"] = "mono"
    vs.note_on(60, 100, p)
    v = vs.active()[0]
    v.t = 5000
    vs.note_on(62, 100, p)
    assert v.t == 5000                                  # Legato an: kein neuer Anschlag
    p["voice.legato"] = "off"
    vs.note_on(64, 100, p)
    assert v.t == 0 and len(vs.active()) == 1           # Legato aus: neu angeschlagen, gleiche Stimme


def test_glide_slides_from_last_note():
    vs, p = make()
    p["glide.time"] = 0.1
    vs.note_on(60, 100, p)
    v = vs.active()[0]
    assert v.pitch == 60.0                              # erste Note: nichts zum Gleiten
    vs.note_off(60, p)
    vs.note_on(72, 100, p)
    w = next(x for x in vs.active() if x.note == 72)
    assert w.pitch == 60.0
    vs.render([w], p, 2205, None)                       # 50 ms = halbe Glide-Zeit
    assert 60.0 < w.pitch < 72.0
    for _ in range(4):
        vs.render([w], p, 2205, None)
    assert w.pitch == 72.0                              # nach der Glide-Zeit angekommen


def test_no_glide_by_default():
    vs, p = make()
    vs.note_on(60, 100, p)
    vs.note_on(72, 100, p)
    assert all(v.pitch == v.note for v in vs.active())


def test_switch_poly_to_mono_with_held_chord_releases_everything():
    """Regression: Akkord poly gehalten, auf mono umgeschaltet, Tasten los -> eine Stimme blieb haengen."""
    vs, p = make()
    for n in (67, 62, 60, 65):
        vs.note_on(n, 100, p)
    p["voice.mode"] = "mono"
    for n in (65, 67, 60, 62):
        vs.note_off(n, p)
    assert not [v for v in vs.active() if not v.released]
