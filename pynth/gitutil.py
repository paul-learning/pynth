"""Git im Checkout aufrufen (Update in update.py, Preset-Wiederherstellung in datadir.py)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path


def run(root: Path, *args, timeout: float = 30) -> subprocess.CompletedProcess:
    """git -C root args, ohne Passwort-Abfrage und mit englischer Ausgabe (wird ausgewertet).
    Wirft OSError/SubprocessError wie subprocess.run."""
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout,
                          env=dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0"))
