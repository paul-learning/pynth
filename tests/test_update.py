"""Update mit Rueckweg (#62): Probelauf vor dem Neustart, Waechter nach dem Neustart."""
import importlib.util
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from pynth import system, update

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("update_guard", ROOT / "deploy" / "update_guard.py")
guard_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard_mod)


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


def commit(repo, text):
    (repo / "f.txt").write_text(text)
    git(repo, "add", "f.txt")
    git(repo, "commit", "-qm", text)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path):
    """origin (bare) und ein Klon auf main wie am Pi."""
    origin, pi, work = tmp_path / "origin.git", tmp_path / "pi", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    git(work, "checkout", "-qb", "main")
    commit(work, "alt")
    git(work, "push", "-q", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(origin), str(pi)], check=True)
    commit(work, "neu")
    git(work, "push", "-q", "origin", "main")
    data = tmp_path / "data"
    data.mkdir()
    return pi, data


def test_guard_rolls_back_after_two_failed_starts(repos):
    pi, data = repos
    old = git(pi, "rev-parse", "HEAD")
    git(pi, "pull", "-q", "--ff-only", "origin", "main")
    new = git(pi, "rev-parse", "HEAD")
    assert guard_mod.guard(pi, data) == "none"
    (data / update.PENDING).write_text(json.dumps({"old": old, "new": new, "tries": 0}))
    assert guard_mod.guard(pi, data) == "try"            # 1. Start im neuen Stand
    assert guard_mod.guard(pi, data) == "try"            # 2. Start (z.B. nach Absturz)
    assert git(pi, "rev-parse", "HEAD") == new
    assert guard_mod.guard(pi, data) == "rollback"       # nie bereit geworden: zurueck
    assert git(pi, "rev-parse", "HEAD") == old
    assert not (data / update.PENDING).exists()
    assert guard_mod.guard(pi, data) == "none"           # nie im Kreis
    res = json.loads((data / update.RESULT).read_text())
    assert (res["old"], res["new"], res["error"]) == (old, new, "")


def test_guard_ignores_broken_pending_file(repos):
    pi, data = repos
    (data / update.PENDING).write_text("{kaputt")
    assert guard_mod.guard(pi, data) == "none"
    assert not (data / update.PENDING).exists()


def make_system(pi, data, monkeypatch, smoke_error=""):
    calls, said = [], []
    monkeypatch.setattr(system, "_sudo", lambda args, timeout=10: calls.append(args)
                        or subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(system, "_allowed", {})          # sudo -l merkt sich "ja" pro Prozess
    sysm = update.Updater(lambda ev, d: said.append(d), repo=pi, pin_file=data / "pin.json")
    monkeypatch.setattr(sysm, "_smoke_test", lambda: smoke_error)
    monkeypatch.setattr(sysm, "_precompile", lambda: None)
    return sysm, calls, said


def test_failed_smoke_test_resets_without_restart(repos, monkeypatch):
    pi, data = repos
    old = git(pi, "rev-parse", "HEAD")
    sysm, calls, said = make_system(pi, data, monkeypatch, smoke_error="ImportError: kaputt")
    sysm._do_update()
    assert git(pi, "rev-parse", "HEAD") == old
    assert calls == [] and not (data / update.PENDING).exists()
    assert said[-1]["state"] == "error" and "ImportError: kaputt" in str(said[-1]["msg"])


def test_good_update_restarts_and_is_confirmed_when_ready(repos, monkeypatch):
    pi, data = repos
    old = git(pi, "rev-parse", "HEAD")
    sysm, calls, said = make_system(pi, data, monkeypatch)
    sysm._do_update()
    new = git(pi, "rev-parse", "HEAD")
    assert new != old and calls == [system.RESTART]
    assert json.loads((data / update.PENDING).read_text()) == {"old": old, "new": new, "tries": 0}
    after, _, _ = make_system(pi, data, monkeypatch)    # neuer Prozess nach dem Neustart
    after.started()
    assert not (data / update.PENDING).exists()
    assert after.status()["update_state"] == "done"


def test_restart_killed_by_systemd_is_no_error(repos, monkeypatch):
    """systemd stoppt beim Neustart auch das sudo (Rueckgabe -15): keine Fehlermeldung, PENDING bleibt."""
    pi, data = repos
    sysm, calls, said = make_system(pi, data, monkeypatch)
    monkeypatch.setattr(system, "_sudo", lambda args, timeout=10: subprocess.CompletedProcess(args, -15, "", ""))
    sysm._do_update()
    assert (data / update.PENDING).exists()
    assert not any("fehlgeschlagen" in str(d) for d in said)


@pytest.fixture
def repos_req(tmp_path):
    """Wie repos, aber der neue Stand bringt requirements.txt mit."""
    origin, pi, work = tmp_path / "origin.git", tmp_path / "pi", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    git(work, "checkout", "-qb", "main")
    commit(work, "alt")
    git(work, "push", "-q", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(origin), str(pi)], check=True)
    (work / "requirements.txt").write_text("smbus2>=0.4,<1\n")
    git(work, "add", "requirements.txt")
    commit(work, "neu")
    git(work, "push", "-q", "origin", "main")
    data = tmp_path / "data"
    data.mkdir()
    return pi, data


def test_new_requirements_are_installed_before_test_run(repos_req, monkeypatch):
    pi, data = repos_req
    sysm, calls, said = make_system(pi, data, monkeypatch)
    pips = []
    monkeypatch.setattr(sysm, "_pip_install", lambda: pips.append(1) or "")
    sysm._do_update()
    assert pips == [1] and calls == [system.RESTART]
    assert sysm._requirements_pending() is None          # Stempel: beim naechsten Mal kein pip
    git(pi, "reset", "-q", "--hard", "HEAD~1")             # alter Stand, gleiche requirements: nichts
    (pi / "requirements.txt").write_text("smbus2>=0.4,<1\n")
    assert sysm._requirements_pending() is None
    (pi / "requirements.txt").write_text("smbus2>=0.5,<1\n")
    assert sysm._requirements_pending()


def test_failed_pip_resets_without_restart(repos_req, monkeypatch):
    pi, data = repos_req
    old = git(pi, "rev-parse", "HEAD")
    sysm, calls, said = make_system(pi, data, monkeypatch)
    monkeypatch.setattr(sysm, "_pip_install", lambda: "No matching distribution found for smbus2")
    sysm._do_update()
    assert git(pi, "rev-parse", "HEAD") == old and calls == []
    assert said[-1]["state"] == "error" and "No matching distribution" in str(said[-1]["msg"])
    assert not (data / update.REQ_STAMP).exists()          # naechstes Update versucht es wieder


def test_pip_install_uses_running_python(tmp_path, monkeypatch):
    (tmp_path / "requirements.txt").write_text("x\n")
    seen = []
    monkeypatch.setattr(update.subprocess, "run", lambda cmd, **kw: seen.append(cmd)
                        or subprocess.CompletedProcess(cmd, 0, "", ""))
    assert update.Updater(lambda *a: None, repo=tmp_path, pin_file=tmp_path / "pin.json")._pip_install() == ""
    assert seen[0][:4] == [sys.executable, "-m", "pip", "install"]
    assert seen[0][-1] == str(tmp_path / "requirements.txt")


def test_rollback_is_reported_after_start(repos, monkeypatch):
    pi, data = repos
    (data / update.RESULT).write_text(json.dumps({"old": "a" * 40, "new": "b" * 40, "error": ""}))
    sysm, _, _ = make_system(pi, data, monkeypatch)
    sysm.started()
    st = sysm.status()
    assert st["update_state"] == "error" and "aaaaaaaa" in str(st["update_log"][0])
    assert not (data / update.RESULT).exists()


def test_smoke_test_runs_new_code(tmp_path):
    """Probelauf: ein Stand, dessen --render abstuerzt, meldet den Fehler."""
    pkg = tmp_path / "pynth"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text("raise SystemExit('kaputt im neuen Stand')\n")
    sysm = update.Updater(lambda *a: None, repo=tmp_path, data=tmp_path)
    assert "kaputt im neuen Stand" in sysm._smoke_test()
    (pkg / "__main__.py").write_text(
        "import sys\nfrom pathlib import Path\nPath(sys.argv[sys.argv.index('--render') + 1]).write_bytes(b'x')\n")
    assert sysm._smoke_test() == ""


def test_notify_ready(tmp_path, monkeypatch):
    path = str(tmp_path / "notify")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(path)
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        system.notify_ready()
        assert s.recv(64) == b"READY=1"
    monkeypatch.delenv("NOTIFY_SOCKET")
    system.notify_ready()                                # ohne systemd: nichts


def test_guard_constants_match():
    assert (guard_mod.PENDING, guard_mod.RESULT) == (update.PENDING, update.RESULT)


def test_version_shows_commit_date_and_pr(repos, monkeypatch):
    pi, data = repos
    commit(pi, "Merge pull request #93 from paul/branch")
    sysm, _, _ = make_system(pi, data, monkeypatch)
    v = sysm.status()["version"]
    assert v["rev"] == git(pi, "rev-parse", "--short", "HEAD") and v["pr"] == 93
    assert v["date"].startswith("20") and v["rolled_back"] is False
    commit(pi, "Kleiner Fix (#7)")
    assert update.Updater(lambda *a: None, repo=pi).version()["pr"] == 7
    commit(pi, "ohne Nummer")
    assert update.Updater(lambda *a: None, repo=pi).version()["pr"] is None
    assert update.Updater(lambda *a: None, repo=data).version() == {}     # kein Git-Checkout


def test_version_marks_rollback(repos, monkeypatch):
    pi, data = repos
    (data / update.RESULT).write_text(json.dumps({"old": "a" * 40, "new": "b" * 40, "error": ""}))
    sysm, _, _ = make_system(pi, data, monkeypatch)
    sysm.started()
    assert sysm.status()["version"]["rolled_back"] is True


def test_addresses_for_system_card():
    """IP-Adressen fuer die System-Karte: ohne Loopback, Hotspot an 10.42.x erkannt."""
    out = ("1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever\n"
           "2: eth0    inet 192.168.1.20/24 brd 192.168.1.255 scope global dynamic eth0\\       valid_lft 1\n"
           "3: wlan0    inet 192.168.1.23/24 brd 192.168.1.255 scope global dynamic noprefixroute wlan0\n"
           "3: wlan0    inet 10.42.0.1/24 brd 10.42.0.255 scope global noprefixroute wlan0\n"
           "4: docker0    inet 172.17.0.1/16 scope global docker0\n")
    assert system.parse_addresses(out) == [
        {"iface": "eth0", "ip": "192.168.1.20", "kind": "lan"},
        {"iface": "wlan0", "ip": "192.168.1.23", "kind": "wlan"},
        {"iface": "wlan0", "ip": "10.42.0.1", "kind": "hotspot"},
        {"iface": "docker0", "ip": "172.17.0.1", "kind": "other"}]
    net = system.addresses()                    # echter Aufruf: darf nie werfen
    assert set(net) == {"host", "ips"} and isinstance(net["ips"], list)


def test_setup_commands_use_real_checkout(tmp_path):
    """#108: Hinweise in der UI nennen den echten Pfad des Checkouts, nicht /home/pynth fest."""
    st = system.System(lambda *a: None, repo=tmp_path).status()
    assert st["setup_cmd"] == f"sudo bash {tmp_path}/deploy/install-system.sh"
    from pynth.wifi import Wifi
    assert Wifi(repo=tmp_path).status()["setup_cmd"] == f"sudo bash {tmp_path}/deploy/install-wifi.sh"
    code = [*(ROOT / "pynth").glob("*.py"), *(ROOT / "web" / "js").glob("*.js")]
    hard = [f.name for f in code if "sudo bash /home/pynth" in f.read_text()]
    assert not hard, hard


def test_power_and_update_share_busy(repos, monkeypatch):
    pi, data = repos
    upd, _, _ = make_system(pi, data, monkeypatch)
    sysm = system.System(lambda *a: None, busy=upd.busy)
    assert upd.busy.take("update") is None
    r = sysm.power("reboot")
    assert r["ok"] is False and str(r["error"]) == "Läuft schon: Update"
