"""C-Kern: Pflicht, und Konstanten in _kernel.c und Python bleiben gleich (ARCH-R1-4, #64)."""
import re

import pytest

from pynth import fast, voices

SRC = fast.SRC.read_text()


def c_define(name):
    m = re.search(rf"^#define {name}\s+([0-9.eE+-]+)", SRC, re.M)
    assert m, f"#define {name} fehlt in _kernel.c"
    return float(m.group(1))


def test_constants_match_python():
    assert c_define("EXP_K") == voices.EXP_K
    assert c_define("REL_FLOOR") == pytest.approx(voices.REL_FLOOR, rel=1e-15)
    assert c_define("ATK_RC") == pytest.approx(voices.ATK_RC, rel=1e-15)
    assert int(c_define("NVP")) == fast.NVP
    enum = re.search(r"enum\s*\{\s*(W_SINE[^}]*)\}", SRC).group(1)
    ids = {k.strip(): int(v) for k, v in (e.split("=") for e in enum.split(","))}
    names = {"W_SINE": "sine", "W_SAW": "saw", "W_SQUARE": "square", "W_TRI": "triangle"}
    assert {names[k]: v for k, v in ids.items()} == fast.WAVE_ID


def test_missing_compiler_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.setattr(fast, "_candidates", lambda tag: [tmp_path / f"kernel-{tag}.so"])
    monkeypatch.setenv("CC", str(tmp_path / "kein-compiler"))
    with pytest.raises(fast.KernelMissing, match="apt install gcc"):
        fast._load()
