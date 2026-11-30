"""Web-UI-Code: Umrechnung im Browser (web/js/core.js) = params.py (#74), Dateiliste vollstaendig."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from pynth.params import PARAMS
from pynth.web import STATIC, TEXTS_JS, UI_FILES

ROOT = Path(__file__).resolve().parent.parent
XS = [0.0, 0.001, 0.1, 0.25, 0.333, 0.5, 0.6667, 0.75, 0.9, 0.999, 1.0]


def test_ui_files_match_index_and_disk():
    html = (ROOT / "web" / "index.html").read_text()
    linked = re.findall(r'(?:src|href)="(/(?:js/[\w]+\.js|app\.css))"', html)
    assert linked[linked.index("/js/core.js") - 1] == TEXTS_JS   # Uebersetzungen vor dem Code
    linked.remove(TEXTS_JS)
    assert linked == list(UI_FILES)                 # gleiche Liste, gleiche Reihenfolge
    on_disk = {"/" + str(p.relative_to(ROOT / "web")) for p in (ROOT / "web").rglob("*") if p.suffix in (".js", ".css")}
    assert on_disk == set(UI_FILES)


def test_static_files_exist():
    # z.B. /wach.mp4 (Display anlassen): fehlt die Datei, bleibt der Fehler im Browser stumm
    for path in STATIC:
        assert (ROOT / "web" / path.lstrip("/")).is_file(), path


@pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")
def test_js_norm_matches_python():
    src = (ROOT / "web" / "js" / "core.js").read_text()
    funcs = "\n".join(re.search(rf"^function {name}\(.*?(?:^}}|}} *$)", src, re.M | re.S).group(0)
                      for name in ("roundEven", "fromNorm", "toNorm"))
    params = [{"id": p.id, "min": p.min, "max": p.max, "step": p.step, "curve": p.curve,
               "choices": list(p.choices)} for p in PARAMS]
    js = funcs + f"""
const P = {json.dumps(params)}, XS = {json.dumps(XS)}, out = {{}};
for (const p of P) out[p.id] = XS.map(x => {{ const v = fromNorm(p, x);
  return [v, p.choices.length ? null : toNorm(p, v)]; }});
console.log(JSON.stringify(out));"""
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    for p in PARAMS:
        for x, (v, n) in zip(XS, got[p.id]):
            want = p.from_norm(x)
            if p.choices:
                assert v == want, (p.id, x)
            else:
                assert v == pytest.approx(want, rel=1e-9, abs=1e-9), (p.id, x)
                assert n == pytest.approx(p.to_norm(want), rel=1e-9, abs=1e-9), (p.id, x)


def test_every_looper_state_has_text():
    from pynth import looper
    src = (ROOT / "pynth" / "looper.py").read_text()
    states = set(re.findall(r'_set\("(\w+)"\)', src)) | {"empty", "stopped"}
    assert states <= set(looper.STATE_TEXT) and set(looper.RUNNING) <= states
    info = looper.Looper(44100).info()
    assert info["text"] and info["label"] and info["running"] is False


def test_browser_has_no_copy_of_looper_rules():
    js = (ROOT / "web" / "js" / "looper.js").read_text()
    for copy in ("BEATS = 4", "'countin', 'recording'", "Math.min(32", ">= 30 &&", "'Takt +'", "Vorzähler: die"):
        assert copy not in js, copy


@pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")
@pytest.mark.parametrize("name", sorted(p.name for p in (ROOT / "web" / "js").glob("*.js")))
def test_js_syntax(name):
    r = subprocess.run(["node", "--check", str(ROOT / "web" / "js" / name)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def _top_level_names(src: str) -> set[str]:
    names = set(re.findall(r"^(?:async )?function (\w+)", src, re.M))
    for decl in re.findall(r"^(?:let|const) (.+?)(?:;|$)", src, re.M):
        names.update(re.findall(r"(?:^|,)\s*(\w+)\s*=", decl))
    return names


def test_ui_areas_do_not_call_each_other():
    """#106: core.js ist die Basis und kennt keinen Bereich; die Bereiche kennen sich nicht
    gegenseitig, sondern melden sich mit hook() an. Nur main.js (SSE, Start) verdrahtet."""
    js = {p.stem: p.read_text() for p in (ROOT / "web" / "js").glob("*.js")}
    areas = sorted(set(js) - {"core", "main"})
    defined = {name: _top_level_names(src) for name, src in js.items()}
    for user in ["core", *areas]:
        for owner in areas:
            if owner == user:
                continue
            used = sorted(n for n in defined[owner] if re.search(rf"(?<![\w.'#-]){n}\b", js[user]))
            assert not used, f"{user}.js benutzt {used} aus {owner}.js"
