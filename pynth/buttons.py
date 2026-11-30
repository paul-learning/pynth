"""Tasten am Controller: zaehlt ein MIDI-Ereignis als neuer Druck? (Weiter-Taste, Looper-Tasten)

Jeder physische Druck soll genau einmal zaehlen, egal ob das Pad "momentary" (an beim
Druecken, aus beim Loslassen) oder "toggle" (abwechselnd an/aus pro Druck) sendet:
- "an" zaehlt immer.
- "aus" kurz nach "an" ist nur das Loslassen.
- Kommen zweimal hintereinander "an" oder "aus", sendet das Pad im Toggle-Modus
  (mehrere Pads mit derselben Note) -> ab dann zaehlt jede Nachricht.
- CC direkt nach einem Program Change ist Bank-Select des Controller-Presets, kein Druck.

Kein eigenes Lock: wird nur unter dem Controller-Lock benutzt.
"""
from __future__ import annotations

import time

RELEASE_WINDOW = 0.8      # Loslassen so kurz nach dem Druecken = kein neuer Druck
PC_CC_GAP = 0.3           # CC 0 direkt nach Program Change ist Bank-Select des Presets, kein Pad


class ButtonPress:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._state: dict[str, dict] = {}       # letzter Zustand je Eingang
        self._last_pc = float("-inf")

    def program_change(self):
        self._last_pc = self.clock()

    def is_press(self, spec: str, kind: str, on: bool) -> bool:
        now = self.clock()
        if kind == "cc" and now - self._last_pc < PC_CC_GAP:
            return False
        st = self._state.setdefault(spec, {"on": None, "t": 0.0, "toggle": False})
        prev_on, prev_t = st["on"], st["t"]
        st["on"], st["t"] = on, now
        if prev_on is not None and prev_on == on:
            st["toggle"] = True
        if prev_on is None:
            return on                            # erstes "aus" (z.B. Loslassen direkt nach dem Anlernen)
        return on or st["toggle"] or not (prev_on is True and now - prev_t < RELEASE_WINDOW)
