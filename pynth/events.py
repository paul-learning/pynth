"""Event-Bus fuer Live-Meldungen an die Browser (Server-Sent Events, /api/events).

Alle Event-Namen stehen hier an einer Stelle; `web/js/main.js` hoert genau auf diese
(Test: tests/test_events.py). Wer etwas melden will, ruft `bus.publish(NAME, daten)`.

Jeder Browser hat eine eigene Queue. Laeuft sie voll (Browser haengt), wird er
getrennt statt still Events zu verlieren: der Browser verbindet neu und laedt dabei
alles frisch (`es.onopen` in web/js/main.js).
"""
from __future__ import annotations

import queue
import threading

# Name -> was drinsteht
PARAM = "param"            # ein Regler: {id, value, source}
VALUES = "values"          # alle Werte nach Preset-Laden: {values, preset}
SCHEMA = "schema"          # Bereich eines Reglers geaendert: Param als dict
PRESETS = "presets"        # Preset-Liste: {presets, preset}
MIDI = "midi"              # MIDI-Geraete und Zuordnungen
MIDILAST = "midilast"      # zuletzt empfangene MIDI-Nachricht (Text)
MIDIRAW = "midiraw"        # MIDI-Monitor: eine Zeile
CONTROLLER = "controller"  # Controller-Baenke und Learn-Zustand
LOOPER = "looper"          # Looper-Zustand
STATUS = "status"          # Last, Stimmen, Pegel (jede Sekunde ohne andere Events)
WIFI = "wifi"              # WLAN-Zustand
SYSTEM = "system"          # Neustart/Herunterfahren
UPDATE = "update"          # Update-Fortschritt
RECORDER = "recorder"      # Aufnahme: an/aus, Laufzeit (live), Liste und freier Platz (recorder.py)
ENCODERS = "encoders"      # Encoder-Einheiten: Seite (gruen/rot), Belegung, gehaltener Knopf fuer die Encoder-Ansicht
MIDIOUT = "midiout"        # MIDI-Clock senden: Ausgaenge und Auswahl (clockout.py)
BLUETOOTH = "bluetooth"    # Bluetooth-MIDI: Funk an?, Geraete, laufende Aktion (btmidi.py)
BATTERY = "battery"        # Akku: Ladestand, laedt?, Warnung; None = kein PiSugar (battery.py)

NAMES = frozenset({PARAM, VALUES, SCHEMA, PRESETS, MIDI, MIDILAST, MIDIRAW, CONTROLLER,
                   LOOPER, STATUS, WIFI, SYSTEM, UPDATE, RECORDER, ENCODERS, MIDIOUT, BLUETOOTH,
                   BATTERY})

QUEUE_SIZE = 500


class Subscription:
    """Eine Browser-Verbindung. `dropped` wird gesetzt, wenn die Queue voll lief."""

    def __init__(self):
        self.q: queue.Queue = queue.Queue(maxsize=QUEUE_SIZE)
        self.dropped = False

    def get(self, timeout: float):
        """Naechstes (event, data); queue.Empty nach timeout."""
        return self.q.get(timeout=timeout)


class EventBus:
    def __init__(self):
        self._subs: list[Subscription] = []
        self._lock = threading.Lock()

    def subscribe(self) -> Subscription:
        s = Subscription()
        with self._lock:
            self._subs.append(s)
        return s

    def unsubscribe(self, s: Subscription):
        with self._lock:
            if s in self._subs:
                self._subs.remove(s)

    def count(self) -> int:
        return len(self._subs)

    def publish(self, event: str, data):
        with self._lock:
            subs = list(self._subs)
        for s in subs:
            try:
                s.q.put_nowait((event, data))
            except queue.Full:
                s.dropped = True              # SSE-Schleife in web.py trennt die Verbindung
                self.unsubscribe(s)
