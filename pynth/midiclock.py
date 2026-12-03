"""MIDI-Clock als Takt fuer den Looper (Regler looper.sync = "midi").

Eine Drum-Machine (oder DAW) schickt 24 Clock-Ticks pro Viertel und Start/Stop/Continue,
z.B. ueber den MIDI-Eingang der Soundkarte. MidiClock laeuft im MIDI-Thread (midi.py ruft
nur `message` auf):
- Tempo: Gerade durch die Ankunftszeiten der letzten WINDOW Ticks (kleinste Quadrate). Das
  glaettet das Zittern von USB und Threads und folgt einer Tempo-Aenderung in ~2 Schlaegen.
- Position: Ticks seit Start (bzw. seit der Song Position bei Continue) = Schlaege seit der Eins.
- Start und Continue = Looper Play (von vorn), Stop = Looper Stop. Nur wenn Sync an ist.
- Der BPM-Regler zeigt das Tempo gerundet und wird erst ab HYST BPM Abstand nachgezogen,
  damit die Anzeige nicht zappelt. Die Engine nimmt das genaue Tempo, nicht den Regler.

Der Audio-Thread liest nur `now()` (ein Tupel, kein Lock, #65) und haengt den Looper daran
(Looper.follow): Tempo direkt, Phase sanft nachgezogen, Vorzaehler auf die naechste Eins.

Mehrere Clock-Quellen (z.B. ein Keyboard mit Clock-Ausgang): die erste gewinnt, bis sie
TIMEOUT s schweigt.
"""
from __future__ import annotations

import time
from collections import deque

from .i18n import Msg

TICKS = 24          # Clock-Ticks pro Viertel (MIDI-Standard)
WINDOW = 48         # Ticks fuer die Tempo-Schaetzung (2 Schlaege)
MIN_TICKS = 6       # ab so vielen Ticks gilt die Schaetzung
TIMEOUT = 0.5       # s ohne Tick: keine Clock (der Looper laeuft mit dem BPM-Regler weiter)
HYST = 0.6          # BPM: so weit muss das Tempo vom angezeigten Wert weg sein
NAMES = {"start": "Start", "stop": "Stop", "continue": "Weiter"}


class MidiClock:
    def __init__(self, params, looper_cmd, clock=time.monotonic):
        self.params = params
        self.looper_cmd = looper_cmd        # Engine.looper_cmd
        self.clock = clock
        self.port: str | None = None        # Quelle, der gerade gefolgt wird
        self._ticks: deque = deque(maxlen=WINDOW)    # (Nummer, Ankunftszeit)
        self._n = -1                        # Ticks fortlaufend gezaehlt
        self._start: int | None = None      # Tick-Nummer der Eins; None = Clock gestoppt
        self._spp = 0                       # Song Position in Ticks (fuer Continue)
        self._last = -float("inf")
        # Fuer den Audio-Thread, nur als Ganzes zugewiesen: (a, b, start, letzter Tick),
        # Ankunftszeit von Tick k = a + b * k
        self.snap: tuple | None = None

    @property
    def on(self) -> bool:
        return self.params.values.get("looper.sync") == "midi"

    # ------------------------------ MIDI-Thread ------------------------------
    def message(self, kind: str, port: str = "", songpos: int = 0, t: float | None = None) -> Msg | None:
        """clock / start / stop / continue / songpos von `port`. Liefert eine Meldung fuer die Web-UI."""
        t = self.clock() if t is None else t
        if port != self.port:
            if self.port is not None and t - self._last < TIMEOUT:
                return None                 # andere Quelle laeuft noch
            self.port = port
            self._ticks.clear()
        if kind == "clock" and t - self._last > TIMEOUT:
            self._ticks.clear()             # Luecke: alte Zeiten taugen nicht fuers Tempo
        self._last = t
        if kind == "clock":
            self._n += 1
            self._ticks.append((self._n, t))
            self._fit()
            return None
        if kind == "songpos":
            self._spp = int(songpos) * 6    # Song Position zaehlt Sechzehntel
            return None
        if kind == "start":
            self._start, self._spp = self._n + 1, 0      # der naechste Tick ist die Eins
        elif kind == "continue":
            self._start = self._n + 1 - self._spp
        elif kind == "stop":
            if self._start is not None:
                self._spp = self._n + 1 - self._start    # Continue ohne Song Position: hier weiter
            self._start = None
        else:
            return None
        self._fit()
        if not self.on:
            return None
        self.looper_cmd("stop" if kind == "stop" else "play")
        return Msg("MIDI-Clock {name} -> Looper", name=Msg(NAMES[kind]))

    def _fit(self):
        pts = self._ticks
        if len(pts) < MIN_TICKS:
            self.snap = None
            return
        m = len(pts)
        sn = sum(k for k, _ in pts) / m
        st = sum(x for _, x in pts) / m
        var = sum((k - sn) ** 2 for k, _ in pts)
        b = sum((k - sn) * (x - st) for k, x in pts) / var       # Sekunden pro Tick
        if b <= 0:
            return
        self.snap = (st - b * sn, b, self._start, pts[-1][1])
        if self.on and len(pts) >= WINDOW // 2:
            bpm = 60.0 / (TICKS * b)
            if abs(bpm - self.params.values["looper.bpm"]) >= HYST:
                self.params.set("looper.bpm", round(bpm), source="midi")

    # ------------------------------ Audio-Thread ------------------------------
    def now(self, t: float) -> tuple | None:
        """(BPM, Schlaege seit der Eins oder None, wenn die Clock steht) oder None ohne Clock."""
        s = self.snap
        if s is None or t - s[3] > TIMEOUT:
            return None
        a, b, start, _ = s
        bpm = 60.0 / (TICKS * b)
        return bpm, None if start is None else ((t - a) / b - start) / TICKS
