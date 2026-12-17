"""Kippschalter an GPIO-Pins: waehlen die Seite der Encoder-Einheiten (gruen/rot).

Der Schiebeschalter auf der M5Stack-Einheit ist ein winziges SMD-Teil und unter der Holzplatte kaum
zu erreichen. Darum kann je Einheit ein Kippschalter zwischen einem GPIO-Pin und GND die Seite
waehlen (Standard: Encoder 1 GPIO 4 / Pin 7, Encoder 2 GPIO 17 / Pin 11; --page-switches). Schalter
zu (Pin auf GND) = gruene Seite, offen = rote Seite. Ist fuer eine Einheit kein Pin eingestellt oder
gibt es kein GPIO (Laptop, CI, fehlendes Recht), gilt wie bisher der Schalter auf der Einheit.

Kein Zusatzpaket: pynth spricht die GPIO-Schnittstelle des Kernels direkt an (/dev/gpiochipN,
uAPI v2, ab Linux 5.10). Die Pins werden als Eingang mit internem Pull-up angefordert ("active low":
zu = 1). Gelesen wird im Encoder-Thread per ioctl; der liest nur ein Register (keine Bus-Wartezeit
wie bei I2C), haelt den GIL also nur Mikrosekunden. Entprellt wird in Software (Debounce).
"""
from __future__ import annotations

import fcntl
import glob
import logging
import os
import struct
import time

log = logging.getLogger("pynth.gpio")

DEFAULT_PINS = (4, 17)          # Encoder 1, 2 (Pin 7 und 11, GND an Pin 9 und 14)
MAX_PIN = 27                    # GPIO 0-27 liegen an der Stiftleiste
DEBOUNCE = 0.03                 # s: neue Stellung erst, wenn sie so lange gleich gelesen wurde

# linux/gpio.h (uAPI v2). _IOC: Richtung << 30 | Groesse << 16 | 0xB4 << 8 | Nummer
CHIPINFO_SIZE = 68              # struct gpiochip_info: name[32], label[32], lines (u32)
REQUEST_SIZE = 592              # struct gpio_v2_line_request
GPIO_GET_CHIPINFO_IOCTL = (2 << 30) | (CHIPINFO_SIZE << 16) | (0xB4 << 8) | 0x01
GPIO_V2_GET_LINE_IOCTL = (3 << 30) | (REQUEST_SIZE << 16) | (0xB4 << 8) | 0x07
GPIO_V2_LINE_GET_VALUES_IOCTL = (3 << 30) | (16 << 16) | (0xB4 << 8) | 0x0E
FLAG_ACTIVE_LOW = 1 << 1
FLAG_INPUT = 1 << 2
FLAG_BIAS_PULL_UP = 1 << 8
# Lage der Felder in gpio_v2_line_request
OFF_CONSUMER = 256              # nach offsets[64] (u32)
OFF_CONFIG_FLAGS = 288          # gpio_v2_line_config.flags (u64), num_attrs = 0 dahinter
OFF_NUM_LINES = 560             # nach der config (272 Byte)
OFF_FD = 588                    # nach event_buffer_size und padding[5]


def parse_pins(text: str | None) -> tuple | None:
    """--page-switches: '4,17' -> (4, 17); None = Standard (DEFAULT_PINS); 'off' -> ().
    'x' (oder '-') laesst eine Einheit beim Schalter auf der Einheit ('x,17'). Ungueltiges: ValueError."""
    if text is None:
        return None
    text = text.strip().lower()
    if text in ("", "off", "aus", "none"):
        return ()
    out = []
    for part in text.split(","):
        part = part.strip()
        if part in ("x", "-", ""):
            out.append(None)
            continue
        pin = int(part)
        if not 0 <= pin <= MAX_PIN:
            raise ValueError(f"GPIO ausserhalb 0-{MAX_PIN}: {part}")
        out.append(pin)
    return tuple(out)


def find_chip(paths=None, ioctl=fcntl.ioctl) -> str | None:
    """Der GPIO-Chip der Stiftleiste: Label 'pinctrl-...' (Pi 3: bcm2835, Pi 4: bcm2711, Pi 5: rp1)."""
    for path in sorted(paths if paths is not None else glob.glob("/dev/gpiochip*")):
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            info = bytearray(CHIPINFO_SIZE)
            ioctl(fd, GPIO_GET_CHIPINFO_IOCTL, info, True)
        except OSError:
            continue
        finally:
            os.close(fd)
        label = bytes(info[32:64]).split(b"\0", 1)[0].decode(errors="replace")
        if label.startswith("pinctrl-"):
            return path
    return None


def line_request(pins) -> bytearray:
    """gpio_v2_line_request: Pins als Eingang, Pull-up, active low (zu = 1)."""
    req = bytearray(REQUEST_SIZE)
    struct.pack_into(f"<{len(pins)}I", req, 0, *pins)
    req[OFF_CONSUMER:OFF_CONSUMER + 5] = b"pynth"
    struct.pack_into("<Q", req, OFF_CONFIG_FLAGS, FLAG_INPUT | FLAG_BIAS_PULL_UP | FLAG_ACTIVE_LOW)
    struct.pack_into("<I", req, OFF_NUM_LINES, len(pins))
    return req


class Lines:
    """Angeforderte Eingaenge; get() -> {Pin: 0/1} (1 = Schalter zu)."""

    def __init__(self, chip: str, pins, ioctl=fcntl.ioctl):
        self.pins = tuple(pins)
        self._ioctl = ioctl
        req = line_request(self.pins)
        fd = os.open(chip, os.O_RDONLY)
        try:
            ioctl(fd, GPIO_V2_GET_LINE_IOCTL, req, True)
        finally:
            os.close(fd)
        self._fd = struct.unpack_from("<i", req, OFF_FD)[0]

    def get(self) -> dict:
        buf = bytearray(struct.pack("<QQ", 0, (1 << len(self.pins)) - 1))
        self._ioctl(self._fd, GPIO_V2_LINE_GET_VALUES_IOCTL, buf, True)
        bits = struct.unpack_from("<Q", buf, 0)[0]
        return {p: (bits >> i) & 1 for i, p in enumerate(self.pins)}

    def close(self):
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1


class Debounce:
    """Neue Stellung erst, wenn sie DEBOUNCE lang (mindestens zweimal hintereinander) gelesen wurde."""

    def __init__(self, hold: float = DEBOUNCE, clock=time.monotonic):
        self.hold, self.clock = hold, clock
        self.value: int | None = None
        self._next: int | None = None
        self._since = 0.0

    def feed(self, raw: int) -> int:
        now = self.clock()
        if self.value is None or raw == self.value:
            self.value, self._next = raw, None
        elif raw != self._next:
            self._next, self._since = raw, now
        elif now - self._since >= self.hold:
            self.value, self._next = raw, None
        return self.value


class PageSwitches:
    """Kippschalter je Encoder-Einheit (Index 0 = Encoder 1). read(index) -> 1 (gruen) / 0 (rot),
    None = kein Kippschalter fuer diese Einheit (dann gilt der Schalter auf der Einheit)."""

    def __init__(self, pins, lines, clock=time.monotonic):
        self.pins = tuple(pins)
        self.lines = lines                      # get() -> {Pin: 0/1}
        self._debounce = {p: Debounce(clock=clock) for p in self.pins if p is not None}
        self._failed = False

    def read(self, index: int) -> int | None:
        pin = self.pins[index] if index < len(self.pins) else None
        if pin is None or self._failed:
            return None
        try:
            raw = self.lines.get()[pin]
        except OSError as e:                    # sollte nie passieren: dann zurueck zum Schalter der Einheit
            log.warning("Kippschalter (GPIO %s) nicht lesbar (%s), Seite kommt vom Schalter der Einheit", pin, e)
            self._failed = True
            return None
        return self._debounce[pin].feed(raw)

    def close(self):
        self.lines.close()


def page_switches(pins=None, chip=None, open_lines=Lines) -> PageSwitches | None:
    """--page-switches -> PageSwitches oder None (keine Pins, kein GPIO, kein Recht: Schalter der Einheit)."""
    pins = DEFAULT_PINS if pins is None else tuple(pins)
    used = [p for p in pins if p is not None]
    if not used:
        return None
    chip = chip or find_chip()
    if chip is None:
        log.debug("kein GPIO-Chip: Seitenwahl ueber den Schalter der Encoder-Einheit")
        return None
    try:
        lines = open_lines(chip, used)
    except OSError as e:
        hint = " (Recht: sudo usermod -aG gpio pynth)" if e.errno in (13, 1) else ""
        log.warning("Kippschalter an GPIO %s nicht nutzbar (%s)%s, Seitenwahl ueber den Schalter der "
                    "Encoder-Einheit", used, e, hint)
        return None
    log.info("Seitenwahl ueber Kippschalter: %s",
             ", ".join(f"Encoder {i + 1} GPIO {p}" for i, p in enumerate(pins) if p is not None))
    return PageSwitches(pins, lines)
