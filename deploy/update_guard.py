"""Rueckweg nach einem Update aus der Web-UI (#62). Laeuft vor jedem Start von pynth.

Eingerichtet von deploy/install-system.sh als /usr/local/lib/pynth/update_guard.py, also
ausserhalb des Repos: ein kaputtes Update kann diesen Waechter nicht mit kaputt machen.
Aufruf aus deploy/pynth.service (ExecStartPre, als User pynth, Fehler werden ignoriert):
    python -I update_guard.py <repo> <datenordner>

Ablauf:
- Vor dem Neustart schreibt pynth <daten>/update-pending.json {"old", "new", "tries": 0}.
- Jeder Start zaehlt tries hoch. Meldet pynth "spielbereit", loescht es die Datei (alles gut).
- Ist die Datei nach MAX_TRIES Starts noch da (neuer Stand stuerzt ab oder wird nicht
  bereit, systemd startet neu), setzt dieser Waechter das Repo auf "old" zurueck und
  hinterlaesst <daten>/update-result.json fuer die Meldung in der Web-UI.

Bewusst ohne Import von pynth (der neue Stand koennte ja kaputt sein), darum hier ein
eigenes atomares Schreiben statt storage.save_json.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

PENDING = "update-pending.json"
RESULT = "update-result.json"
MAX_TRIES = 2              # so oft darf der neue Stand starten, beim naechsten Start zurueck


def _write(path: Path, data: dict):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _git(repo: Path, *args) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          timeout=60, env=env)


def guard(repo: Path, data: Path) -> str:
    """Liefert, was passiert ist: "none", "try" oder "rollback" (fuer Log und Tests)."""
    pending = data / PENDING
    try:
        p = json.loads(pending.read_text())
        old, tries = str(p["old"]), int(p.get("tries", 0)) + 1
    except FileNotFoundError:
        return "none"
    except (OSError, ValueError, KeyError, TypeError):
        pending.unlink(missing_ok=True)          # kaputt: lieber gar nichts tun als falsch
        return "none"
    if tries <= MAX_TRIES:
        _write(pending, {**p, "tries": tries})
        print(f"update_guard: neuer Stand, Start {tries} von {MAX_TRIES}", flush=True)
        return "try"
    r = _git(repo, "reset", "--hard", old)
    err = "" if r.returncode == 0 else (r.stderr or r.stdout).strip()[-300:]
    _write(data / RESULT, {"state": "rollback", "old": old, "new": p.get("new", ""),
                           "error": err, "time": time.time()})
    pending.unlink(missing_ok=True)              # nur ein Versuch, nie im Kreis
    print(f"update_guard: neuer Stand startet nicht, zurueck auf {old[:8]}"
          + (f" FEHLGESCHLAGEN: {err}" if err else ""), flush=True)
    return "rollback"


if __name__ == "__main__":
    try:
        guard(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception as e:                       # pynth soll trotzdem starten
        print(f"update_guard: {e}", flush=True)
