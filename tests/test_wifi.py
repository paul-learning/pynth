"""Hotspot-Passwort (#67): kein festes Passwort mehr im Repo, einmal zufaellig, in der Web-UI aenderbar."""
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

from pynth import wifi

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "pynth-wifi"


@pytest.mark.parametrize("pw,ok", [
    ("12345678", True), ("a" * 63, True), ("mit Leer zeichen!", True),
    ("1234567", False), ("a" * 64, False), ("", False), (None, False),
    ("Größe12345", False), ("zeile\nzwei1", False),
])
def test_check_psk(pw, ok):
    if ok:
        assert wifi.check_psk(pw) == pw
    else:
        with pytest.raises(ValueError):
            wifi.check_psk(pw)


class _Res:
    def __init__(self, rc=0, out=""):
        self.returncode, self.stdout, self.stderr = rc, out, ""


def test_hotspot_info_und_setzen(monkeypatch):
    w = wifi.Wifi()
    calls = []

    def fake(cmd, stdin=None, timeout=0):
        calls.append((cmd, stdin))
        return _Res(0, "pynth\nabc-def-ghk-mnp\n") if cmd == "psk" else _Res(0, "Hotspot-Passwort geaendert\n")
    monkeypatch.setattr(w, "_helper", fake)
    info = w.hotspot_info()
    assert info["ok"] and info["ssid"] == "pynth" and info["password"] == "abc-def-ghk-mnp"
    assert (info["min"], info["max"]) == (8, 63)             # Grenzen kommen vom Server

    with pytest.raises(ValueError):
        w.set_hotspot_psk("kurz")
    assert w.set_hotspot_psk("neues passwort") is True
    for _ in range(100):
        if w.busy is None and w.last:
            break
        time.sleep(0.01)
    assert ("setpsk", "neues passwort\n") in calls
    assert w.last == {"ok": True, "msg": "Hotspot-Passwort geaendert"}


def test_hotspot_info_ohne_setup(monkeypatch):
    w = wifi.Wifi()
    monkeypatch.setattr(w, "_helper", lambda *a, **k: _Res(1, ""))
    info = w.hotspot_info()
    assert not info["ok"] and info["password"] is None and info["error"] == wifi.MSG_PSK_MISSING


def test_kein_festes_passwort_im_repo():
    for f in (p for p in (ROOT / "deploy").rglob("*") if p.is_file()):
        text = f.read_text(errors="ignore")
        assert not re.search(r"^\s*HOTSPOT_PSK=pynthpynth", text, re.M), f


# --- das root-Skript selbst, mit einem nmcli-Ersatz -------------------------------------------
@pytest.fixture
def script(tmp_path):
    if shutil.which("bash") is None or shutil.which("flock") is None:
        pytest.skip("bash/flock fehlt")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "nmcli.log"
    fake = bin_ / "nmcli"
    fake.write_text(f'#!/bin/bash\necho "$*" >> {log}\nexit 0\n')
    fake.chmod(0o755)
    src = SCRIPT.read_text()
    src = src.replace("RUN=/run/pynth-wifi", f"RUN={tmp_path}/run")
    src = src.replace("PSK_FILE=/var/lib/pynth-wifi/hotspot-psk", f"PSK_FILE={tmp_path}/lib/hotspot-psk")
    src = src.replace("/etc/default/pynth-wifi", f"{tmp_path}/default")
    s = tmp_path / "pynth-wifi"
    s.write_text(src)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}

    def run(cmd, stdin=""):
        return subprocess.run(["bash", str(s), cmd], input=stdin, capture_output=True, text=True,
                              env=env, timeout=20)
    return run, tmp_path, log


def test_script_erzeugt_passwort_einmal(script):
    run, tmp, _ = script
    r = run("psk")
    assert r.returncode == 0, r.stderr
    ssid, pw = r.stdout.splitlines()
    assert ssid == "pynth" and re.fullmatch(r"[a-z2-9]{3}(-[a-z2-9]{3}){3}", pw)
    assert run("psk").stdout.splitlines()[1] == pw                 # bleibt gleich
    f = tmp / "lib" / "hotspot-psk"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE(f.parent.stat().st_mode) == 0o700


def test_script_altes_standardpasswort_wird_nicht_uebernommen(script):
    run, tmp, _ = script
    (tmp / "default").write_text("HOTSPOT_SSID=pynth\nHOTSPOT_PSK=pynthpynth\n")
    assert run("psk").stdout.splitlines()[1] != "pynthpynth"


def test_script_eigenes_passwort_aus_default_wird_uebernommen(script):
    run, tmp, _ = script
    (tmp / "default").write_text("HOTSPOT_SSID=Bühne\nHOTSPOT_PSK='mein eigenes'\n")
    assert run("psk").stdout.splitlines() == ["Bühne", "mein eigenes"]


def test_script_setpsk(script):
    run, tmp, log = script
    r = run("setpsk", "kurz\n")
    assert r.returncode == 2 and "8 bis 63" in r.stdout
    r = run("setpsk", "neu und lang genug\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == "Hotspot-Passwort geaendert"
    assert run("psk").stdout.splitlines()[1] == "neu und lang genug"
    assert "wifi-sec.psk neu und lang genug" in log.read_text()     # Profil bekommt das neue Passwort
