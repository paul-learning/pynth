"""Engine-Smoke und Golden-Render.

Der Golden-Render faengt jede hoerbare Aenderung am Klang ab (fester Zufalls-Seed, feste Noten,
viele Module an). Verglichen wird die Lautheit (RMS) in 50-ms-Stuecken, mit kleiner Toleranz,
weil C-Kern und libm auf x86 und ARM minimal verschieden runden.

Klang absichtlich geaendert? Neu schreiben:  PYNTH_UPDATE_GOLDEN=1 python -m pytest tests/test_engine.py
und die geaenderte tests/golden_render.json mit committen (im PR sagen, warum).
"""
import json
import os
from pathlib import Path

import numpy as np
import pytest

from pynth import fast
from pynth.engine import Engine
from pynth.params import ParamStore

GOLDEN = Path(__file__).with_name("golden_render.json")
SR, BLOCK, SEG = 44100, 512, 2205

SETTINGS = {"fx.analog": 0.5, "fx.delay": 0.4, "fx.reverb_mix": 0.3, "lfo.depth": 0.4,
            "lfo.target": "filter", "filter.env_amount": 0.5, "filter.resonance": 0.5,
            "filter.drive": 0.3, "mix.noise": 0.05}
SCRIPT = [(0.0, "on", [57, 60, 64]), (0.8, "off", [57, 60, 64]), (1.0, "on", [45]),
          (1.3, "bend", 0.5), (1.6, "off", [45]), (1.7, "bend", 0.0)]
TOTAL = 2.5


def render() -> np.ndarray:
    params = ParamStore()
    for k, v in SETTINGS.items():
        params.set(k, v)
    eng = Engine(params, SR, seed=1)
    out, t = [], 0.0
    while t < TOTAL:
        for at, kind, arg in SCRIPT:
            if t <= at < t + BLOCK / SR:
                if kind == "bend":
                    eng.pitch_bend(arg)
                else:
                    for n in arg:
                        eng.note_on(n, 100) if kind == "on" else eng.note_off(n)
        out.append(eng.render(BLOCK))
        t += BLOCK / SR
    return np.concatenate(out)


def segment_rms(audio):
    n = len(audio) // SEG * SEG
    return np.sqrt((audio[:n].reshape(-1, SEG).astype(np.float64) ** 2).mean(axis=1))


def test_render_is_sane():
    audio = render()
    assert np.isfinite(audio).all()
    assert np.abs(audio).max() < 1.0              # tanh-Limiter
    assert segment_rms(audio)[:10].mean() > 0.01  # es klingt ueberhaupt


@pytest.mark.skipif(fast.lib is None, reason="Golden-Render gilt fuer den C-Kern")
def test_golden_render():
    got = segment_rms(render())
    if os.environ.get("PYNTH_UPDATE_GOLDEN"):
        GOLDEN.write_text(json.dumps({"rms": [round(float(x), 8) for x in got]}, indent=0) + "\n")
        pytest.skip("golden_render.json neu geschrieben")
    want = np.array(json.loads(GOLDEN.read_text())["rms"])
    assert got.shape == want.shape
    np.testing.assert_allclose(got, want, rtol=1e-3, atol=1e-6)


def test_panic_silences():
    params = ParamStore()
    eng = Engine(params, SR, seed=1)
    params.set("fx.reverb_mix", 0.0)
    params.set("fx.delay", 0.0)
    for n in (60, 64, 67):
        eng.note_on(n, 100)
    eng.render(BLOCK)
    eng.panic()
    eng.render(BLOCK)
    assert np.abs(eng.render(BLOCK)).max() < 1e-3
