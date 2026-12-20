"""Stimmen: Zuteilung (inkl. Voice Stealing), Huellkurve, Analog-Drift und der Aufruf
von render_voices im C-Kern. Laeuft im Audio-Thread (aufgerufen von engine.py).
"""
from __future__ import annotations

import math

import numpy as np

from . import fast

MAX_VOICES = 8            # feste Polyphonie
VELOCITY_SENS = 0.6       # 0 = Anschlag egal, 1 = voll anschlagdynamisch
EXP_K = 6.9   # exp(-6.9) ~ -60 dB: Decay/Release sind "fertig" nach der eingestellten Zeit
REL_FLOOR = math.exp(-EXP_K)   # Release wird um diesen Rest abgesenkt: endet genau bei 0, kein Klick
ATK_RC = math.log(1.3 / 0.3)   # Attack laedt gegen 1,3 und erreicht 1 bei t = a (wie _kernel.c)
# Analog-Paket (alles skaliert mit fx.analog 0..1)
SPREAD_CT = 4.0           # feste Streuung pro Stimme/Oszillator (Std.-Abw. in Cent bei analog 1)
DRIFT_CT = 3.0            # langsames Wandern der Tonhoehe (Std.-Abw. in Cent bei analog 1)
DRIFT_TAU = 1.5           # Zeitkonstante der Drift in s (deutlich unter 1 Hz)
GLIDE_K = 4.0             # glide.time = Zeit, bis die Tonhoehe ~98 % (exp(-4)) des Wegs geglitten ist
GLIDE_SNAP = 1e-3         # so nah (Halbtoene) am Ziel = angekommen


class Voice:
    __slots__ = ("active", "note", "vel", "phase1", "phase2", "t", "start_level",
                 "released", "t_rel", "rel_level", "age", "held_by_pedal", "src", "idx", "pitch")

    def __init__(self, idx: int = 0):
        self.idx = idx          # fester Platz: eigene Streuung/Drift wie ein Bauteil
        self.active = False
        self.note = -1
        self.pitch = -1.0       # klingende Tonhoehe in Halbtoenen (MIDI-Note); gleitet mit Glide zu note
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


def _env_at(t: float, start: float, a: float, d: float, s: float, curve: float = 0.0) -> float:
    """Huellkurve bei Sample t: Attack (ab start, linear oder RC-Kurve) -> Decay (exponentiell
    auf Sustain). Skalar gerechnet, ohne numpy-Array pro Aufruf (Audio-Thread, #65)."""
    if t < a:
        x = t / a
        if curve > 0:
            x = x + curve * ((1.0 - math.exp(-ATK_RC * x)) / (1.0 - math.exp(-ATK_RC)) - x)
        return start + (1.0 - start) * x
    return s + (1.0 - s) * math.exp(-EXP_K * (t - a) / d)


def _rel_at(t: float, rel: float, r: float) -> float:
    """Release bei Sample t: exponentiell von rel, aber um REL_FLOOR abgesenkt, damit die Kurve
    bei t = r genau 0 erreicht. Vorher brach sie bei -60 dB ab, das Abschalten der Stimme
    knackte leise (wie _kernel.c)."""
    return max(0.0, rel * (math.exp(-EXP_K * t / r) - REL_FLOOR) / (1.0 - REL_FLOOR))


class Voices:
    """Die festen MAX_VOICES Stimmen. rng teilt sich die Engine (fester Seed in Tests)."""

    def __init__(self, samplerate: int, rng: np.random.Generator):
        self.sr = samplerate
        self.rng = rng
        self.list = [Voice(i) for i in range(MAX_VOICES)]
        self.pedal = False
        self._age = 0
        # Gehaltene Tasten je Quelle (0 live, 1 Looper), zuletzt gedrueckte oben: Mono springt
        # beim Loslassen zur noch gehaltenen Taste zurueck. last = zuletzt angeschlagene Note (Glide-Start).
        self.stack: tuple[list, list] = ([], [])
        self.last: list = [None, None]
        # Analog: Streuung (fest) und Drift (wandert) pro Stimme und Oszillator, in Einheiten
        self.spread = rng.standard_normal((MAX_VOICES, 2))
        self.drift = rng.standard_normal((MAX_VOICES, 2))
        self.detune_prev = np.ones((MAX_VOICES, 2))   # Faktor am Ende des letzten Stuecks

    def __iter__(self):
        return iter(self.list)

    def active(self) -> list[Voice]:
        return [v for v in self.list if v.active]

    # ------------------------------ Huellkurve ------------------------------
    def level(self, v: Voice, p) -> float:
        if not v.active:
            return 0.0
        sr = self.sr
        if v.released:
            return _rel_at(v.t_rel, v.rel_level, p["env.release"] * sr)
        return _env_at(float(v.t), v.start_level, p["env.attack"] * sr, p["env.decay"] * sr,
                       p["env.sustain"], _attack_curve(p.get("fx.analog", 0.0)))

    def release(self, v: Voice, p):
        v.rel_level = self.level(v, p)
        v.released = True
        v.t_rel = 0
        v.held_by_pedal = False

    # ------------------------------ Zuteilung -------------------------------
    def _alloc(self, note: int, p, src: int = 0) -> Voice:
        for v in self.list:                             # gleiche Note -> neu anschlagen
            if v.active and v.note == note and v.src == src:
                return v
        pool = self.list[:max(1, min(MAX_VOICES, int(p.get("voice.count", MAX_VOICES))))]
        for v in pool:                                  # freie Stimme
            if not v.active:
                return v
        released = [v for v in pool if v.released]     # leiseste ausklingende Stimme
        if released:
            return min(released, key=lambda v: self.level(v, p))
        return min(pool, key=lambda v: v.age)           # sonst die aelteste (Voice Stealing)

    def note_on(self, note: int, velocity: int, p, src: int = 0):
        stack = self.stack[src]
        if note in stack:
            stack.remove(note)
        stack.append(note)
        last, self.last[src] = self.last[src], note
        if p.get("voice.mode") == "mono":
            v = self._mono_voice(src)
            if v is not None:                       # Mono: dieselbe Stimme spielt die neue Note
                self._mono_to(v, note, p, velocity)
                return
        v = self._alloc(note, p, src)
        v.start_level = self.level(v, p)           # Start ab aktuellem Pegel: kein Klick
        if not v.active:
            if p.get("fx.analog", 0.0) > 0:         # frei laufend: jeder Anschlag trifft eine andere Phase
                v.phase1, v.phase2 = (float(x) for x in self.rng.random(2))
            else:
                v.phase1 = v.phase2 = 0.0
        if p.get("glide.time", 0.0) <= 0:
            v.pitch = float(note)
        elif not v.active:                          # Glide startet bei der zuletzt gespielten Note
            v.pitch = float(note if last is None else last)
        v.vel = (1.0 - VELOCITY_SENS) + VELOCITY_SENS * (velocity / 127.0)
        v.note, v.t, v.released, v.held_by_pedal, v.src = note, 0, False, False, src
        v.active = True
        self._age += 1
        v.age = self._age

    def note_off(self, note: int, p, src: int = 0):
        stack = self.stack[src]
        if note in stack:
            stack.remove(note)
        if p.get("voice.mode") == "mono" and stack:
            v = self._mono_voice(src)
            if v is not None and v.note == note:    # zur zuletzt gedrueckten, noch gehaltenen Taste zurueck
                self._mono_to(v, stack[-1], p)      # (weiter unten: andere Stimmen mit der Note, z.B. noch
                                                    # aus poly vor dem Umschalten, klingen aus)
        for v in self.list:
            if v.active and v.note == note and v.src == src and not v.released:
                if self.pedal and src == 0:         # Pedal gilt nur live (der Looper nimmt es mit auf)
                    v.held_by_pedal = True
                else:
                    self.release(v, p)

    # ------------------------------ Mono ------------------------------------
    def _mono_voice(self, src: int) -> Voice | None:
        """Die klingende (nicht ausklingende) Stimme dieser Quelle, die neueste."""
        held = [v for v in self.list if v.active and v.src == src and not v.released]
        return max(held, key=lambda v: v.age) if held else None

    def _mono_to(self, v: Voice, note: int, p, velocity: int | None = None):
        """Mono: Stimme v spielt jetzt note. Legato an = Huellkurve laeuft weiter (nur die
        Tonhoehe wechselt, mit Glide gleitend), sonst neu anschlagen ab dem aktuellen Pegel."""
        if p.get("glide.time", 0.0) <= 0:
            v.pitch = float(note)
        v.note, v.held_by_pedal = note, False
        if p.get("voice.legato", "on") != "on":
            v.start_level = self.level(v, p)
            v.t = 0
            if velocity is not None:
                v.vel = (1.0 - VELOCITY_SENS) + VELOCITY_SENS * (velocity / 127.0)
        self._age += 1
        v.age = self._age

    def set_pedal(self, down: bool, p):
        self.pedal = down
        if not down:
            for v in self.list:
                if v.active and v.held_by_pedal and not v.released:
                    self.release(v, p)

    def release_looper(self, p):
        """Alle Looper-Stimmen ausklingen lassen (Looper gestoppt/geloescht)."""
        self.stack[1].clear()
        for v in self.list:
            if v.active and v.src == 1 and not v.released:
                self.release(v, p)

    def panic(self):
        for v in self.list:
            v.active = False
        self.pedal = False
        for st in self.stack:
            st.clear()
        self.last = [None, None]

    # ------------------------------ Analog-Drift ----------------------------
    def update_drift(self, analog: float, n: int) -> np.ndarray:
        """Ornstein-Uhlenbeck-Prozess pro Stimme/Oszillator (glattes, langsames Zufallswandern),
        dazu die feste Streuung. Liefert die Faktoren am Anfang des Stuecks; im C-Kern gleitet
        die Tonhoehe ueber das Stueck vom alten zum neuen Wert (self.detune_prev)."""
        det0 = self.detune_prev
        if analog > 0:
            c = math.exp(-n / (DRIFT_TAU * self.sr))
            self.drift = self.drift * c + math.sqrt(1.0 - c * c) * self.rng.standard_normal((MAX_VOICES, 2))
            cents = analog * (SPREAD_CT * self.spread + DRIFT_CT * self.drift)
            self.detune_prev = 2.0 ** (cents / 1200.0)
        elif det0[0, 0] != 1.0:
            self.detune_prev = np.ones((MAX_VOICES, 2))
        return det0

    # ------------------------------ Rendern ---------------------------------
    def render(self, voices, p, n, pitch_mod, want_envmax=False, det0=None):
        """Alle aktiven Stimmen im C-Kern. Liefert (Summe Oszillatoren * Huellkurve,
        Summe der Huellkurven, groesste Huellkurve ohne Velocity oder None).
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
        tr = p.get("voice.transpose", 0)            # global, auch fuer schon klingende Noten
        o1 = 12 * p["osc1.octave"] + tr
        o2 = 12 * p["osc2.octave"] + p["osc2.detune"] / 100.0 + tr
        k = 440.0 / sr
        glide = p.get("glide.time", 0.0)
        gc = math.exp(-GLIDE_K * n / (glide * sr)) if glide > 0 else 0.0
        vp, ph = [], []
        for v in voices:
            semi = v.pitch - 69
            f1, f2 = k * 2.0 ** ((semi + o1) / 12.0), k * 2.0 ** ((semi + o2) / 12.0)
            e1, e2 = f1, f2
            if v.pitch != v.note:                   # Glide: Tonhoehe exponentiell (in Halbtoenen) zum Ziel
                pitch = v.note + (v.pitch - v.note) * gc
                v.pitch = float(v.note) if abs(pitch - v.note) < GLIDE_SNAP else pitch
                semi = v.pitch - 69                 # Ende des Stuecks, der C-Kern gleitet dazwischen
                e1, e2 = k * 2.0 ** ((semi + o1) / 12.0), k * 2.0 ** ((semi + o2) / 12.0)
            i = v.idx
            vp += (w1, min(f1 * det0[i, 0], 0.45), l1,
                   w2, min(f2 * det0[i, 1], 0.45), l2,
                   1.0 if v.released else 0.0, v.t_rel if v.released else v.t,
                   v.start_level, a, d, s, v.rel_level, r, v.vel, curve,
                   min(e1 * det1[i, 0], 0.45), min(e2 * det1[i, 1], 0.45))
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
