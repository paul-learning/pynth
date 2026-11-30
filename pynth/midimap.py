"""Direkt-Belegung: ein CC steuert einen Regler in allen Baenken (midi_map.json), plus deren Learn.

- Mapping: {"<kanal>:<cc>": "<param-id>"}, Kanal 1-16.
- Learn: in der Web-UI "L" am Regler druecken, dann Knopf am Controller drehen. Ist der Knopf
  ein Bank-Knob, landet der Regler in der aktiven Bank (controller.learn_direct), sonst hier.
- Knob-Baenke, Pads und Mod-Rad: controller.py (Vorrang vor dieser Belegung).

Threads: HTTP (learn, unmap) und MIDI (handle_cc, forget_spec). Das eigene Lock wird nie
gehalten, waehrend der Controller aufgerufen wird; darum gibt es keine Lock-Reihenfolge, und
der Controller darf von sich aus forget_spec aufrufen (on_learned).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from .params import RENAMED_CONTROLS as RENAMED
from .storage import load_json, save_json

log = logging.getLogger("pynth.midi")


class MidiMap:
    def __init__(self, params, map_file: Path, controller=None):
        self.params = params
        self.controller = controller
        self.file = Path(map_file)
        self.mapping: dict[str, str] = {}
        self.learn_target: str | None = None
        self.on_change = lambda: None            # Web-UI benachrichtigen (app.py)
        self._lock = threading.RLock()
        self._load()

    # ----------------------------- Datei -----------------------------
    def _load(self):
        data = load_json(self.file, {})
        if not isinstance(data, dict):
            data = {}
        raw = dict(data)
        data = {k: RENAMED.get(v, v) for k, v in data.items()}   # alte IDs uebernehmen
        self.mapping = {k: v for k, v in data.items() if v in self.params.params}
        if raw and self.mapping != raw:
            self._save()

    def _save(self):
        try:
            save_json(self.file, self.mapping, sort_keys=True, history=True)
        except OSError as e:
            log.warning("Kann %s nicht schreiben: %s", self.file, e)

    def info(self) -> dict:
        """Kopie: wird spaeter in einem HTTP-Thread zu JSON."""
        with self._lock:
            return {"map": dict(self.mapping), "learn": self.learn_target}

    # ----------------------------- Web -----------------------------
    def learn(self, pid: str | None):
        """Regler anlernen (pid None = abbrechen). Bricht ein Controller-Learn ab."""
        with self._lock:
            self.learn_target = pid if pid in self.params.params else None
        if pid and self.controller:
            self.controller.learn(None)          # nur ein Learn gleichzeitig
        self.on_change()

    def unmap(self, pid: str):
        log.info("Zuordnung von %s entfernt", pid)
        with self._lock:
            self.mapping = {k: v for k, v in self.mapping.items() if v != pid}
            self._save()
        if self.controller:
            self.controller.unassign_param(pid)
        self.on_change()

    def forget_spec(self, spec: str):
        """Eingang wurde als Controller-Knob/Pad gelernt -> alte Direkt-Belegung loeschen,
        sonst steuert ein Knopf je nach Weg mal das eine, mal das andere."""
        kind, _, key = spec.partition(":")
        with self._lock:
            if kind != "cc" or key not in self.mapping:
                return
            log.info("MIDI-Map: %s -> %s entfernt (jetzt Controller-Knob)", key, self.mapping[key])
            del self.mapping[key]
            self._save()
        self.on_change()

    # ----------------------------- MIDI -----------------------------
    def handle_cc(self, key: str, value: int) -> tuple[str, float] | None:
        """CC key ("1:74") aus dem MIDI-Thread. None = gehoert nicht hierher, sonst
        (Hinweistext, Anzeigedauer in s) fuer die Web-UI ("" = nichts zeigen)."""
        with self._lock:
            pid = self.learn_target
        hint: tuple[str, float] = ("", 0.0)
        if pid:
            in_bank, hint = self._learn(key, pid)
            if in_bank:
                return hint                      # Bank-Knob: Wert nicht setzen, das macht der Controller
        with self._lock:
            pid = self.mapping.get(key)
        if pid is None:
            return None
        self.params.set_norm(pid, value / 127.0, source="midi")
        return hint

    def _learn(self, key: str, pid: str) -> tuple[bool, tuple[str, float]]:
        in_bank, hint = False, ("", 0.0)
        if self.controller:
            in_bank, text, hold = self.controller.learn_direct(f"cc:{key}", pid)
            hint = (text, hold)
        with self._lock:
            self.mapping = {k: v for k, v in self.mapping.items() if v != pid}
            if in_bank:
                self.mapping.pop(key, None)
            else:
                self.mapping[key] = pid
                log.info("MIDI-Learn: %s -> %s", key, pid)
            self.learn_target = None
            self._save()
        self.on_change()
        return in_bank, hint
