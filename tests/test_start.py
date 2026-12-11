"""Startpfad wie auf dem Pi (#104): echte Kommandozeile, echter Server, echte Web-UI.

- `python -m pynth --render` ist der Probelauf des Updates (system._smoke_test). Bricht er,
  rollt jedes Update zurueck, darum hier gegen den echten Stand.
- `python -m pynth --no-audio --no-midi` startet app.build + app.run; die Web-UI muss alle
  Dateien liefern und ohne Fehler beenden (SIGTERM, wie systemd).
- Mit Playwright (CI): die Seite einmal im Browser laden, keine JS-Fehler in der Konsole.
  pytest sieht sonst keine Laufzeitfehler im Browser (Review-Lehre in CLAUDE.md).
"""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import wave
from pathlib import Path

import pytest

from pynth.web import STATIC, TEXTS_JS, UI_FILES

ROOT = Path(__file__).resolve().parent.parent


def _env(tmp_path):
    return dict(os.environ, PYNTH_DATA=str(tmp_path / "data"), PYNTH_LED="off", PYTHONUNBUFFERED="1")


def test_render_like_update_smoke_test(tmp_path):
    out = tmp_path / "check.wav"
    r = subprocess.run([sys.executable, "-m", "pynth", "--render", str(out)], cwd=ROOT,
                       env=_env(tmp_path), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    with wave.open(str(out)) as w:
        assert w.getnframes() > w.getframerate() * 5       # Demo ist 7 s lang
        frames = w.readframes(w.getnframes())
    assert any(frames), "nur Stille"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.read()


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    """pynth ohne Soundkarte und MIDI, wie `python -m pynth` auf dem Pi."""
    tmp = tmp_path_factory.mktemp("start")
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "pynth", "--no-audio", "--no-midi", "--host", "127.0.0.1",
                             "--port", str(port)], cwd=ROOT, env=_env(tmp),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 60
    while True:
        try:
            _get(base + "/api/state")
            break
        except OSError:
            if proc.poll() is not None or time.monotonic() > deadline:
                proc.kill()
                pytest.fail("pynth startet nicht:\n" + proc.communicate()[0])
            time.sleep(0.2)
    yield proc, base
    if proc.poll() is None:
        proc.kill()
        proc.communicate()


def test_server_starts_and_serves_ui(running):
    _, base = running
    status, body = _get(base + "/api/state")
    st = json.loads(body)
    assert status == 200 and st["schema"] and st["values"] and st["looper"]["state"]
    for path in ["/", TEXTS_JS, *UI_FILES, *STATIC]:
        status, body = _get(base + path)
        assert status == 200 and body, path


def test_browser_loads_ui_without_errors(running):
    sync_api = pytest.importorskip("playwright.sync_api")
    _, base = running
    errors = []
    with sync_api.sync_playwright() as pw:
        exe = os.environ.get("PYNTH_CHROMIUM")          # vorinstalliertes Chromium statt Download
        browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(base + "/")
        page.wait_for_selector("#groups .card")           # build() ist durch: Schema kam an
        page.wait_for_timeout(1500)                       # erstes Status-Event ueber SSE
        browser.close()
    assert not errors, errors


def test_held_keyboard_note_is_released_when_window_loses_focus(running):
    """Windows-Benachrichtigung nimmt den Fokus: das keyup kommt nie, die Note darf nicht haengen."""
    sync_api = pytest.importorskip("playwright.sync_api")
    _, base = running
    notes = []
    with sync_api.sync_playwright() as pw:
        exe = os.environ.get("PYNTH_CHROMIUM")
        browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        page = browser.new_page()
        page.on("request", lambda r: notes.append(json.loads(r.post_data))
                if r.url.endswith("/api/note") else None)
        page.goto(base + "/")
        page.wait_for_selector("#groups .card")
        page.keyboard.down("a")                           # C spielt, keyup kommt nie
        page.wait_for_function("document.querySelector('.key.down')")
        page.evaluate("window.dispatchEvent(new Event('blur'))")
        page.wait_for_function("!document.querySelector('.key.down')")
        page.wait_for_timeout(300)
        browser.close()
    on = [n["note"] for n in notes if n.get("on")]
    off = [n["note"] for n in notes if not n.get("on")]
    assert on and off == on, notes


def test_encoder_view_rows_follow_units_and_keyboard_toggle(running, tmp_path):
    """Live-Ansicht: Encoder-Ansicht (ohne Einheit: Bank in einer Reihe; mit Einheiten: je Encoder eine
    Reihe nach encoders.LAYOUT, gehaltener Knopf zeigt "gedrueckt drehen"), Tastatur an/aus."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from pynth.controller import Controller
    from pynth.encoders import EncoderBinding, Unit
    from pynth.params import ParamStore
    b = EncoderBinding(Controller(ParamStore(), tmp_path / "c.json"))
    e1, e2 = Unit(0x41, 0, 3), Unit(0x41, 1, 4)
    b(e1, ("switch", 1))
    b(e2, ("switch", 0))
    b(e1, ("press", 0))                                                      # Knopf 1 gehalten
    view = {"units": [{"online": True, **b.view(e1)}, {"online": True, **b.view(e2)}]}
    _, base = running
    errors = []
    with sync_api.sync_playwright() as pw:
        exe = os.environ.get("PYNTH_CHROMIUM")
        browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/")
        page.wait_for_selector("#groups .card")
        if not page.evaluate("document.body.classList.contains('live')"):
            page.click("#viewbtn")
        assert not page.is_visible("#kbwrap")
        page.click("#kbbtn")
        assert page.is_visible("#kbwrap")
        page.click("#encbtn")
        tops = page.eval_on_selector_all("#liveknobs .lk", "ts => ts.map(t => t.getBoundingClientRect().top)")
        assert len(tops) == 8 and len(set(tops)) == 1                       # eine Reihe
        page.evaluate("v => setEnc(v)", view)
        tops = page.eval_on_selector_all("#liveknobs .lk", "ts => ts.map(t => t.getBoundingClientRect().top)")
        assert len(tops) == 16 and len(set(tops)) == 2                      # zwei Reihen
        names = page.eval_on_selector_all("#liveknobs .lk .nm", "e => e.map(x => x.textContent)")
        assert names[0] == "Waveform" and names[15] in ("Choose preset", "Preset wählen")   # gehalten: Welle
        assert page.eval_on_selector_all("#liveknobs .lk.red", "e => e.length") == 8
        assert page.inner_text("#livebank") == "Live · Global"                # Seite je Encoder
        loop = page.eval_on_selector("#liveloop", "e => e.getBoundingClientRect().height")
        assert loop < 90                                                     # Looper als schmale Leiste
        page.evaluate("setEnc({units: [{online: false}]})")
        assert page.inner_text("#livebank").lower().startswith("bank")
        page.click("#kbbtn")
        assert not page.is_visible("#kbwrap")
        browser.close()
    assert not errors, errors


def test_server_stops_cleanly_on_sigterm(running):
    """Zuletzt: systemd beendet mit SIGTERM, pynth sichert den Zustand und endet mit 0."""
    proc, _ = running
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=20)
    assert proc.returncode == 0, out
    assert "Beende" in out

