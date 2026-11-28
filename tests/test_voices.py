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
