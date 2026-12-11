"""DSP-Bausteine: numpy fuer ganze Bloecke, Schleifen pro Sample im C-Kern (fast.py)."""
from __future__ import annotations

import math
import ctypes
import numpy as np

from . import fast

TWO_PI = 2.0 * math.pi


def lfilter(b, a, x, zi):
    """Wie scipy.signal.lfilter(b, a, x, zi=zi) -> (y, zf), a[0] = 1, im C-Kern."""
    m = max(len(a), len(b)) - 1
    bb, aa = np.zeros(m + 1), np.zeros(m + 1)
    bb[:len(b)], aa[:len(a)] = b, a
    x = np.ascontiguousarray(x, dtype=np.float64)
    z = np.array(zi, dtype=np.float64)
    y = np.empty_like(x)
    fast.lib.iir_filter(len(x), fast.ptr(x), fast.ptr(y), fast.ptr(bb), fast.ptr(aa), m, fast.ptr(z))
    return y, z


def lfo_wave(wave: str, t: np.ndarray) -> np.ndarray:
    """Bipolar -1..1, ohne Band-Limitierung (LFO ist langsam)."""
    if wave == "sine":
        return np.sin(TWO_PI * t)
    if wave == "triangle":
        return 1.0 - 4.0 * np.abs(t - 0.5)
    if wave == "square":
        return np.where(t < 0.5, 1.0, -1.0)
    if wave == "saw":
        return 2.0 * t - 1.0
    return np.zeros_like(t)


HALL_DAMP = 0.3          # Hoehendaempfung im Nachhall pro Runde (0 hell .. 1 dunkel)
HALL_AP = 0.5            # Rueckkopplung der Allpaesse (Dichte)
HALL_GAIN = 0.074        # Eingangspegel: Hall etwa so laut wie der alte Schroeder-Hall
TAPE_GLIDE_S = 0.15      # Delay-Zeit gleitet mit dieser Zeitkonstante zum Ziel
TAPE_MAX_STEP = 0.5      # hoechstens 0,5 Samples pro Sample: Tonhoehe zieht um max. eine Oktave
TAPE_LP_HZ = 4500.0      # jede Wiederholung dunkler ...
TAPE_HP_HZ = 90.0        # ... und unten schlanker (Bass schaukelt sich nicht auf)


def _one_pole(hz: float, sr: int) -> float:
    return 1.0 - math.exp(-2.0 * math.pi * hz / sr)


class Reverb:
    """Hall nach Freeverb-Art, Mono: 8 Kammfilter mit Hoehendaempfung in der Rueckkopplung
    (der Nachhall wird mit jeder Runde dunkler, wie in einem echten Raum) und 4 Allpaesse
    fuer Dichte. Die Schleife pro Sample laeuft ganz im C-Kern (reverb)."""

    COMBS = (1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617)
    ALLPASSES = (556, 441, 341, 225)

    def __init__(self, sr: int):
        k = sr / 44100.0
        self.lens = np.array([max(2, int(d * k)) for d in self.COMBS + self.ALLPASSES], dtype=np.intc)
        self.buf = np.zeros(int(self.lens.sum()))
        self.pos = np.zeros(len(self.lens), dtype=np.intc)
        self.lp = np.zeros(len(self.COMBS))
        self.damp_state = 0.0

    def process(self, x: np.ndarray, size: float) -> np.ndarray:
        g = 0.70 + 0.27 * size
        # sanfte Hoehendaempfung am Eingang (One-Pole), haelt den Hall weich
        y, zf = lfilter([0.4], [1.0, -0.6], x, zi=[self.damp_state])
        self.damp_state = zf[0]
        out = np.empty(len(x))
        fast.lib.reverb(len(x), fast.ptr(y), fast.ptr(out), fast.ptr(self.buf), fast.ptr(self.lens),
                        fast.ptr(self.pos), fast.ptr(self.lp), len(self.COMBS), len(self.ALLPASSES),
                        g, HALL_DAMP, HALL_AP, HALL_GAIN)
        return out


class TapeDelay:
    """Echo wie ein Bandecho (C-Kern tape_delay): Wiederholungen werden dunkler und leicht
    gesaettigt, die Zeit gleitet beim Drehen (Tonhoehe zieht) statt zu springen."""

    def __init__(self, sr: int, max_s: float):
        self.sr = sr
        self.buf = np.zeros(int(max_s * sr) + 2)
        self._w = ctypes.c_int(0)
        self._w_addr = ctypes.addressof(self._w)
        self.st = np.zeros(3)
        self.glide = 1.0 - math.exp(-1.0 / (TAPE_GLIDE_S * sr))
        self.lpc, self.hpc = _one_pole(TAPE_LP_HZ, sr), _one_pole(TAPE_HP_HZ, sr)

    def process(self, x: np.ndarray, time_s: float, fb: float) -> np.ndarray:
        """Liefert nur das Echo (ohne trockenes Signal)."""
        x = np.ascontiguousarray(x, dtype=np.float64)
        y = np.empty(len(x))
        fast.lib.tape_delay(len(x), fast.ptr(x), fast.ptr(y), fast.ptr(self.buf), len(self.buf),
                            self._w_addr, fast.ptr(self.st), float(time_s * self.sr), self.glide,
                            TAPE_MAX_STEP, float(fb), self.lpc, self.hpc)
        return y
