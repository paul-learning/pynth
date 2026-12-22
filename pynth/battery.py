"""Akku (PiSugar 3 / 3 Plus): Ladestand lesen, vor leerem Akku warnen, rechtzeitig herunterfahren.

Der PiSugar haengt ueber Federkontakte an I2C-Bus 1 (Adresse 0x57, neben dem DAC-HAT). pynth liest
seine Register direkt, die PiSugar-Software ist dafuer nicht noetig (stoert aber auch nicht).
Register laut Datenblatt (docs.pisugar.com, "PiSugar3 I2C Datasheet"): 0x02 Schalter (Bit 7 Netzteil
da, Bit 6 Laden erlaubt), 0x22/0x23 Spannung in mV, 0x2A Ladestand in Prozent.

Alles im eigenen Thread "battery" (alle INTERVAL s). Er legt info() als Ganzes ab: Web-UI und
Displays lesen ohne Lock. Ohne PiSugar bleibt info() None und nichts wird angezeigt.
Den Strom trennt nach dem Herunterfahren deploy/pynth-poweroff.sh, nicht pynth.
"""
from __future__ import annotations

import ctypes
import logging
import os
import statistics
import threading
import time
from collections import deque
from pathlib import Path

from .i18n import Msg

log = logging.getLogger("pynth.battery")

BUS, ADDRESS = 1, 0x57
REG_CTRL, REG_VOLT_HIGH, REG_VOLT_LOW, REG_PERCENT = 0x02, 0x22, 0x23, 0x2A
INTERVAL = 5.0                   # s zwischen zwei Messungen
SMOOTH = 5                       # Median ueber so viele Messungen (Ladestand schwankt mit der Last)
LOW = 15                         # %: Warnung
EMPTY = 5                        # %: herunterfahren, wenn kein Netzteil da ist ...
EMPTY_VOLT = 3.6                 # ... und die Spannung dazu passt (ein Lesefehler schaltet nie aus)
EMPTY_COUNT = 6                  # so viele Messungen nacheinander (30 s, Zeit zum Einstecken)
RETRY_OFF = 60.0                 # s bis zum naechsten Versuch, wenn das Herunterfahren nicht ging
BACKOFF_MAX = 60.0               # s: laengste Pause ohne Antwort
WARN_SHOW = 5.0                  # s: Warnung gross auf dem Display
CUTOFF = Path("/usr/lib/systemd/system-shutdown/pynth-poweroff")   # von deploy/install-system.sh

EMPTY_MSG = Msg("Der Akku ist fast leer.")


class _SmbusData(ctypes.Union):
    _fields_ = [("byte", ctypes.c_uint8), ("block", ctypes.c_uint8 * 34)]


class _SmbusArgs(ctypes.Structure):
    _fields_ = [("read_write", ctypes.c_uint8), ("command", ctypes.c_uint8),
                ("size", ctypes.c_uint32), ("data", ctypes.POINTER(_SmbusData))]


class PiSugar3:
    """Register lesen wie i2cget (SMBus "read byte data"), aber per ctypes statt fcntl.ioctl:
    ctypes gibt den GIL waehrend des Bus-Zugriffs frei, fcntl.ioctl mit Puffer nicht (Review-Lehre)."""

    I2C_SLAVE, I2C_SMBUS = 0x0703, 0x0720
    READ, BYTE_DATA = 1, 2

    def __init__(self, bus: int = BUS, address: int = ADDRESS):
        libc = ctypes.CDLL(None, use_errno=True)
        self._ioctl = libc.ioctl
        self._ioctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p]
        self._fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
        try:
            self._call(self.I2C_SLAVE, address)
        except OSError:
            self.close()
            raise

    def _call(self, request: int, arg):
        if self._ioctl(self._fd, request, arg) < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))

    def register(self, reg: int) -> int:
        data = _SmbusData()
        args = _SmbusArgs(self.READ, reg, self.BYTE_DATA, ctypes.pointer(data))
        self._call(self.I2C_SMBUS, ctypes.addressof(args))
        return data.byte

    def close(self):
        try:
            os.close(self._fd)
        except OSError:
            pass


def read(dev) -> tuple[int, float, bool, bool]:
    """-> (Prozent, Volt, Netzteil da, Laden erlaubt). OSError, wenn dort kein PiSugar 3 antwortet."""
    percent = dev.register(REG_PERCENT)
    volts = (dev.register(REG_VOLT_HIGH) << 8 | dev.register(REG_VOLT_LOW)) / 1000
    ctrl = dev.register(REG_CTRL)
    if percent > 100 or not 2.3 <= volts <= 4.6:
        raise OSError(f"unplausible Werte ({percent} %, {volts} V), kein PiSugar 3?")
    return percent, volts, bool(ctrl & 0x80), bool(ctrl & 0x40)


class BatteryMonitor:
    """Thread "battery". publish(info) bei jeder Aenderung, on_empty() -> {"ok": bool} faehrt herunter."""

    def __init__(self, publish=None, on_empty=None, factory=PiSugar3, clock=time.monotonic):
        self.publish = publish or (lambda info: None)
        self.on_empty = on_empty
        self._factory, self._clock = factory, clock
        self._dev = None
        self._info: dict | None = None
        self._percents: deque = deque(maxlen=SMOOTH)
        self._empty_reads = 0
        self._off_at = float("-inf")             # letzter Versuch, herunterzufahren
        self._failures = 0
        self._warned_at = float("-inf")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def info(self) -> dict | None:
        """{"percent", "volts", "plugged", "charging", "low", "empty"} oder None (kein PiSugar)."""
        return self._info

    def warning(self) -> bool:
        """Gerade unter LOW gefallen? (Displays zeigen die Warnung dann WARN_SHOW s lang gross.)"""
        return self._clock() - self._warned_at < WARN_SHOW

    def cuts_power(self) -> bool:
        """Schaltet sich der PiSugar nach dem Herunterfahren selbst ab?"""
        return self._info is not None and CUTOFF.exists()

    def tick(self) -> float:
        """Einmal messen. Gibt die Pause bis zur naechsten Messung zurueck."""
        try:
            if self._dev is None:
                self._dev = self._factory()
            percent, volts, plugged, allowed = read(self._dev)
        except OSError as e:
            return self._failed(e)
        if self._failures or self._info is None:
            log.info("Akku: PiSugar 3 gefunden, %d %%, %.2f V", percent, volts)
        self._failures = 0
        self._percents.append(percent)
        percent = round(statistics.median(self._percents))
        empty = not plugged and percent <= EMPTY and volts < EMPTY_VOLT
        self._empty_reads = self._empty_reads + 1 if empty else 0
        low = not plugged and percent <= LOW
        old = self._info
        if low and not (old and old["low"]):
            self._warned_at = self._clock()
            log.warning("Akku schwach: %d %%", percent)
        info = {"percent": percent, "volts": round(volts, 2), "plugged": plugged,
                "charging": plugged and allowed and percent < 100, "low": low, "empty": empty}
        self._set(info)
        if self._empty_reads >= EMPTY_COUNT and self.on_empty and self._clock() - self._off_at >= RETRY_OFF:
            self._off_at = self._clock()
            log.warning("Akku leer (%d %%, %.2f V): fahre herunter", percent, volts)
            r = self.on_empty()
            if not r.get("ok"):
                log.error("Herunterfahren bei leerem Akku ging nicht: %s", r.get("error"))
        return INTERVAL

    def _set(self, info: dict | None):
        if info != self._info:
            self._info = info
            self.publish(info)

    def _failed(self, e: OSError) -> float:
        self._failures += 1
        self._empty_reads = 0
        if self._failures == 1 and self._info is None:
            log.info("Kein PiSugar an Bus %d (%s), versuche es weiter", BUS, e)
        if self._dev is not None:
            self._dev.close()
            self._dev = None
        if self._failures == 3:                  # einzelne Aussetzer nicht anzeigen
            if self._info is not None:
                log.warning("PiSugar antwortet nicht mehr (%s)", e)
            self._percents.clear()
            self._set(None)
        return min(BACKOFF_MAX, INTERVAL * 2 ** min(self._failures - 1, 10))

    def _run(self):
        wait = 0.0
        while not self._stop.wait(wait):
            try:
                wait = self.tick()
            except Exception:                    # noqa: BLE001 - der Akku-Schutz darf nicht still sterben
                log.exception("Akku")
                wait = BACKOFF_MAX

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="battery", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)


def available(exists=os.path.exists) -> bool:
    """Gibt es Bus 1? (Am Laptop / in CI nicht: dann gar keinen Thread starten.)"""
    return exists(f"/dev/i2c-{BUS}")
