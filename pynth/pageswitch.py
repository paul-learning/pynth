"""Grosse Kippschalter fuer die Seite der Encoder (gruen/rot), statt der kleinen Schalter am Encoder.

Je Encoder ein Schalter zwischen einem freien GPIO und GND (Standard: Encoder 1 GPIO 22 = Pin 15,
Encoder 2 GPIO 23 = Pin 16), interner Pull-up, kein Loeten. Geschlossen (GPIO auf GND) = gruene
Seite, offen = rote Seite.

Ein offener Schalter und ein gar nicht angeschlossener Pin sehen gleich aus (Pull-up = 1). Darum
uebernimmt ein Schalter erst, wenn er einmal geschlossen war; bis dahin gilt der kleine Schalter am
Encoder. Ist der grosse Schalter beim Start offen, also einmal kurz auf gruen und zurueck.

Gelesen wird ueber /dev/gpiochipN (GPIO-Zeichengeraet, uAPI v2) ohne Zusatzpaket, im Thread der
Encoder (encoders.EncoderPoller), nie im Audio-Thread. Ein ioctl dauert Mikrosekunden (kein Bus,
kein Timeout wie bei I2C). Der Dienst-Benutzer braucht die Gruppe gpio.
"""
from __future__ import annotations

import fcntl
import glob
import logging
import os
import struct

log = logging.getLogger("pynth.pageswitch")

DEFAULT_PINS = (22, 23)     # Encoder 1, Encoder 2 (BCM-Nummern, frei laut Pin-Plan #141)
STABLE_READS = 2            # so oft hintereinander gleich, bevor ein Wechsel gilt (Prellen)

# linux/gpio.h (uAPI v2)
_CHIPINFO = struct.Struct("32s32sI")                           # gpiochip_info
_REQUEST_SIZE = 592                                            # gpio_v2_line_request
_VALUES = struct.Struct("QQ")                                  # gpio_v2_line_values
FLAG_INPUT = 1 << 2
FLAG_BIAS_PULL_UP = 1 << 8
HEADER_CHIPS = ("pinctrl-bcm2711", "pinctrl-bcm2835", "pinctrl-rp1")   # Pi 4 / Pi 3 / Pi 5


def _ioc(direction: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (0xB4 << 8) | nr


GET_CHIPINFO = _ioc(2, 0x01, _CHIPINFO.size)
GET_LINE = _ioc(3, 0x07, _REQUEST_SIZE)
GET_VALUES = _ioc(3, 0x0E, _VALUES.size)


def parse_pins(text: str | None) -> tuple:
    """'22,23' -> (22, 23); 'off'/'' -> (). Ungueltiges: ValueError."""
    if text is None:
        return DEFAULT_PINS
    text = text.strip().lower()
    if text in ("", "off", "aus", "none"):
        return ()
    pins = tuple(int(p) for p in text.split(","))
    if any(not 0 <= p <= 27 for p in pins):
        raise ValueError(f"GPIO ausserhalb 0-27: {text}")
    return pins


def line_request(pins, consumer: str = "pynth") -> bytearray:
    """gpio_v2_line_request: die Pins als Eingang mit Pull-up."""
    buf = bytearray(_REQUEST_SIZE)
    struct.pack_into(f"{len(pins)}I", buf, 0, *pins)
    struct.pack_into("32s", buf, 256, consumer.encode())
    struct.pack_into("Q", buf, 288, FLAG_INPUT | FLAG_BIAS_PULL_UP)      # config.flags
    struct.pack_into("I", buf, 560, len(pins))                         # num_lines
    return buf


class GpioLines:
    """Pins am GPIO-Chip der Stiftleiste lesen. OSError, wenn es den Chip oder das Recht nicht gibt."""

    def __init__(self, pins, chips=None):
        self.pins = tuple(pins)
        self._fd = None
        for path in chips if chips is not None else sorted(glob.glob("/dev/gpiochip*")):
            fd = os.open(path, os.O_RDONLY)
            try:
                info = bytearray(_CHIPINFO.size)
                fcntl.ioctl(fd, GET_CHIPINFO, info)
                label = _CHIPINFO.unpack(info)[1].split(b"\0")[0].decode()
                if label not in HEADER_CHIPS:
                    continue
                req = line_request(self.pins)
                fcntl.ioctl(fd, GET_LINE, req)
                self._fd = struct.unpack_from("i", req, 588)[0]
                return
            finally:
                os.close(fd)
        raise OSError(f"kein GPIO-Chip der Stiftleiste ({', '.join(HEADER_CHIPS)})")

    def read(self) -> list[int]:
        """0/1 je Pin (0 = auf GND)."""
        buf = bytearray(_VALUES.pack(0, (1 << len(self.pins)) - 1))
        fcntl.ioctl(self._fd, GET_VALUES, buf)
        bits = _VALUES.unpack(buf)[0]
        return [(bits >> i) & 1 for i in range(len(self.pins))]

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


class PageSwitches:
    """Je Encoder ein Kippschalter -> gewuenschte Schalterstellung (1 = gruen, 0 = rot) oder None
    (Schalter nie geschlossen: der kleine Schalter am Encoder gilt)."""

    def __init__(self, pins, lines_factory=None):
        self.pins = tuple(pins)
        self._factory = lines_factory or GpioLines
        self._lines = None
        self._failed = False
        self.active = [False] * len(self.pins)
        self._stable = [None] * len(self.pins)        # gueltiger Pegel
        self._seen = [None] * len(self.pins)          # (Pegel, wie oft hintereinander)

    def _open(self) -> bool:
        if self._lines is None and not self._failed and self.pins:
            try:
                self._lines = self._factory(self.pins)
                log.info("Grosse Schalter fuer die Encoder-Seite an GPIO %s", ", ".join(map(str, self.pins)))
            except OSError as e:
                self._failed = True
                log.info("Grosse Schalter aus: GPIO nicht verfuegbar (%s). Braucht die Gruppe gpio", e)
        return self._lines is not None

    def poll(self) -> list:
        """Stellung je Encoder (1 gruen / 0 rot) oder None."""
        if not self._open():
            return [None] * len(self.pins)
        try:
            levels = self._lines.read()
        except OSError as e:
            log.warning("Grosse Schalter: Lesen geht nicht (%s), aus", e)
            self.close()
            self._failed = True
            return [None] * len(self.pins)
        out = []
        for i, lv in enumerate(levels):
            last = self._seen[i]
            n = last[1] + 1 if last and last[0] == lv else 1
            self._seen[i] = (lv, n)
            if n >= STABLE_READS:
                self._stable[i] = lv
                if lv == 0:
                    self.active[i] = True                 # einmal geschlossen: ab jetzt gilt er
            out.append((1 if self._stable[i] == 0 else 0) if self.active[i] else None)
        return out

    def close(self):
        if self._lines is not None:
            self._lines.close()
            self._lines = None
