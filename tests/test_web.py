import json
import threading
import urllib.error
import urllib.request

import pytest

from pynth.engine import Engine
from pynth.params import ParamStore
from pynth.presets import PresetStore
from pynth.app import build_web
from pynth.web import host_allowed, serve

ALLOWED = {"pynth.local", "pynth.home", "localhost"}


@pytest.mark.parametrize("host,ok", [
    ("pynth.local:8080", True), ("PYNTH.LOCAL", True), ("192.168.178.20:8080", True),
    ("[::1]:8080", True), ("10.42.0.1", True), ("localhost:8080", True),
    ("evil.com", False), ("pynth.evil.com:8080", False), ("pynth.local.evil.com", False),
    ("", False), (None, False),
])
def test_host_allowed(host, ok):
    assert host_allowed(host, ALLOWED) is ok


@pytest.fixture
def server(tmp_path):
    params = ParamStore()
    app = build_web(params.bus, params, Engine(params, 44100), PresetStore(tmp_path / "presets"), None,
                    None, {"audio": "aus"}, tmp_path / "pin.json", web_dir=tmp_path)
    httpd = serve(app, "127.0.0.1", 0)
    yield params, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def call(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_post_json_sets_param(server):
    params, base = server
    body = json.dumps({"id": "filter.cutoff", "value": 999}).encode()
    assert call(base + "/api/param", body, {"Content-Type": "application/json"}) == 200
    assert params.values["filter.cutoff"] == 999


def test_csrf_and_rebinding_are_refused(server):
    params, base = server
    body = json.dumps({"id": "filter.cutoff", "value": 111}).encode()
    assert call(base + "/api/param", body, {"Content-Type": "text/plain"}) == 403
    assert call(base + "/api/param", body, {"Content-Type": "application/json",
                                            "Origin": "https://evil.com"}) == 403
    assert call(base + "/api/state", headers={"Host": "evil.com"}) == 403
    assert params.values["filter.cutoff"] != 111
