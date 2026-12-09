"""Polyphone Synth-Engine.

Ablauf pro Audio-Block (z.B. 512 Samples). Hier steht nur der Ablauf; Stimmen in
voices.py, Effekte in fx.py:
  1. Note-/Bend-Events aus der Queue abarbeiten (thread-sicher); ist der Arpeggiator an
     (arp.py), gehen die Tasten an ihn, er liefert die Noten samplegenau im Tempo
  2. LFO fuer den ganzen Block berechnen
  3. Jede aktive Stimme: 2 Oszillatoren (+ Rauschen) * ADSR * Velocity
     (Poly/Mono, Legato und Glide: voices.py)
  4. Summe durch den Tiefpass (Ladder im C-Kern, Cutoff pro Sample). Cutoff-
     Modulation: LFO und Filter-Huellkurve. Das Filter ist eins fuer alle
     Stimmen, darum folgt es der hoechsten Stimmen-Huellkurve
     (paraphon: jeder neue Anschlag oeffnet es wieder).
  5. Waerme (sanfte Saettigung), Master-Lautstaerke (gerampt), Delay, Hall, Soft-Clip

Analog (fx.analog, 0 = exakt digital wie frueher): jede Stimme ist minimal
verstimmt und driftet langsam, Oszillatoren laufen frei (zufaellige Phase beim
Anschlag), die Attack laeuft als RC-Ladekurve und die Summe wird leicht
asymmetrisch gesaettigt (geradzahlige Obertoene) mit sanftem Hoehenabfall.

Alle Phasen (Oszillatoren, LFO) laufen ueber Blockgrenzen weiter, Filter und
Effekte behalten ihren Zustand -> keine Knackser zwischen Bloecken.
"""
from __future__ import annotations

import math
import queue
import time

import numpy as np

from . import dsp, fast, fx
from .arp import Arp
from .dsp import lfilter
from .looper import BAR_STEPS, RUNNING, Looper, bars_after
from .params import ParamStore
from .voices import Voices

# Pink-Noise-Filter (Paul Kellet, "economy"), Ausgang auf ~gleiche Lautheit wie White skaliert
PINK_B = np.array([0.049922035, -0.095993537, 0.050612699, -0.004408786])
PINK_A = np.array([1.0, -2.494956002, 2.017265875, -0.522189400])
PINK_GAIN = 12.0
LFO_SMOOTH_S = 0.002      # Square/Saw-LFO: Spruenge ueber ~2 ms glaetten (One-Pole)
LADDER_K_MAX = 4.15       # Resonanz 1 -> k knapp ueber 4: sanfte Selbstoszillation
LADDER_COMP = 0.5         # Bass-Ausgleich: Ladder verliert mit Resonanz Pegel
DRIVE_DB = 24.0           # Drive 1 = +24 dB in die Saettigung
DRIVE_MAKEUP = 0.55       # davon wird ein Teil am Ausgang wieder abgezogen
LADDER_GAIN = 1.3         # 24 dB/Okt. nimmt mehr Obertoene weg: Pegel wie beim alten Filter
HEADROOM = 0.25           # Pegel pro Stimme vor dem Filter; 8 Stimmen bleiben unter dem Limiter
FENV_OCT = 4.0            # filter.env_amount +-1 = +-4 Oktaven
SPLIT_GRID = 32           # Schleifen-Noten landen auf 32 Samples (0,7 ms) genau statt auf dem Blockanfang


class Engine:
    def __init__(self, params: ParamStore, samplerate: int = 44100, seed: int | None = None):
        self.params = params
        self.sr = samplerate
        self.events: queue.SimpleQueue = queue.SimpleQueue()
        self.bend = 0.0
        self.bend_now = 0.0       # Pitchbend am Ende des letzten Blocks (fuer weichen Verlauf)
        self.lfo_phase = 0.0
        self.ladder_state = np.zeros(4)       # Ladder-Zustand
        self.lfo_zi = np.zeros(1)             # Glaettung fuer Square/Saw-LFO
        c = math.exp(-1.0 / (LFO_SMOOTH_S * samplerate))
        self.lfo_smooth = (np.array([1.0 - c]), np.array([1.0, -c]))
        self.cutoff_now: float | None = None
        self.env_amount_now = 0.0
        self.volume = fx.MasterVolume()
        self.delay = fx.Delay(samplerate)
        self.hall = fx.Hall(samplerate)
        self.rng = np.random.default_rng(seed)    # seed: nur fuer Tests (reproduzierbarer Klang)
        self.voices = Voices(samplerate, self.rng)
        self.warmth = fx.Warmth(samplerate)
        self.pink_zi = np.zeros(3)
        self._ramp_cache: dict[int, np.ndarray] = {}
        self.looper = Looper(samplerate)       # Meldungen an die Web-UI: LooperReporter (app.py)
        self.metronome = fx.Metronome(samplerate)
        self.arp = Arp(samplerate, seed)
        self.clock = None                      # MidiClock (app.py): Takt von aussen bei looper.sync = "midi"
        # Fuer den MIDI-Clock-Ausgang (clockout.py), pro Block nur als Ganzes zugewiesen:
        # (Zeit des Blocks, Schlaege seit dem Looper-Start am Blockanfang, BPM, Starts, laeuft)
        self.transport: tuple | None = None
        self.stats = {"load": 0.0, "voices": 0, "peak": 0.0, "blocks": 0, "underruns": 0,
                      "load_max": 0.0}

    # ---------- thread-sichere Steuerung (MIDI-Thread, Web-Thread) ----------
    def note_on(self, note: int, velocity: int = 100):
        if velocity <= 0:
            self.note_off(note)
        else:
            self.events.put(("on", int(note), int(velocity)))

    def note_off(self, note: int):
        self.events.put(("off", int(note), 0))

    def pitch_bend(self, value: float):
        """value -1..1"""
        self.events.put(("bend", 0, float(value)))

    def sustain_pedal(self, down: bool):
        self.events.put(("pedal", 0, bool(down)))

    def panic(self):
        self.events.put(("panic", 0, 0))

    def looper_cmd(self, cmd: str, source: str = "midi"):
        """"record" | "stop" | "play" | "clear" (wird im Audio-Thread ausgefuehrt),
        "bar_add" | "bar_remove": Schleife einen Takt laenger/kuerzer (sofort, ueber den Regler)."""
        if cmd in BAR_STEPS:
            self.params.set("looper.bars", bars_after(cmd, self.params.values["looper.bars"]), source=source)
        else:
            self.events.put(("loop", cmd, 0))

    # ------------------------------- Ereignisse -----------------------------
    def _handle_events(self, p):
        while True:
            try:
                kind, note, val = self.events.get_nowait()
            except queue.Empty:
                return
            if kind == "loop":
                if self.looper.command(note):
                    self.voices.release_looper(p)
                continue
            if kind in ("on", "off"):
                self.arp.key(kind, note, val)       # merkt sich die Tasten auch, wenn er aus ist
                if self.arp.on:
                    continue                        # Arp spielt (tick), der Looper nimmt dessen Noten auf
            if kind in ("on", "off", "pedal"):
                self.looper.capture(kind, note, val)
            self._apply(kind, note, val, p)

    def _apply(self, kind, note, val, p, src: int = 0):
        """Ein Ereignis ausfuehren. src 0 = live, 1 = Looper (eigene Stimmen)."""
        if kind == "on":
            self.voices.note_on(note, val, p, src)
        elif kind == "off":
            self.voices.note_off(note, p, src)
        elif kind == "bend":
            self.bend = val
        elif kind == "pedal":
            self.voices.set_pedal(val, p)
        elif kind == "panic":
            self.voices.panic()
            self.arp.panic()
            self.looper.command("stop")

    # ------------------------------- Rendering ------------------------------
    def _ramp(self, n: int) -> np.ndarray:
        r = self._ramp_cache.get(n)
        if r is None:
            r = self._ramp_cache[n] = np.arange(n, dtype=np.float64)
        return r

    def _noise(self, kind: str, n: int) -> np.ndarray:
        white = self.rng.standard_normal(n) * 0.5
        if kind != "pink":
            return white
        pink, self.pink_zi = lfilter(PINK_B, PINK_A, white, zi=self.pink_zi)
        return pink * PINK_GAIN

    def render(self, n: int) -> np.ndarray:
        t0 = time.perf_counter()
        p = dict(self.params.values)        # Schnappschuss: Werte aendern sich nicht mitten im Block
        for kind, note, vel in self.arp.update(p):     # Arp an/aus: direkt gespielte Tasten umschalten
            self.looper.capture(kind, note, vel)
            self._apply(kind, note, vel, p)
        self._handle_events(p)
        now = time.monotonic()
        if self.clock is not None and p.get("looper.sync") == "midi":
            c = self.clock.now(now)
            if c:                                       # Tempo (und Stelle im Takt) von der Clock
                p["looper.bpm"] = self.looper.follow(*c)
        bpm = p.get("looper.bpm", 120.0)
        arp_ev = self.arp.tick(n, p, self.looper.pos if self.looper.state in RUNNING else None)
        for off, kind, note, vel in arp_ev:             # Looper nimmt die Arp-Noten auf (wie live)
            self.looper.capture(kind, note, vel, at=off * bpm / 60.0 / self.sr)
        click_on = p.get("looper.click") == "on"
        lp = self.looper
        self.transport = (now, lp.since, bpm, lp.starts, lp.state in RUNNING)
        loop_ev, clicks = self.looper.tick(n, bpm, p.get("looper.bars", 4),
                                           p.get("looper.quantize", "off"), click_on)
        if not loop_ev and not arp_ev:
            out = self._render(n, p)
        else:
            # Schleifen- und Arp-Noten sample-genau (auf SPLIT_GRID gerundet): Block an den Noten teilen
            q = [((off // SPLIT_GRID) * SPLIT_GRID, kind, note, vel, src)
                 for src, ev in ((0, arp_ev), (1, loop_ev)) for off, kind, note, vel in ev]
            bounds = sorted({0, n} | {a for a, *_ in q})
            parts = []
            for a, b in zip(bounds, bounds[1:]):
                for at, kind, note, vel, src in q:
                    if at == a:
                        self._apply(kind, note, vel, p, src=src)
                parts.append(self._render(b - a, p))
            out = np.concatenate(parts)
        if self.metronome.busy(clicks):
            out += self.metronome.render(n, clicks, p.get("looper.click_level", 0.5))
        out = np.tanh(out)                  # weicher Limiter statt hartem Clipping

        dur = n / self.sr
        st = self.stats
        inst = (time.perf_counter() - t0) / dur
        st["load"] = 0.8 * st["load"] + 0.2 * inst
        if inst > st["load_max"]:
            st["load_max"] = inst               # Spitze, setzt die Diagnose regelmaessig zurueck
        st["voices"] = len(self.voices.active())
        st["peak"] = float(np.max(np.abs(out))) if n else 0.0
        st["blocks"] += 1
        return out.astype(np.float32)

    def _render(self, n: int, p) -> np.ndarray:
        """Ein Stueck Audio (Stimmen, Filter, Effekte), noch ohne Limiter."""
        sr = self.sr
        ramp = self._ramp(n)

        # LFO
        rate = p["lfo.rate"]
        lfo = dsp.lfo_wave(p["lfo.wave"], (self.lfo_phase + ramp * rate / sr) % 1.0)
        if p["lfo.wave"] in ("square", "saw"):      # Spruenge ~2 ms weich machen, sonst Klick
            lfo, self.lfo_zi = lfilter(*self.lfo_smooth, lfo, zi=self.lfo_zi)
        self.lfo_phase = (self.lfo_phase + n * rate / sr) % 1.0
        target, depth = p["lfo.target"], p["lfo.depth"]
        if depth <= 0:
            target = "off"
        pitch_mod = 2.0 ** (lfo * depth * 2.0 / 12.0) if target == "pitch" else None
        # Pitchbend: pro Sample von altem zu neuem Wert gleiten (kein Treppeneffekt)
        b0, b1 = self.bend_now, self.bend
        self.bend_now = b1
        if b0 or b1:
            bend = 2.0 ** ((b0 + (b1 - b0) * (ramp + 1.0) / n) * p["bend.range"] / 12.0)
            pitch_mod = bend if pitch_mod is None else pitch_mod * bend

        # Analog-Drift (voices.py): Faktoren am Anfang des Stuecks
        det0 = self.voices.update_drift(p.get("fx.analog", 0.0), n)

        # Stimmen. Noise wird nur einmal pro Block erzeugt und mit der Summe der
        # Huellkurven multipliziert (klingt gleich, kostet nur einen Bruchteil).
        active = self.voices.active()
        amt0, amt1 = self.env_amount_now, p.get("filter.env_amount", 0.0)
        self.env_amount_now = amt1
        use_fenv = bool(amt0 or amt1) and bool(active)
        env_max = None
        if active:
            mix, env_sum, env_max = self.voices.render(active, p, n, pitch_mod, use_fenv, det0)
        else:
            mix, env_sum = np.zeros(n), np.zeros(n)
        # Filter-Huellkurve in Oktaven pro Sample (Amount gerampt gegen Zipper)
        fenv = None
        if use_fenv:
            amt = amt1 if amt0 == amt1 else amt0 + (amt1 - amt0) * ((ramp + 1.0) / n)
            fenv = env_max * (amt * FENV_OCT)
        if p["mix.noise"] > 0:
            mix += p["mix.noise"] * env_sum * self._noise(p["noise.type"], n)
        mix *= HEADROOM

        # Filter: Ladder mit Saettigung im C-Kern, Cutoff pro Sample
        cutoff = p["filter.cutoff"]
        prev = self.cutoff_now if self.cutoff_now is not None else cutoff
        self.cutoff_now = cutoff
        res, drive = p["filter.resonance"], p.get("filter.drive", 0.0)
        pre = 10.0 ** (drive * DRIVE_DB / 20.0)       # Vorverstaerkung in die Saettigung
        makeup = pre ** -DRIVE_MAKEUP                  # lauter wird es trotzdem etwas, wie analog
        lfo_f = lfo if target == "filter" else None
        out = self._filter_c(mix, n, ramp, prev, cutoff, res, pre, makeup * LADDER_GAIN, lfo_f, depth, fenv)
        return self._post(out, p, n, ramp, lfo, target, depth)

    def _filter_c(self, mix, n, ramp, prev, cutoff, res, pre, makeup, lfo, depth, fenv=None):
        """4-Pol-Ladder mit Saettigung, Cutoff pro Sample (weich auch bei voller LFO-Tiefe)."""
        lc0 = math.log(prev)
        logc = lc0 + (math.log(cutoff) - lc0) * ((ramp + 1.0) / n)
        if lfo is not None:
            logc = logc + lfo * (depth * 3.0 * math.log(2.0))     # +-3 Oktaven
        if fenv is not None:
            logc = logc + fenv * math.log(2.0)                      # Filter-Huellkurve
        cuts = np.exp(logc)
        np.clip(cuts, 20.0, 0.45 * self.sr, out=cuts)
        out = np.empty(n)
        k = LADDER_K_MAX * res
        fast.lib.ladder_lowpass(n, fast.ptr(mix), fast.ptr(out), fast.ptr(cuts), k, pre, makeup,
                                1.0 + LADDER_COMP * k, float(self.sr), fast.ptr(self.ladder_state))
        return out

    def _post(self, out, p, n, ramp, lfo, target, depth):
        """Effekte (fx.py): Waerme, Master-Lautstaerke/Tremolo, Delay, Hall."""
        analog = p.get("fx.analog", 0.0)
        if analog > 0:
            out = self.warmth.process(out, analog)
        out = self.volume.process(out, p["master.volume"], ramp, n,
                                  lfo if target == "volume" else None, depth)
        out = self.delay.process(out, p["fx.delay_time"], p["fx.delay"])
        return self.hall.process(out, p["fx.reverb_mix"], p["fx.reverb_size"])
