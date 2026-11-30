"""Looper-Schleife ueber Neustart und Ausschalten retten (#95): `loop.json` in den Nutzerdaten.

Gespeichert werden nur die Original-Noten in Schlaegen (`Looper.events`); BPM, Takte, Click
und Quantisierung liegen schon in `state.json`. Laeuft im Haupt-Thread (5-s-Takt in
`app.run` und beim Ausschalten/Neustart), nie im Audio-Thread: der Looper zaehlt nur
`rev` hoch, hier wird verglichen und ueber `storage.save_json` atomar geschrieben.

Beim Start wird die Schleife geladen, der Looper steht dann gestoppt ("bereit"), kein Auto-Play.
Eine Schleife, die beim Ausschalten gerade aufgenommen wird, ist noch nicht fertig: dann bleibt
die zuletzt fertige Fassung in der Datei.
"""
from __future__ import annotations

import logging
import math
import threading
from pathlib import Path

from .storage import load_json, save_json

log = logging.getLogger("pynth.loop")
VERSION = 1
MAX_EVENTS = 20000          # Schutz gegen eine kaputte/riesige Datei


def _valid(e) -> tuple | None:
    """Ein gespeichertes Ereignis [t, seq, kind, note, vel, nid] pruefen, sonst None."""
    if not isinstance(e, (list, tuple)) or len(e) != 6:
        return None
    t, seq, kind, note, vel, nid = e
    if kind not in ("on", "off"):
        return None
    if not isinstance(t, (int, float)) or isinstance(t, bool) or not math.isfinite(t) or t < 0:
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (seq, note, vel, nid)):
        return None
    if not 0 <= note <= 127 or not 0 <= vel <= 127:
        return None
    return (float(t), seq, kind, note, vel, nid)


def parse(data) -> list[tuple]:
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        return []
    out = [v for v in (_valid(e) for e in data["events"][:MAX_EVENTS]) if v is not None]
    if len(out) != len(data["events"]):
        log.warning("loop.json: %d ungueltige Eintraege ignoriert", len(data["events"]) - len(out))
    return out


class LoopFile:
    def __init__(self, path: Path, looper):
        self.path = Path(path)
        self.looper = looper
        self._rev = None            # zuletzt gesicherte Fassung des Loopers
        self._last = None           # zuletzt geschriebener Inhalt (gleiche Schleife nicht neu schreiben)
        self._lock = threading.Lock()   # Hauptschleife und Ausschalten (HTTP-Thread) koennen zugleich sichern

    def load(self, bars: int = 4):
        events = parse(load_json(self.path))
        self.looper.restore(events, bars)
        self._rev = self.looper.rev
        self._last = [list(e) for e in events]
        if events:
            log.info("Looper-Schleife geladen (%d Ereignisse)", len(events))

    def save(self):
        """Sichern, falls sich die Schleife seit dem letzten Mal geaendert hat."""
        with self._lock:
            snap = self.looper.saved()
            if snap is None or snap[0] == self._rev:
                return
            rev, events = snap
            rows = [list(e) for e in events]
            if rows != self._last:
                try:
                    save_json(self.path, {"version": VERSION, "events": rows})
                except OSError as e:
                    log.warning("Kann %s nicht schreiben: %s", self.path, e)
                    return
                self._last = rows
            self._rev = rev
