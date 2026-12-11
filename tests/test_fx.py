"""Hall und Bandecho (dsp.Reverb, dsp.TapeDelay im C-Kern)."""
import numpy as np
import pytest

from pynth import dsp, fx

SR, BLOCK = 44100, 512


def blocks(proc, x):
    return np.concatenate([proc(x[i:i + BLOCK].copy()) for i in range(0, len(x), BLOCK)])


def band_ratio(seg):
    """Energie ueber 3 kHz / unter 1 kHz."""
    s = np.abs(np.fft.rfft(seg)) ** 2
    f = np.fft.rfftfreq(len(seg), 1 / SR)
    return s[f > 3000].sum() / s[f < 1000].sum()


def test_hall_klingt_aus_und_wird_dunkler():
    x = np.zeros(3 * SR)
    x[0] = 1.0
    r = dsp.Reverb(SR)
    y = blocks(lambda b: r.process(b, 0.6), x)
    assert np.isfinite(y).all()
    early, late = y[int(0.05 * SR):int(0.35 * SR)], y[int(0.6 * SR):int(0.9 * SR)]
    assert np.sqrt((late ** 2).mean()) < 0.3 * np.sqrt((early ** 2).mean())   # klingt aus
    assert band_ratio(late) < 0.3 * band_ratio(early)       # Daempfung in der Rueckkopplung
    assert np.abs(y[-SR // 2:]).max() < 1e-3                  # nach 3 s praktisch still


def test_hall_groesse_verlaengert_den_nachhall():
    x = np.zeros(2 * SR)
    x[0] = 1.0
    tails = []
    for size in (0.0, 1.0):
        r = dsp.Reverb(SR)
        y = blocks(lambda b, s=size: r.process(b, s), x)
        tails.append(np.sqrt((y[SR:] ** 2).mean()))
    assert tails[1] > 10 * tails[0]


def test_echo_kommt_zur_eingestellten_zeit_und_wird_dunkler():
    d = dsp.TapeDelay(SR, 1.6)
    x = np.zeros(SR)
    x[0] = 1.0
    y = blocks(lambda b: d.process(b, 0.1, 0.5), x)
    lag = int(0.1 * SR)
    assert np.abs(y[:lag - 5]).max() == 0.0                   # vorher kein Echo
    first, second = y[lag - 5:lag + 400], y[2 * lag - 5:2 * lag + 400]
    assert np.abs(first).max() > 0.1
    assert 0 < np.abs(second).max() < np.abs(first).max()     # Wiederholung leiser
    # zweite Wiederholung ist zweimal gefiltert: breiter (dunkler) als die erste
    width = [np.count_nonzero(np.abs(s) > 0.1 * np.abs(s).max()) for s in (first, second)]
    assert width[1] > width[0]


def test_echo_zeit_gleitet_ohne_sprung():
    """Zeit am Regler aendern: das Echo zieht in der Tonhoehe, es springt nicht (kein Knacks)."""
    d = dsp.TapeDelay(SR, 1.6)
    t = np.arange(2 * SR) / SR
    x = 0.5 * np.sin(2 * np.pi * 220 * t)
    out = []
    for i in range(0, len(x), BLOCK):
        out.append(d.process(x[i:i + BLOCK].copy(), 0.3 if i < SR else 0.15, 0.0))
    y = np.concatenate(out)[int(0.5 * SR):]
    step = 2 * np.pi * 220 / SR * 0.5          # Sinus-Steigung bei Amplitude 0,5
    assert np.abs(np.diff(y)).max() < 3 * step  # auch waehrend des Gleitens (Tonhoehe max. x2)


def test_echo_mit_viel_rueckkopplung_bleibt_begrenzt():
    d = dsp.TapeDelay(SR, 1.6)
    rng = np.random.default_rng(0)
    x = np.zeros(10 * SR)
    x[:SR] = rng.standard_normal(SR)
    y = blocks(lambda b: d.process(b, 0.05, 0.99), x)
    assert np.isfinite(y).all()
    assert np.abs(y).max() < 3.0
    assert np.sqrt((y[-SR:] ** 2).mean()) < np.sqrt((y[:SR] ** 2).mean())   # klingt aus


@pytest.mark.parametrize("amount", [0.0, 0.5, 1.0])
def test_delay_regler_null_ist_trocken(amount):
    dl = fx.Delay(SR)
    x = np.zeros(SR // 2)
    x[0] = 1.0
    y = blocks(lambda b: dl.process(b, 0.05, amount), x)
    assert y[0] == 1.0
    tail = np.abs(y[1:]).max()
    assert (tail == 0.0) if amount == 0.0 else (tail > 0.01)
