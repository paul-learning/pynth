"""Stimmen-Zuteilung (voices.py): Stealing, Pedal, Looper-Stimmen getrennt von live."""
import numpy as np
import pytest

from pynth.params import ParamStore
from pynth.voices import ATK_RC, EXP_K, MAX_VOICES, Voices, _env_at, _rel_at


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


def test_scalar_envelope_matches_block_formula():
    """#65: level() rechnet skalar; gleiche Kurve wie vorher mit numpy (Attack, RC-Kurve, Decay)."""
    a, d, s, start = 400.0, 3000.0, 0.4, 0.2
    t = np.arange(0.0, 6000.0, 37.0)
    for curve in (0.0, 0.5, 1.0):
        x = np.minimum(t / a, 1.0)
        x = x + curve * ((1.0 - np.exp(-ATK_RC * x)) / (1.0 - np.exp(-ATK_RC)) - x)
        want = np.where(t < a, start + (1.0 - start) * x, s + (1.0 - s) * np.exp(-EXP_K * (t - a) / d))
        got = [_env_at(float(ti), start, a, d, s, curve) for ti in t]
        np.testing.assert_allclose(got, want, rtol=1e-12)


def test_release_fades_to_zero_without_click():
    """Release endet genau bei 0: frueher brach die Stimme bei -60 dB ab, das knackte leise
    nach dem Ausklingen. C-Kern und level() rechnen dieselbe Kurve."""
    vs, p = make()
    p.update({"env.attack": 0.001, "env.sustain": 1.0, "env.release": 0.05,
              "osc1.wave": "saw", "mix.osc1": 1.0, "mix.osc2": 0.0})
    vs.note_on(60, 127, p)
    vs.render(vs.active(), p, 512, None)
    v = vs.list[0]
    vs.release(v, p)
    r = p["env.release"] * vs.sr
    blocks = []
    while v.active:
        t0 = v.t_rel
        _, env, _ = vs.render([v], p, 256, None)
        want = [_rel_at(t0 + i, v.rel_level, r) for i in range(256)]
        np.testing.assert_allclose(env, np.array(want) * v.vel, rtol=1e-9, atol=1e-12)
        blocks.append(env)
    env = np.concatenate(blocks)
    assert env[0] > 0.9
    assert env[int(r) - 1] < 1e-4          # vor dem Ende schon fast still ...
    assert np.all(env[int(r):] == 0.0)      # ... und ab t = r genau 0, bevor die Stimme aus geht
    assert _rel_at(0.0, 0.7, r) == pytest.approx(0.7)   # Start beim Pegel des Loslassens (kein Sprung)
