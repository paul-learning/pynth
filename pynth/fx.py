"""Effekte nach dem Filter, je eine kleine Klasse mit eigenem Zustand:
Waerme, Master-Lautstaerke (+ Tremolo), Delay, Hall, Metronom. Laeuft im Audio-Thread.
"""
from __future__ import annotations

import math

import numpy as np

from . import dsp
from .dsp import lfilter
from .params import delay_mix_feedback

WARM_DRIVE = 1.0          # Waerme: Vorverstaerkung in die Kennlinie bei analog 1 (+6 dB)
WARM_BIAS = 0.2           # Asymmetrie -> geradzahlige Obertoene wie bei Roehre/Band
WARM_LP_HZ = (20000.0, 12000.0)   # sanfter Hoehenabfall: Einpol-Tiefpass bei analog 0..1
DC_HZ = 8.0               # Gleichanteil der asymmetrischen Kennlinie herausfiltern
CLICK_GAIN = 0.5          # Click-Lautstaerke 1 -> Spitze 0,5 (betonte Eins), andere Schlaege leiser
CLICK_S = 0.03            # Dauer eines Clicks


class Warmth:
    """Sanfte, leicht asymmetrische Saettigung (Roehre/Band) mit Pegelausgleich:
    leise Signale bleiben gleich laut, laute werden weich gerundet und bekommen
    geradzahlige Obertoene. Danach Gleichanteil weg und sanfter Hoehenabfall."""

    def __init__(self, samplerate: int):
        self.sr = samplerate
        self.dc_zi = np.zeros(1)
        self.lp_zi = np.zeros(1)
        self._coef: tuple | None = None

    def process(self, x, amt):
        g = 1.0 + WARM_DRIVE * amt
        b = WARM_BIAS * amt
        tb = math.tanh(b)
        y = (np.tanh(x * g + b) - tb) * (1.0 / (g * (1.0 - tb * tb)))
        if self._coef is None or self._coef[0] != amt:
            sr = self.sr
            r = math.exp(-2.0 * math.pi * DC_HZ / sr)
            fc = WARM_LP_HZ[0] + (WARM_LP_HZ[1] - WARM_LP_HZ[0]) * amt
            c = math.exp(-2.0 * math.pi * min(fc, 0.45 * sr) / sr)
            self._coef = (amt, (np.array([1.0, -1.0]), np.array([1.0, -r])),
                          (np.array([1.0 - c]), np.array([1.0, -c])))
        _, dc, lp = self._coef
        y, self.dc_zi = lfilter(*dc, y, zi=self.dc_zi)
        y, self.lp_zi = lfilter(*lp, y, zi=self.lp_zi)
        return y


class MasterVolume:
    """Master-Lautstaerke, ueber das Stueck gerampt (kein Zipper), optional Tremolo per LFO."""

    def __init__(self):
        self.now: float | None = None

    def process(self, x, vol, ramp, n, tremolo=None, depth=0.0):
        prev = self.now if self.now is not None else vol
        self.now = vol
        gain = prev + (vol - prev) * (ramp / n)
        if tremolo is not None:
            gain = gain * (1.0 - depth * 0.5 * (1.0 + tremolo))
        x *= gain
        return x


class Delay:
    """Feedback-Echo: ein Regler (fx.delay) setzt Mix und Feedback gemeinsam."""

    def __init__(self, samplerate: int):
        self.sr = samplerate
        self.line = dsp.FeedbackLine(int(1.6 * samplerate))

    def process(self, x, time_s: float, amount: float):
        dmix, dfb = delay_mix_feedback(amount)
        _, echo = self.line.process(x, int(time_s * self.sr), dfb)
        if dmix > 0:
            x = x + dmix * echo
        return x


class Hall:
    def __init__(self, samplerate: int):
        self.reverb = dsp.Reverb(samplerate)

    def process(self, x, mix: float, size: float):
        if mix > 0:
            x = x + mix * self.reverb.process(x, size)
        return x


def _click_sound(sr: int, freq: float, amp: float) -> np.ndarray:
    t = np.arange(int(CLICK_S * sr)) / sr
    env = np.exp(-t / (CLICK_S / 5)) * np.minimum(1.0, t * sr / 16)   # 16 Samples Anstieg: kein Knacks
    return amp * env * np.sin(2 * np.pi * freq * t)


class Metronome:
    """Looper-Click: kurze Sinus-Pieps, betonte Eins hoeher und lauter. Laeuft ueber Blockgrenzen."""

    def __init__(self, samplerate: int):
        self.snd = (_click_sound(samplerate, 1000.0, 0.6), _click_sound(samplerate, 1600.0, 1.0))
        self.tail: list = []

    def busy(self, clicks) -> bool:
        return bool(clicks or self.tail)

    def render(self, n: int, clicks, level: float) -> np.ndarray:
        buf = np.zeros(n)
        tails, self.tail = self.tail, []
        for snd, k in tails:
            m = min(n, len(snd) - k)
            buf[:m] += snd[k:k + m]
            if k + m < len(snd):
                self.tail.append((snd, k + m))
        for off, accent in clicks:
            snd = self.snd[1 if accent else 0]
            m = min(n - off, len(snd))
            buf[off:off + m] += snd[:m]
            if m < len(snd):
                self.tail.append((snd, m))
        return buf * (CLICK_GAIN * level)
