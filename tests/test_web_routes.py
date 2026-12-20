"""Charakterisierung aller POST-Routen (ohne WLAN/System, die rufen sudo): Statuscode und Wirkung.
Abgesichert vor dem Umbau auf die Routen-Tabelle (#72)."""
import json
import urllib.error
import urllib.request

import pytest

from pynth.app import build_web
from pynth.controller import Controller
from pynth.engine import Engine
from pynth.midi import MidiManager
from pynth.midimap import MidiMap
from pynth.params import ParamStore
from pynth.presets import PresetStore
from pynth.web import serve

ROUTES = [
    ("/api/param", {"id": "filter.cutoff", "value": 999}, 200),
    ("/api/param", {"id": "filter.cutoff", "norm": 0.5}, 200),
    ("/api/param", {"id": "gibtsnicht", "value": 1}, 404),
    ("/api/param", {}, 404),
    ("/api/note", {"note": 60}, 200),
    ("/api/note", {"note": 60, "on": False}, 200),
    ("/api/note", {"note": "x"}, 400),
    ("/api/preset/save", {"name": "  Mein Sound  "}, 200),
    ("/api/preset/load", {"name": "Mein Sound"}, 200),
    ("/api/preset/rename", {"from": "Gibtsnicht", "to": "X"}, 404),
    ("/api/preset/rename", {"from": "Mein Sound", "to": " "}, 400),
    ("/api/preset/delete", {"name": "Mein Sound"}, 200),
    ("/api/midi/learn", {"id": "filter.cutoff"}, 200),
    ("/api/midi/learn", {"id": None}, 200),
    ("/api/midi/unmap", {"id": "filter.cutoff"}, 200),
    ("/api/ctrl/bank", {"bank": 1}, 200),
    ("/api/ctrl/learn", {"slot": "knob", "index": 0}, 200),
    ("/api/ctrl/learn", {"slot": None}, 200),
    ("/api/ctrl/clear", {"slot": "pad", "index": 2}, 200),
    ("/api/ctrl/assign", {"bank": 1, "knob": 7, "id": "lfo.rate"}, 200),
    ("/api/ctrl/bankname", {"bank": 1, "name": "Filter"}, 200),
    ("/api/ctrl/modwheel", {"id": "lfo.depth"}, 200),
    ("/api/ctrl/takeover", {"mode": "pickup"}, 200),
    ("/api/ctrl/bank", {}, 404),
    ("/api/looper", {"cmd": "record"}, 200),
    ("/api/looper", {"cmd": "bar_add"}, 400),
    ("/api/range", {"id": "looper.bpm", "min": 60, "max": 180}, 200),
    ("/api/range", {"id": "looper.bpm", "min": 100, "max": 100}, 400),
    ("/api/panic", {}, 200),
    ("/api/wifi/hotspot/password", {"password": "kurz"}, 400),     # gueltige rufen sudo
    ("/api/bluetooth/connect", {"address": "kaputt"}, 400),     # gueltige rufen bluetoothctl
    ("/api/bluetooth/forget", {}, 404),
    ("/api/midiout", {"port": "TR-8S"}, 404),                    # ohne ClockOut (wie --no-midi)
    ("/api/gibtsnicht", {}, 404),
]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("web")
    params = ParamStore()
    engine = Engine(params, 44100)
    ctl = Controller(params, tmp / "controller.json")
    midi = MidiManager(engine, params.bus, MidiMap(params, tmp / "midi_map.json", ctl), ctl)
    app = build_web(params.bus, params, engine, PresetStore(tmp / "presets"), midi, ctl, {"audio": "aus"},
                    tmp / "pin.json", web_dir=tmp)
    httpd = serve(app, "127.0.0.1", 0)
    yield app, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def post(url, data):
    req = urllib.request.Request(url, data=json.dumps(data).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.mark.parametrize("path,data,code", ROUTES, ids=[f"{p} {d}" for p, d, _ in ROUTES])
def test_route_status(server, path, data, code):
    _, base = server
    assert post(base + path, data)[0] == code


def test_route_effects(server):
    app, base = server
    post(base + "/api/preset/save", {"name": "  Neu  "})
    assert app.params.preset_name == "Neu" and "Neu" in app.presets.list()
    status, body = post(base + "/api/preset/rename", {"from": "Neu", "to": "Neuer"})
    assert body == {"ok": True, "name": "Neuer"} and app.params.preset_name == "Neuer"
    post(base + "/api/midi/learn", {"id": "lfo.rate"})
    assert app.midi.map.learn_target == "lfo.rate"
    post(base + "/api/ctrl/learn", {"slot": "knob", "index": 1})
    assert app.midi.map.learn_target is None and app.controller.learn_slot == ("knob", 1)
    post(base + "/api/midi/learn", {"id": "lfo.rate"})
    assert app.controller.learn_slot is None
    post(base + "/api/midi/learn", {"id": None})
    status, body = post(base + "/api/range", {"id": "looper.bpm", "min": 70, "max": 170})
    assert body["param"]["min"] == 70


def test_keepalive_antwort_ohne_nagle_verzoegerung(server):
    """Mehrere Anfragen ueber eine Keep-Alive-Verbindung (wie der Browser beim Regler-Drehen).
    Ohne TCP_NODELAY wartet jede Antwort ~40 ms auf das verzoegerte ACK: UI hinkt hinterher."""
    import http.client
    import statistics
    import time
    _, base = server
    host, port = base.removeprefix("http://").split(":")
    c = http.client.HTTPConnection(host, int(port), timeout=5)
    ts = []
    for i in range(15):
        t = time.perf_counter()
        c.request("POST", "/api/param", json.dumps({"id": "filter.cutoff", "value": 1000 + i}),
                  {"Content-Type": "application/json"})
        r = c.getresponse()
        r.read()
        assert r.status == 200
        ts.append(time.perf_counter() - t)
    c.close()
    assert statistics.median(ts) < 0.02
