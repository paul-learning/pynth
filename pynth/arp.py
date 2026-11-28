"""Arpeggiator (#38): macht aus gehaltenen Tasten ein laufendes Muster im Tempo.

Sitzt im Audio-Thread zwischen Event-Queue und Stimmen (Engine.render):
  - `key()` bekommt jede live gespielte Taste (auch wenn der Arp aus ist: so weiss er beim
    Einschalten, was gehalten wird).
  - `tick()` liefert pro Block die erzeugten Noten mit Sample-Versatz [(sample, kind, note, vel)],
    die Engine spielt sie wie live gespielte (Mono/Glide wirken mit, der Looper nimmt sie auf).

Tempo: der BPM-Regler des Loopers (looper.bpm). Laeuft der Looper, zaehlt der Arp auf dessen
Position, die Schritte liegen also auf dem Raster der Schleife (Schleifenlaenge ist immer ein
Vielfaches jeder Teilung). Sonst laeuft eine eigene Uhr, die mit der ersten Taste bei 0 startet.

Muster: hoch / runter / hoch-runter / zufaellig ueber 1-3 Oktaven, Gate fest 50 %.
Hold: das Muster laeuft nach dem Loslassen weiter, der naechste Anschlag nach dem Loslassen
aller Tasten ersetzt den alten Akkord.
"""
from __future__ import annotations

import math
import random

DIVISIONS = {"1/4": 1.0, "1/8": 0.5, "1/16": 0.25, "1/8T": 1.0 / 3.0}   # Schritt in Schlaegen
GATE = 0.5                # Anteil des Schritts, den eine Note klingt
SYNC_STATES = ("countin", "recording", "playing", "overdub")


class Arp:
    def __init__(self, samplerate: int, seed: int | None = None):
        self.sr = samplerate
        self.rng = random.Random(seed)
        self.on = False
        self.hold = False
        self.keys: list[int] = []       # gedrueckte Tasten, in Anschlag-Reihenfolge
        self.latched: list[int] = []    # Hold: Akkord, der weiterlaeuft
        self.vel = 100
        self.clock = 0.0                # eigene Uhr in Schlaegen (wenn der Looper steht)
        self.idx = 0                    # naechster Schritt im Muster
        self.playing: int | None = None     # klingende Arp-Note
        self.off_in = 0                 # Samples bis zu deren Note-Off
        self._running = False           # Muster laeuft (Noten da)

    # ------------------------------ Eingang ------------------------------
    def notes(self) -> list[int]:
        return self.latched if self.hold else self.keys

    def key(self, kind: str, note: int, vel: int = 0):
        """Live gespielte Taste (Audio-Thread)."""
        if kind == "on":
            if self.hold and not self.keys:         # neuer Akkord ersetzt den gehaltenen
                self.latched = []
            if note in self.keys:
                self.keys.remove(note)
            self.keys.append(note)
            if note not in self.latched:
                self.latched.append(note)
            self.vel = vel
        elif kind == "off" and note in self.keys:
            self.keys.remove(note)

    def update(self, p) -> list[tuple]:
        """Schalter an/aus und Hold uebernehmen (Blockanfang). Liefert Ereignisse fuer Versatz 0:
        beim Einschalten verstummen die direkt gespielten Tasten, beim Ausschalten klingen sie
        wieder direkt (und die Arp-Note geht aus)."""
        out = []
        on = p.get("arp.on") in ("on", "hold")
        hold = p.get("arp.on") == "hold"
        if hold != self.hold:
            self.hold = hold
            self.latched = list(self.keys)
        if on != self.on:
            self.on = on
            if on:
                out += [("off", n, 0) for n in self.keys]
                self.latched = list(self.keys)
                self._running = False
            else:
                out += self._stop()
                out += [("on", n, self.vel) for n in self.keys]
        return out

    def panic(self):
        self.keys, self.latched = [], []
        self.playing = None
        self._running = False

    def _stop(self) -> list[tuple]:
        self._running = False
        if self.playing is None:
            return []
        n, self.playing = self.playing, None
        return [("off", n, 0)]

    # ------------------------------ Muster ------------------------------
    def pattern(self, mode: str, octaves: int) -> list[int]:
        base = sorted(set(self.notes()))
        up = [n + 12 * o for o in range(octaves) for n in base]
        up = [n for n in up if n <= 127]
        if mode == "down":
            return up[::-1]
        if mode == "updown":
            return up + up[-2:0:-1]                 # Enden nicht doppelt
        return up                                   # "up" und "random" (Zufall waehlt daraus)

    def _next(self, p) -> int | None:
        pat = self.pattern(p.get("arp.mode", "up"), int(p.get("arp.octaves", 1)))
        if not pat:
            return None
        if p.get("arp.mode") == "random":
            return self.rng.choice(pat)
        n = pat[self.idx % len(pat)]
        self.idx = (self.idx + 1) % len(pat)
        return n

    # ------------------------------ Takt ------------------------------
    def tick(self, n: int, p, looper_pos: float | None = None) -> list[tuple]:
        """Einen Block (n Samples) weiter. looper_pos: Position des laufenden Loopers in
        Schlaegen am Blockanfang (dann laeuft der Arp synchron), sonst None."""
        if not self.on:
            return []
        out: list[tuple] = []
        rate = max(1.0, float(p.get("looper.bpm", 120.0))) / 60.0 / self.sr   # Schlaege pro Sample
        step = DIVISIONS.get(p.get("arp.rate", "1/8"), 0.5)
        has_notes = bool(self.notes())
        if not has_notes:
            out += [(0,) + e for e in self._stop()]     # Tasten los: Arp-Note sofort aus
            self.idx = 0
        elif not self._running and looper_pos is None:
            self.clock = 0.0                        # freie Uhr: erster Schritt sofort
            self.idx = 0
        t0 = self.clock if looper_pos is None else looper_pos
        if has_notes and not self._running:
            self._running = True
        # Note-Off der klingenden Note (Samples, ueberlebt Spruenge der Looper-Position)
        if self.playing is not None and self.off_in < n:
            out.append((max(0, self.off_in), "off", self.playing, 0))
            self.playing = None
        elif self.playing is not None:
            self.off_in -= n
        if has_notes:
            k = math.ceil(t0 / step - 1e-9)         # naechster Schritt ab Blockanfang
            while True:
                at = round((k * step - t0) / rate)
                if at >= n:
                    break
                at = max(0, at)
                if self.playing is not None:        # (nur bei sehr kurzen Schritten)
                    out.append((at, "off", self.playing, 0))
                    self.playing = None
                note = self._next(p)
                if note is not None:
                    out.append((at, "on", note, self.vel))
                    self.playing = note
                    self.off_in = round(GATE * step / rate) + at
                    if self.off_in < n:
                        out.append((self.off_in, "off", note, 0))
                        self.playing = None
                    else:
                        self.off_in -= n
                k += 1
        self.clock = t0 + n * rate
        out.sort(key=lambda e: e[0])
        return out
