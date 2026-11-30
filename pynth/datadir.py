"""Ordner fuer Nutzerdaten, getrennt vom Git-Checkout.

Standard: ~/pynth-data (auf dem Pi /home/pynth/pynth-data), sonst --data oder PYNTH_DATA.
Darin: state.json, loop.json, controller.json, midi_map.json, pin.json, backups/ und presets/ (eigene
Presets). Die Start-Presets bleiben lesend im Repo (presets/). So aendert Pynth nie Dateien,
die Git verwaltet, und `git pull` beim Update kann nicht an lokalen Aenderungen scheitern.

Frueher lag alles im Repo. migrate() holt das beim ersten Start einmal in den Datenordner:
- Nutzerdateien (state.json usw., backups/) werden verschoben.
- Eigene Presets im Repo (von Git nicht verwaltet) werden verschoben.
- Ueberschriebene Start-Presets werden als eigene Presets kopiert, geloeschte werden
  ausgeblendet; danach stellt Git die Start-Presets im Repo wieder her.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from .presets import HIDDEN
from .storage import load_json, save_json

log = logging.getLogger("pynth.datadir")

USER_FILES = ("state.json", "controller.json", "midi_map.json", "pin.json")
SUFFIXES = ("", ".bak")
MARKER = ".migrated"


def default_dir() -> Path:
    env = os.environ.get("PYNTH_DATA")
    return Path(env).expanduser() if env else Path.home() / "pynth-data"


def prepare(data: Path, root: Path) -> Path:
    """Datenordner anlegen und beim ersten Mal die alten Daten aus dem Repo holen."""
    data = Path(data).expanduser().resolve()
    (data / "presets").mkdir(parents=True, exist_ok=True)
    if data != Path(root).resolve() and not (data / MARKER).exists():
        try:
            migrate(Path(root), data)
        except Exception:                       # nie den Start verhindern
            log.exception("Umzug der Nutzerdaten nach %s unvollstaendig", data)
        else:
            (data / MARKER).write_text("1\n")
    return data


def _git(root: Path, *args) -> subprocess.CompletedProcess | None:
    if not (root / ".git").exists() or not shutil.which("git"):
        return None
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=20,
                              env=dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0"))
    except (OSError, subprocess.SubprocessError):
        return None


def _move(src: Path, dst: Path):
    if not src.exists():
        return
    if dst.exists():
        log.warning("Umzug: %s gibt es schon, %s bleibt liegen", dst, src)
        return
    shutil.move(str(src), str(dst))
    log.info("Umzug: %s -> %s", src, dst)


def migrate(root: Path, data: Path):
    for name in USER_FILES:
        for suf in SUFFIXES:
            _move(root / (name + suf), data / (name + suf))
    _move(root / "backups", data / "backups")

    r = _git(root, "status", "--porcelain", "--untracked-files=all", "--", "presets")
    if r is None or r.returncode != 0:
        if (root / "presets").exists():
            log.info("Umzug: kein Git, Presets im Repo bleiben, wie sie sind")
        return
    restore, hidden = [], []
    for line in r.stdout.splitlines():
        code, path = line[:2], line[3:].strip().strip('"')
        f = root / path
        if not path.endswith(".json"):
            continue
        if code == "??":                                    # eigenes Preset im Repo
            _move(f, data / "presets" / f.name)
        elif "M" in code:                                   # Start-Preset ueberschrieben
            if not (data / "presets" / f.name).exists():
                shutil.copy2(f, data / "presets" / f.name)
                log.info("Umzug: geaendertes Start-Preset %s als eigenes Preset uebernommen", f.name)
            restore.append(path)
        elif "D" in code:                                   # Start-Preset geloescht
            shown = _git(root, "show", f"HEAD:{path}")
            if shown is not None and shown.returncode == 0:
                try:
                    hidden.append(json.loads(shown.stdout).get("name", f.stem))
                except ValueError:
                    pass
            restore.append(path)
    if hidden:
        names = load_json(data / HIDDEN, []) or []
        save_json(data / HIDDEN, sorted(set(names) | set(hidden)), backup=False)
        log.info("Umzug: geloeschte Start-Presets ausgeblendet: %s", ", ".join(hidden))
    if restore:
        r = _git(root, "checkout", "--", *restore)
        if r is None or r.returncode != 0:
            log.warning("Umzug: Start-Presets im Repo nicht wiederhergestellt: %s",
                        (r.stderr.strip() if r else "kein git"))
