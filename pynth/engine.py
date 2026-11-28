"""Polyphone Synth-Engine.

Ablauf pro Audio-Block (z.B. 8192 Samples):
  1. Note-/Bend-Events aus der Queue abarbeiten (thread-sicher)
  2. LFO fuer den ganzen Block berechnen
  3. Jede aktive Stimme: 2 Oszillatoren (+ Rauschen) * ADSR * Velocity
  4. Summe durch den Tiefpass (Ladder im C-Kern, Cutoff pro Sample; sonst Biquad
     in Teilbloecken). Cutoff-Modulation: LFO und Filter-Huellkurve. Das Filter
     ist eins fuer alle Stimmen, darum folgt es der hoechsten Stimmen-Huellkurve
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

from . import dsp, fast
from .dsp import lfilter
from .looper import Looper
from .params import ParamStore, delay_mix_feedback

MAX_VOICES = 8            # feste Polyphonie
VELOCITY_SENS = 0.6       # 0 = Anschlag egal, 1 = voll anschlagdynamisch
# Pink-Noise-Filter (Paul Kellet, "economy"), Ausgang auf ~gleiche Lautheit wie White skaliert
PINK_B = np.array([0.049922035, -0.095993537, 0.050612699, -0.004408786])
PINK_A = np.array([1.0, -2.494956002, 2.017265875, -0.522189400])
PINK_GAIN = 12.0
SUB_BLOCK = 256           # Filter-Teilblock ohne LFO (Cutoff-Glaettung)
SUB_BLOCK_LFO = 64        # mit LFO aufs Filter: feiner, sonst "treppt" der Cutoff hoerbar (Knackser)
LFO_SMOOTH_S = 0.002      # Square/Saw-LFO: Spruenge ueber ~2 ms glaetten (One-Pole)
LADDER_K_MAX = 4.15       # Resonanz 1 -> k knapp ueber 4: sanfte Selbstoszillation
LADDER_COMP = 0.5         # Bass-Ausgleich: Ladder verliert mit Resonanz Pegel
DRIVE_DB = 24.0           # Drive 1 = +24 dB in die Saettigung
DRIVE_MAKEUP = 0.55       # davon wird ein Teil am Ausgang wieder abgezogen
LADDER_GAIN = 1.3         # 24 dB/Okt. nimmt mehr Obertoene weg: Pegel wie beim alten Filter
HEADROOM = 0.25           # Pegel pro Stimme vor dem Filter; 8 Stimmen bleiben unter dem Limiter
FENV_OCT = 4.0            # filter.env_amount +-1 = +-4 Oktaven
EXP_K = 6.9   # exp(-6.9) ~ -60 dB: Decay/Release sind "fertig" nach der eingestellten Zeit
SPLIT_GRID = 32           # Schleifen-Noten landen auf 32 Samples (0,7 ms) genau statt auf dem Blockanfang
CLICK_GAIN = 0.5          # Click-Lautstaerke 1 -> Spitze 0,5 (betonte Eins), andere Schlaege leiser
CLICK_S = 0.03            # Dauer eines Clicks
# Analog-Paket (alles skaliert mit fx.analog 0..1)
SPREAD_CT = 4.0           # feste Streuung pro Stimme/Oszillator (Std.-Abw. in Cent bei analog 1)
DRIFT_CT = 3.0            # langsames Wandern der Tonhoehe (Std.-Abw. in Cent bei analog 1)
DRIFT_TAU = 1.5           # Zeitkonstante der Drift in s (deutlich unter 1 Hz)
ATK_RC = math.log(1.3 / 0.3)   # Attack laedt gegen 1,3 und erreicht 1 bei t = a (wie _kernel.c)
WARM_DRIVE = 1.0          # Waerme: Vorverstaerkung in die Kennlinie bei analog 1 (+6 dB)
WARM_BIAS = 0.2           # Asymmetrie -> geradzahlige Obertoene wie bei Roehre/Band
WARM_LP_HZ = (20000.0, 12000.0)   # sanfter Hoehenabfall: Einpol-Tiefpass bei analog 0..1
DC_HZ = 8.0               # Gleichanteil der asymmetrischen Kennlinie herausfiltern


def _click_sound(sr: int, freq: float, amp: float) -> np.ndarray:
    t = np.arange(int(CLICK_S * sr)) / sr
    env = np.exp(-t / (CLICK_S / 5)) * np.minimum(1.0, t * sr / 16)   # 16 Samples Anstieg: kein Knacks
    return amp * env * np.sin(2 * np.pi * freq * t)


class Voice:
    __slots__ = ("active", "note", "vel", "phase1", "phase2", "t", "start_level",
                 "released", "t_rel", "rel_level", "age", "held_by_pedal", "src", "idx")

    def __init__(self, idx: int = 0):
        self.idx = idx          # fester Platz: eigene Streuung/Drift wie ein Bauteil
        self.active = False
        self.note = -1
        self.vel = 0.0
        self.phase1 = 0.0
        self.phase2 = 0.0
        self.t = 0
        self.start_level = 0.0
        self.released = False
        self.t_rel = 0
        self.rel_level = 0.0
        self.age = 0
        self.held_by_pedal = False
        self.src = 0            # 0 = live gespielt, 1 = Looper (eigene Stimmen, stoeren sich nicht)


def _attack_curve(analog: float) -> float:
    """0 = lineare Attack, 1 = analoge RC-Kurve. Ab analog 0,5 voll analog."""
    return min(1.0, 2.0 * analog)


def _gated_env(t: np.ndarray, start: float, a: float, d: float, s: float,
               curve: float = 0.0) -> np.ndarray:
    """Attack (ab start_level, linear oder RC-Kurve) -> Decay (exponentiell auf Sustain)."""
    env = np.empty_like(t)
    m = t < a
    x = t[m] / a
    if curve > 0:
        x = x + curve * ((1.0 - np.exp(-ATK_RC * x)) / (1.0 - math.exp(-ATK_RC)) - x)
    env[m] = start + (1.0 - start) * x
    m = ~m
    env[m] = s + (1.0 - s) * np.exp(-EXP_K * (t[m] - a) / d)
    return env


class Engine:
    def __init__(self, params: ParamStore, samplerate: int = 44100, seed: int | None = None):
        self.params = params
        self.sr = samplerate
        self.voices = [Voice(i) for i in range(MAX_VOICES)]
        self.events: queue.SimpleQueue = queue.SimpleQueue()
        self.bend = 0.0
        self.bend_now = 0.0       # Pitchbend am Ende des letzten Blocks (fuer weichen Verlauf)
        self.pedal = False
        self.lfo_phase = 0.0
        self.filter_zi = np.zeros(2)          # Biquad-Zustand (numpy-Pfad)
        self.ladder_state = np.zeros(4)       # Ladder-Zustand (C-Pfad)
        self.lfo_zi = np.zeros(1)             # Glaettung fuer Square/Saw-LFO
        c = math.exp(-1.0 / (LFO_SMOOTH_S * samplerate))
        self.lfo_smooth = (np.array([1.0 - c]), np.array([1.0, -c]))
        self.cutoff_now: float | None = None
        self.volume_now: float | None = None
        self.env_amount_now = 0.0
        self.delay = dsp.FeedbackLine(int(1.6 * samplerate))
        self.reverb = dsp.Reverb(samplerate)
        self.rng = np.random.default_rng(seed)    # seed: nur fuer Tests (reproduzierbarer Klang)
        # Analog: Streuung (fest) und Drift (wandert) pro Stimme und Oszillator, in Einheiten
        self.spread = self.rng.standard_normal((MAX_VOICES, 2))
        self.drift = self.rng.standard_normal((MAX_VOICES, 2))
        self.detune_prev = np.ones((MAX_VOICES, 2))   # Faktor am Ende des letzten Stuecks
        self.warm_dc = np.zeros(1)
        self.warm_lp = np.zeros(1)
        self._warm_coef: tuple | None = None
        self.pink_zi = np.zeros(3)
        self._age = 0
        self._ramp_cache: dict[int, np.ndarray] = {}
        self.looper = Looper(samplerate, notify=lambda info: params.broadcast("looper", info))
        self._click_snd = (_click_sound(samplerate, 1000.0, 0.6), _click_sound(samplerate, 1600.0, 1.0))
        self._click_tail: list = []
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

    def looper_cmd(self, cmd: str):
        """"record" | "stop" | "play" | "clear" (wird im Audio-Thread ausgefuehrt)"""
        self.events.put(("loop", cmd, 0))

    # ---------------------------- Voice-Handling ----------------------------
    def _level(self, v: Voice, p) -> float:
        if not v.active:
            return 0.0
        sr = self.sr
        if v.released:
            return v.rel_level * math.exp(-EXP_K * v.t_rel / (p["env.release"] * sr))
        return float(_gated_env(np.array([float(v.t)]), v.start_level,
                                p["env.attack"] * sr, p["env.decay"] * sr, p["env.sustain"],
                                _attack_curve(p.get("fx.analog", 0.0)))[0])

    def _release(self, v: Voice, p):
        v.rel_level = self._level(v, p)
        v.released = True
        v.t_rel = 0
        v.held_by_pedal = False

    def _alloc(self, note: int, p, src: int = 0) -> Voice:
        pool = self.voices
        for v in pool:                                  # gleiche Note -> neu anschlagen
            if v.active and v.note == note and v.src == src:
                return v
        for v in pool:                                  # freie Stimme
            if not v.active:
                return v
        released = [v for v in pool if v.released]     # leiseste ausklingende Stimme
        if released:
            return min(released, key=lambda v: self._level(v, p))
        return min(pool, key=lambda v: v.age)           # sonst die aelteste (Voice Stealing)

    def _handle_events(self, p):
        while True:
            try:
                kind, note, val = self.events.get_nowait()
            except queue.Empty:
                return
            if kind == "loop":
                if self.looper.command(note):
                    self._loop_notes_off(p)
                continue
            if kind in ("on", "off", "pedal"):
                self.looper.capture(kind, note, val)
            self._apply(kind, note, val, p)

    def _loop_notes_off(self, p):
        for v in self.voices:
            if v.active and v.src == 1 and not v.released:
                self._release(v, p)

    def _apply(self, kind, note, val, p, src: int = 0):
        """Ein Ereignis ausfuehren. src 0 = live, 1 = Looper (eigene Stimmen)."""
        if kind == "on":
            v = self._alloc(note, p, src)
            v.start_level = self._level(v, p)       # Start ab aktuellem Pegel: kein Klick
            if not v.active:
                if p.get("fx.analog", 0.0) > 0:     # frei laufend: jeder Anschlag trifft eine andere Phase
                    v.phase1, v.phase2 = (float(x) for x in self.rng.random(2))
                else:
                    v.phase1 = v.phase2 = 0.0
            v.vel = (1.0 - VELOCITY_SENS) + VELOCITY_SENS * (val / 127.0)
            v.note, v.t, v.released, v.held_by_pedal, v.src = note, 0, False, False, src
            v.active = True
            self._age += 1
            v.age = self._age
        elif kind == "off":
            for v in self.voices:
                if v.active and v.note == note and v.src == src and not v.released:
                    if self.pedal and src == 0:     # Pedal gilt nur live (der Looper nimmt es mit auf)
                        v.held_by_pedal = True
                    else:
                        self._release(v, p)
        elif kind == "bend":
            self.bend = val
        elif kind == "pedal":
            self.pedal = val
            if not val:
                for v in self.voices:
                    if v.active and v.held_by_pedal and not v.released:
                        self._release(v, p)
        elif kind == "panic":
            for v in self.voices:
                v.active = False
            self.pedal = False
            self.looper.command("stop")

    # ------------------------------- Rendering ------------------------------
    def _ramp(self, n: int) -> np.ndarray:
        r = self._ramp_cache.get(n)
        if r is None:
            r = self._ramp_cache[n] = np.arange(n, dtype=np.float64)
        return r

    def _render_osc(self, wave, inc, phase, ramp, pitch_mod):
        """Alle Stimmen auf einmal: inc/phase haben Form (V,), Ergebnis (V, n)."""
        inc = np.minimum(inc, 0.45)[:, None]
        if pitch_mod is None:
            ph = phase[:, None] + inc * (ramp + 1.0)
            dt = inc
        else:
            dt = inc * pitch_mod[None, :]
            ph = phase[:, None] + np.cumsum(dt, axis=1)
        new_phase = ph[:, -1] % 1.0
        return dsp.oscillator(wave, ph % 1.0, dt), new_phase

    def _env(self, v: Voice, p, n, ramp):
        sr = self.sr
        a, d, s = p["env.attack"] * sr, p["env.decay"] * sr, p["env.sustain"]
        if v.released:
            r = p["env.release"] * sr
            env = v.rel_level * np.exp(-EXP_K * (v.t_rel + ramp) / r)
            v.t_rel += n
            if v.t_rel >= r:
                v.active = False
        else:
            env = _gated_env(v.t + ramp, v.start_level, a, d, s, _attack_curve(p.get("fx.analog", 0.0)))
            v.t += n
        return env * v.vel

    def _render_voices(self, voices, p, n, ramp, pitch_mod):
        """Alle aktiven Stimmen vektorisiert (eine numpy-Rechnung statt eine pro Stimme).
        Liefert (Summe Oszillatoren * Huellkurve, Summe der Huellkurven,
        groesste Huellkurve ohne Velocity)."""
        sr = self.sr
        semis = np.array([v.note - 69 for v in voices], dtype=np.float64)
        env = np.stack([self._env(v, p, n, ramp) for v in voices])
        osc = np.zeros((len(voices), n))
        for k, octave_key, extra in ((1, "osc1.octave", 0.0), (2, "osc2.octave", p["osc2.detune"] / 100.0)):
            level = p[f"mix.osc{k}"]
            attr = f"phase{k}"
            phase = np.array([getattr(v, attr) for v in voices])
            inc = 440.0 * 2.0 ** ((semis + 12 * p[octave_key] + extra) / 12.0) / sr
            inc = inc * self.detune_prev[[v.idx for v in voices], k - 1]
            if level > 0:
                sig, phase = self._render_osc(p[f"osc{k}.wave"], inc, phase, ramp, pitch_mod)
                osc += level * sig
            else:                                   # stumm: nur Phase weiterdrehen (spart CPU)
                adv = inc * (pitch_mod.sum() if pitch_mod is not None else n)
                phase = (phase + adv) % 1.0
            for v, ph in zip(voices, phase):
                setattr(v, attr, float(ph))
        vel = np.array([v.vel for v in voices])
        return (osc * env).sum(axis=0), env.sum(axis=0), (env / vel[:, None]).max(axis=0)

    def _render_voices_c(self, voices, p, n, pitch_mod, want_envmax=False, det0=None):
        """Wie _render_voices, aber die Schleife pro Sample laeuft im C-Kern.
        det0: Drift-Faktoren am Anfang des Stuecks (Ende = self.detune_prev)."""
        sr = self.sr
        curve = _attack_curve(p.get("fx.analog", 0.0))
        det1 = self.detune_prev
        if det0 is None:
            det0 = det1
        a, d, s = p["env.attack"] * sr, p["env.decay"] * sr, p["env.sustain"]
        r = p["env.release"] * sr
        w1, w2 = fast.WAVE_ID.get(p["osc1.wave"], 0), fast.WAVE_ID.get(p["osc2.wave"], 0)
        l1, l2 = float(p["mix.osc1"]), float(p["mix.osc2"])
        o1 = 12 * p["osc1.octave"]
        o2 = 12 * p["osc2.octave"] + p["osc2.detune"] / 100.0
        k = 440.0 / sr
        vp, ph = [], []
        for v in voices:
            semi = v.note - 69
            f1, f2 = k * 2.0 ** ((semi + o1) / 12.0), k * 2.0 ** ((semi + o2) / 12.0)
            i = v.idx
            vp += (w1, min(f1 * det0[i, 0], 0.45), l1,
                   w2, min(f2 * det0[i, 1], 0.45), l2,
                   1.0 if v.released else 0.0, v.t_rel if v.released else v.t,
                   v.start_level, a, d, s, v.rel_level, r, v.vel, curve,
                   min(f1 * det1[i, 0], 0.45), min(f2 * det1[i, 1], 0.45))
            ph += (v.phase1, v.phase2)
        vp = np.array(vp)
        ph = np.array(ph)
        mix, env_sum = np.zeros(n), np.zeros(n)
        env_max = np.zeros(n) if want_envmax else None
        pm = fast.ptr(pitch_mod) if pitch_mod is not None else None
        fast.lib.render_voices(len(voices), n, fast.ptr(vp), fast.ptr(ph), pm,
                               fast.ptr(mix), fast.ptr(env_sum),
                               fast.ptr(env_max) if want_envmax else None)
        for i, v in enumerate(voices):
            v.phase1, v.phase2 = float(ph[2 * i]), float(ph[2 * i + 1])
            if v.released:
                v.t_rel += n
                if v.t_rel >= r:
                    v.active = False
            else:
                v.t += n
        return mix, env_sum, env_max

    def _noise(self, kind: str, n: int) -> np.ndarray:
        white = self.rng.standard_normal(n) * 0.5
        if kind != "pink":
            return white
        pink, self.pink_zi = lfilter(PINK_B, PINK_A, white, zi=self.pink_zi)
        return pink * PINK_GAIN

    def render(self, n: int) -> np.ndarray:
        t0 = time.perf_counter()
        p = dict(self.params.values)        # Schnappschuss: Werte aendern sich nicht mitten im Block
        self._handle_events(p)
        click_on = p.get("looper.click") == "an"
        loop_ev, clicks = self.looper.tick(n, p.get("looper.bpm", 120.0), p.get("looper.bars", 4),
                                           p.get("looper.quantize", "aus"), click_on)
        if not loop_ev:
            out = self._render(n, p)
        else:
            # Schleifen-Noten sample-genau (auf SPLIT_GRID gerundet): Block an den Noten teilen
            q = [((off // SPLIT_GRID) * SPLIT_GRID, kind, note, vel) for off, kind, note, vel in loop_ev]
            bounds = sorted({0, n} | {a for a, *_ in q})
            parts = []
            for a, b in zip(bounds, bounds[1:]):
                for at, kind, note, vel in q:
                    if at == a:
                        self._apply(kind, note, vel, p, src=1)
                parts.append(self._render(b - a, p))
            out = np.concatenate(parts)
        if clicks or self._click_tail:
            out += self._click(n, clicks, p.get("looper.click_level", 0.5))
        out = np.tanh(out)                  # weicher Limiter statt hartem Clipping

        dur = n / self.sr
        st = self.stats
        inst = (time.perf_counter() - t0) / dur
        st["load"] = 0.8 * st["load"] + 0.2 * inst
        if inst > st["load_max"]:
            st["load_max"] = inst               # Spitze, setzt die Diagnose regelmaessig zurueck
        st["voices"] = sum(1 for v in self.voices if v.active)
        st["peak"] = float(np.max(np.abs(out))) if n else 0.0
        st["blocks"] += 1
        return out.astype(np.float32)

    def _click(self, n: int, clicks, level: float) -> np.ndarray:
        """Metronom: kurze Sinus-Pieps, betonte Eins hoeher und lauter. Laeuft ueber Blockgrenzen."""
        buf = np.zeros(n)
        tails, self._click_tail = self._click_tail, []
        for snd, k in tails:
            m = min(n, len(snd) - k)
            buf[:m] += snd[k:k + m]
            if k + m < len(snd):
                self._click_tail.append((snd, k + m))
        for off, accent in clicks:
            snd = self._click_snd[1 if accent else 0]
            m = min(n - off, len(snd))
            buf[off:off + m] += snd[:m]
            if m < len(snd):
                self._click_tail.append((snd, m))
        return buf * (CLICK_GAIN * level)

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

        # Analog-Drift: Ornstein-Uhlenbeck-Prozess pro Stimme/Oszillator (glattes,
        # langsames Zufallswandern), dazu die feste Streuung. Im C-Kern gleitet die
        # Tonhoehe ueber das Stueck vom alten zum neuen Wert.
        det0 = self.detune_prev
        analog = p.get("fx.analog", 0.0)
        if analog > 0:
            c = math.exp(-n / (DRIFT_TAU * sr))
            self.drift = self.drift * c + math.sqrt(1.0 - c * c) * self.rng.standard_normal((MAX_VOICES, 2))
            cents = analog * (SPREAD_CT * self.spread + DRIFT_CT * self.drift)
            self.detune_prev = 2.0 ** (cents / 1200.0)
        elif det0[0, 0] != 1.0:
            self.detune_prev = np.ones((MAX_VOICES, 2))

        # Stimmen. Noise wird nur einmal pro Block erzeugt und mit der Summe der
        # Huellkurven multipliziert (klingt gleich, kostet nur einen Bruchteil).
        active = [v for v in self.voices if v.active]
        amt0, amt1 = self.env_amount_now, p.get("filter.env_amount", 0.0)
        self.env_amount_now = amt1
        use_fenv = bool(amt0 or amt1) and bool(active)
        env_max = None
        if active and fast.lib is not None:
            mix, env_sum, env_max = self._render_voices_c(active, p, n, pitch_mod, use_fenv, det0)
        elif active:
            mix, env_sum, env_max = self._render_voices(active, p, n, ramp, pitch_mod)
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

        # Filter: C-Kern = Ladder mit Saettigung, Cutoff pro Sample; sonst Biquad in Teilbloecken
        cutoff = p["filter.cutoff"]
        prev = self.cutoff_now if self.cutoff_now is not None else cutoff
        self.cutoff_now = cutoff
        res, drive = p["filter.resonance"], p.get("filter.drive", 0.0)
        pre = 10.0 ** (drive * DRIVE_DB / 20.0)       # Vorverstaerkung in die Saettigung
        makeup = pre ** -DRIVE_MAKEUP                  # lauter wird es trotzdem etwas, wie analog
        lfo_f = lfo if target == "filter" else None
        if fast.lib is not None:
            out = self._filter_c(mix, n, ramp, prev, cutoff, res, pre, makeup * LADDER_GAIN, lfo_f, depth,
                                 fenv)
        else:                                          # Ersatz: Saettigung vor dem Biquad
            if drive > 0:
                mix = np.tanh(mix * pre) * makeup
            q = 0.707 * 20.0 ** res
            out = self._filter_np(mix, n, prev, cutoff, q, lfo_f, depth, fenv)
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

    def _filter_np(self, mix, n, prev, cutoff, q, lfo, depth, fenv=None):
        sr = self.sr
        target = "filter" if lfo is not None else ""
        sub = SUB_BLOCK_LFO if target == "filter" or fenv is not None else SUB_BLOCK
        nsub = max(1, -(-n // sub))
        cuts = np.exp(np.linspace(math.log(prev), math.log(cutoff), nsub + 1)[1:])
        if target == "filter":
            centers = np.minimum(np.arange(nsub) * sub + sub // 2, n - 1)
            cuts = cuts * 2.0 ** (lfo[centers] * depth * 3.0)   # +-3 Oktaven
        if fenv is not None:
            centers = np.minimum(np.arange(nsub) * sub + sub // 2, n - 1)
            cuts = cuts * 2.0 ** fenv[centers]                    # Filter-Huellkurve
        np.clip(cuts, 20.0, 0.45 * sr, out=cuts)
        out = np.empty(n)
        zi = self.filter_zi
        for i in range(nsub):
            a0, a1 = i * sub, min(n, (i + 1) * sub)
            b, a = dsp.lowpass_coeffs(float(cuts[i]), q, sr)
            out[a0:a1], zi = lfilter(b, a, mix[a0:a1], zi=zi)
        self.filter_zi = zi
        return out

    def _warmth(self, x, amt):
        """Sanfte, leicht asymmetrische Saettigung (Roehre/Band) mit Pegelausgleich:
        leise Signale bleiben gleich laut, laute werden weich gerundet und bekommen
        geradzahlige Obertoene. Danach Gleichanteil weg und sanfter Hoehenabfall."""
        g = 1.0 + WARM_DRIVE * amt
        b = WARM_BIAS * amt
        tb = math.tanh(b)
        y = (np.tanh(x * g + b) - tb) * (1.0 / (g * (1.0 - tb * tb)))
        if self._warm_coef is None or self._warm_coef[0] != amt:
            sr = self.sr
            r = math.exp(-2.0 * math.pi * DC_HZ / sr)
            fc = WARM_LP_HZ[0] + (WARM_LP_HZ[1] - WARM_LP_HZ[0]) * amt
            c = math.exp(-2.0 * math.pi * min(fc, 0.45 * sr) / sr)
            self._warm_coef = (amt, (np.array([1.0, -1.0]), np.array([1.0, -r])),
                               (np.array([1.0 - c]), np.array([1.0, -c])))
        _, dc, lp = self._warm_coef
        y, self.warm_dc = lfilter(*dc, y, zi=self.warm_dc)
        y, self.warm_lp = lfilter(*lp, y, zi=self.warm_lp)
        return y

    def _post(self, out, p, n, ramp, lfo, target, depth):
        sr = self.sr

        analog = p.get("fx.analog", 0.0)
        if analog > 0:
            out = self._warmth(out, analog)

        # Master-Lautstaerke (gerampt gegen Zipper) + Tremolo
        vol = p["master.volume"]
        prev = self.volume_now if self.volume_now is not None else vol
        self.volume_now = vol
        gain = prev + (vol - prev) * (ramp / n)
        if target == "volume":
            gain = gain * (1.0 - depth * 0.5 * (1.0 + lfo))
        out *= gain

        # Delay (Feedback-Echo): ein Regler "fx.delay" setzt Mix und Feedback gemeinsam
        d = int(p["fx.delay_time"] * sr)
        dmix, dfb = delay_mix_feedback(p["fx.delay"])
        _, echo = self.delay.process(out, d, dfb)
        if dmix > 0:
            out = out + dmix * echo
        # Hall
        if p["fx.reverb_mix"] > 0:
            out = out + p["fx.reverb_mix"] * self.reverb.process(out, p["fx.reverb_size"])

        return out
