"""Drehgeber am I2C-Bus: M5Stack 8-Encoder Unit (U153, STM32), 8 Encoder mit Taste + 1 Schalter.

Belegung (siehe README "Encoder-Einheit"):
  Drehen            Regler der Bank aendern (relativ, springt nie), gedrueckt drehen = fein
  Knopf 1-4 tippen  Bank 1-4 waehlen (wie die Pads)
  Schalter umlegen  naechste Bank (jede Richtung zaehlt)
  Mehrere Einheiten (Adresse per Register 0xFF umstellbar): die erste steuert die aktive Bank,
  jede weitere die jeweils naechste Bank (4 Einheiten = alle 32 Regler gleichzeitig).

Register (vom Pi aus getestet): Zaehler 0x00 + 4*i (int32, little endian, mit Vorzeichen,
2 Schritte pro Raste), Tasten 0x50 + i (1 Byte), Schalter 0x60 (1 Byte).

Die Einheit ist empfindlich: schnelle Lesezugriffe hintereinander und SMBus-Blocklesen laufen in
Timeouts, nach vielen Timeouts haengt sie bis zum Aus- und Einstecken. Darum lesen wir immer
"Register schreiben, kurz warten, lesen" als zwei getrennte Zugriffe (i2c_rdwr), mit Pausen
dazwischen, und warten nach einem Fehler immer laenger (bis BACKOFF_MAX). Der Bus laeuft auf
dem Pi mit 50 kHz (dtparam=i2c_arm_baudrate=50000). Der DAC (0x4C) haengt am selben Bus, wird
hier aber nie angesprochen.

Alles laeuft im eigenen Thread "encoders", nie im Audio-Thread. Fehlt /dev/i2c-1 (oder das
Recht darauf) oder die Einheit, laeuft pynth normal weiter (nur ein Log-Hinweis).
"""
from __future__ import annotations

import errno
import fcntl
import logging
import os
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger("pynth.encoders")

N_ENC = 8
REG_COUNTER = 0x00
REG_BUTTON = 0x50
REG_SWITCH = 0x60
COUNTS_PER_DETENT = 2
MAX_JUMP = 400              # groessere Spruenge zwischen zwei Abfragen: Einheit neu gestartet, ignorieren

WRITE_GAP = 0.005           # zwischen "Register schreiben" und "lesen"
READ_GAP = 0.02             # nach jedem Lesen (sonst Timeouts)
POLL_GAP = 0.01             # nach jeder Runde ueber alle Einheiten
BACKOFF_START = 2.0           # nach einem Timeout der Einheit Zeit lassen
BACKOFF_MAX = 30.0

DEFAULT_BUS = 1
OWN_BUS = 3                 # eigener Bus nur fuer die Encoder (i2c-gpio, README): geht vor, wenn es ihn gibt
I2C_SLAVE = 0x0703          # linux/i2c-dev.h: Adresse fuer read/write waehlen
DEFAULT_ADDRESSES = (0x41,)


def parse_addresses(text: str | None) -> tuple[int, ...]:
    """'0x41' oder '0x41,0x42' -> (0x41, 0x42); 'off'/'' -> (). Ungueltiges: ValueError."""
    if text is None:
        return DEFAULT_ADDRESSES
    text = text.strip().lower()
    if text in ("", "off", "aus", "none", "0"):
        return ()
    out = []
    for part in text.split(","):
        a = int(part.strip(), 0)
        if not 0x08 <= a <= 0x77:
            raise ValueError(f"I2C-Adresse ausserhalb 0x08-0x77: {part}")
        out.append(a)
    return tuple(out)


def wrap32(d: int) -> int:
    """Differenz zweier int32-Zaehler, auch ueber den Ueberlauf hinweg."""
    return ((d + 2 ** 31) % 2 ** 32) - 2 ** 31


class I2C:
    """Lesen nach Art der Einheit: Register schreiben, WRITE_GAP warten, getrennt lesen, READ_GAP warten.

    Direkt ueber /dev/i2c-N mit os.write/os.read (je ein eigener Zugriff mit Stopp, wie i2c_rdwr
    mit einer Nachricht). Nicht smbus2: dessen i2c_rdwr geht durch fcntl.ioctl mit kopiertem Puffer,
    und dabei haelt CPython den GIL fuer den ganzen Bus-Zugriff, bei einem Timeout bis zu einer
    Sekunde. Dann stehen Web-UI, MIDI und Audio still. os.read/os.write und ioctl mit Zahl geben
    den GIL frei."""

    def __init__(self, bus: int = DEFAULT_BUS, sleep=time.sleep):
        self._fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
        self._addr: int | None = None
        self._sleep = sleep

    def _select(self, addr: int):
        if addr != self._addr:
            fcntl.ioctl(self._fd, I2C_SLAVE, addr)      # Zahl als Argument: GIL frei
            self._addr = addr

    def read(self, addr: int, reg: int, n: int) -> bytes:
        try:
            self._select(addr)
            if os.write(self._fd, bytes([reg])) != 1:
                raise OSError(errno.EIO, "Register nicht geschrieben")
            self._sleep(WRITE_GAP)
            data = os.read(self._fd, n)
            if len(data) != n:
                raise OSError(errno.EIO, f"{len(data)} statt {n} Byte gelesen")
        finally:
            self._sleep(READ_GAP)
        return data

    def close(self):
        try:
            os.close(self._fd)
        except OSError:
            pass


@dataclass
class Unit:
    """Eine Einheit: letzter Zustand, um aus Rohwerten Ereignisse zu machen (ohne I/O, testbar)."""
    address: int
    index: int = 0                               # 0 = erste Einheit (aktive Bank), 1 = naechste, ...
    counters: list | None = None                 # None = nach Start/Fehler neu einlesen, nichts melden
    released: int | None = None                  # Tasten-Ruhewert (beim ersten Lesen bestimmt)
    buttons: list = field(default_factory=lambda: [False] * N_ENC)
    turned: list = field(default_factory=lambda: [False] * N_ENC)   # waehrend des Drueckens gedreht
    switch: int | None = None
    online: bool = False
    failures: int = 0
    retry_at: float = 0.0

    def reset(self):
        self.counters = None
        self.switch = None
        self.buttons = [False] * N_ENC
        self.turned = [False] * N_ENC

    def update(self, counters: list[int], buttons: bytes, switch: int) -> list[tuple]:
        """Rohwerte -> Ereignisse ("turn", knob, counts, held) / ("press", knob) / ("switch", value)."""
        ev: list[tuple] = []
        if self.released is None:                # Ruhewert: was die meisten Tasten gerade zeigen
            self.released = max(set(buttons), key=list(buttons).count)
        pressed = [b != self.released for b in buttons]
        if self.counters is None:                # erste Runde: nur merken
            self.counters, self.buttons, self.switch = list(counters), pressed, switch
            self.turned = [False] * N_ENC
            return ev
        for k in range(N_ENC):
            if pressed[k] and not self.buttons[k]:
                self.turned[k] = False           # neuer Druck
            d = wrap32(counters[k] - self.counters[k])
            if d and abs(d) <= MAX_JUMP:
                ev.append(("turn", k, d, pressed[k]))
                if pressed[k]:
                    self.turned[k] = True
            if not pressed[k] and self.buttons[k]:
                if not self.turned[k]:           # getippt (nicht gedrueckt gedreht)
                    ev.append(("press", k))
                self.turned[k] = False
        if switch != self.switch:
            ev.append(("switch", switch))
        self.counters, self.buttons, self.switch = list(counters), pressed, switch
        return ev


class EncoderPoller:
    """Fragt alle Einheiten nacheinander ab (Thread "encoders") und ruft on_event(unit, event)."""

    def __init__(self, addresses, on_event, bus_factory=None, clock=time.monotonic, sleep=time.sleep):
        self.units = [Unit(a, i) for i, a in enumerate(addresses)]
        self.on_event = on_event
        self._bus_factory = bus_factory or I2C
        self._bus = None
        self.clock, self.sleep = clock, sleep
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def info(self) -> list[dict]:
        return [{"address": f"0x{u.address:02x}", "online": u.online} for u in self.units]

    # ----------------------------- Lesen -----------------------------
    def _read(self, u: Unit) -> tuple[list[int], bytes, int]:
        """Einzeln, wie am Pi getestet (je Zaehler 4 Byte, je Taste 1 Byte). Lesen am Stueck
        (32 Byte) laeuft in einen Timeout und kann die Einheit bis zum Aus-/Einstecken aufhaengen."""
        b = self._bus
        counters = [int.from_bytes(b.read(u.address, REG_COUNTER + 4 * k, 4), "little", signed=True)
                    for k in range(N_ENC)]
        buttons = bytes(b.read(u.address, REG_BUTTON + k, 1)[0] for k in range(N_ENC))
        switch = b.read(u.address, REG_SWITCH, 1)[0]
        return counters, buttons, switch

    def poll_unit(self, u: Unit):
        """Eine Einheit einmal abfragen. Fehler: zurueckhalten, laenger warten, nie abbrechen."""
        now = self.clock()
        if now < u.retry_at:
            return
        try:
            raw = self._read(u)
        except OSError as e:
            u.failures += 1
            u.reset()
            wait = min(BACKOFF_MAX, BACKOFF_START * 2 ** min(u.failures - 1, 10))
            u.retry_at = now + wait
            if u.online:
                log.warning("Encoder 0x%02x antwortet nicht mehr (%s), neuer Versuch in %.1f s",
                            u.address, e, wait)
            elif u.failures == 1:
                log.info("Encoder 0x%02x nicht gefunden (%s), versuche es weiter. Haengt die Einheit "
                         "(Timeouts), hilft Aus- und Einstecken", u.address, e)
            u.online = False
            return
        if not u.online:
            log.info("Encoder 0x%02x verbunden (Bank %s)", u.address,
                     "aktiv" if u.index == 0 else f"aktiv + {u.index}")
        u.online, u.failures = True, 0
        for ev in u.update(*raw):
            try:
                self.on_event(u, ev)
            except Exception:                       # noqa: BLE001 - ein Fehler darf das Abfragen nicht stoppen
                log.exception("Encoder-Ereignis %s", ev)

    def poll_once(self):
        for u in self.units:
            self.poll_unit(u)

    # ----------------------------- Thread -----------------------------
    def _run(self):
        try:
            self._bus = self._bus_factory()
        except OSError as e:
            log.info("Encoder aus: I2C nicht verfuegbar (%s)", e)
            return
        try:
            while not self._stop.is_set():
                self.poll_once()
                if not any(u.online for u in self.units):   # nichts da: nicht im Kreis drehen
                    wait = min(u.retry_at for u in self.units) - self.clock()
                    self._stop.wait(max(POLL_GAP, wait))
                else:
                    self._stop.wait(POLL_GAP)
        finally:
            self._bus.close()

    def start(self):
        if self.units and self._thread is None:
            self._thread = threading.Thread(target=self._run, name="encoders", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)


def auto_bus(exists=os.path.exists) -> int:
    """Bus fuer die Encoder ohne --i2c-bus: der eigene Bus (OWN_BUS), wenn eingerichtet, sonst Bus 1.
    Auf dem eigenen Bus kann eine haengende Einheit den DAC (0x4C an Bus 1) nicht blockieren."""
    return OWN_BUS if exists(f"/dev/i2c-{OWN_BUS}") else DEFAULT_BUS


def available(bus: int = DEFAULT_BUS) -> bool:
    """Gibt es den I2C-Bus? (Am Laptop / in CI nicht: dann gar keinen Thread starten.)"""
    return os.path.exists(f"/dev/i2c-{bus}")


class EncoderBinding:
    """Ereignisse der Einheiten -> Controller (Baenke). Einheit u steuert Bank (aktiv + u)."""

    def __init__(self, controller, n_banks: int):
        self.c = controller
        self.n_banks = n_banks

    def __call__(self, unit: Unit, ev: tuple):
        kind = ev[0]
        if kind == "turn":
            _, k, counts, held = ev
            bank = (self.c.bank + unit.index) % self.n_banks
            self.c.nudge(bank, k, counts / COUNTS_PER_DETENT, fine=held)
        elif kind == "press":
            if ev[1] < self.n_banks:
                self.c.set_bank(ev[1])
        elif kind == "switch":
            self.c.next_bank()
