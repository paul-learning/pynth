"""Drehgeber am I2C-Bus: M5Stack 8-Encoder Unit (U153, STM32), 8 Encoder mit Taste + 1 Schalter.

Belegung (siehe README "Encoder-Einheit"):
  Drehen            Regler der Bank aendern (relativ, springt nie, fein; schnell drehen = groessere Schritte)
  Knopf 1-4 druecken Bank 1-4 waehlen (wie die Pads), sofort beim Druecken
  Knopf 6/7/8        Looper Stop / Play / Record
  Knopf 5 gedrueckt drehen  Looper-Takte -/+ (eine Raste = ein Takt), der Regler auf Knob 5 bleibt
  LEDs              leuchten in der Farbe der Bank, die die Einheit gerade steuert
  Schalter auf 1    Ebene Baenke (alles oben), Schalter-LED gruen
  Schalter auf 0    Ebene global (GLOBAL_LAYER: Lautstaerke, Stimmen, Glide, Arp, Transponieren, BPM,
                    Click), Schalter-LED rot, Knopf-LEDs weiss (hell = eingeschaltet)
  Mehrere Einheiten (Adresse per Register 0xFF umstellbar): die erste steuert die aktive Bank,
  jede weitere die jeweils naechste Bank (4 Einheiten = alle 32 Regler gleichzeitig).

Register (vom Pi aus getestet): Zaehler 0x00 + 4*i (int32, little endian, mit Vorzeichen,
2 Schritte pro Raste), Tasten 0x50 + i (1 Byte), Schalter 0x60 (1 Byte). LEDs (laut M5Stack-
Bibliothek UNIT_8ENCODER): 0x70 + 3*i je R, G, B; i = 0-7 Knoepfe, 8 = Schalter.

Die Einheit ist empfindlich: schnelle Lesezugriffe hintereinander und SMBus-Blocklesen laufen in
Timeouts, nach vielen Timeouts haengt sie bis zum Aus- und Einstecken. Darum lesen wir immer
"Register schreiben, kurz warten, lesen" als zwei getrennte Zugriffe (i2c_rdwr), mit Pausen
dazwischen, und warten nach einem Fehler immer laenger (bis BACKOFF_MAX). Auf Bus 1 (Hardware-I2C,
50 kHz per dtparam=i2c_arm_baudrate=50000) braucht es lange Pausen (SLOW). Auf dem eigenen Bus
(OWN_BUS, i2c-gpio) gehen kurze Pausen (FAST, eine Runde ~0,1 s statt ~0,4 s); gibt es dort einen
Fehler, bleibt es bis zum Neustart bei SLOW. Der DAC (0x4C) an Bus 1 wird nie angesprochen.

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
REG_RGB = 0x70
N_LEDS = 9                  # 8 Knoepfe + Schalter
LED_BRIGHTNESS = 0.2        # WS2812 voll = ~60 mA je LED am 5-V-Pin; so reicht es und blendet nicht
BANK_COLORS = ("#f0a03c", "#4cb3e6", "#8fd14f", "#e66fb3")   # wie --b0..--b3 in web/app.css (Test)
PALE = 0.5                  # Knoepfe 5-8: Bankfarbe zur Haelfte mit Weiss gemischt (--b0p..--b3p, Test)


def pale(hexcolor: str, amount: float = PALE) -> str:
    """Hellere Schattierung der Bankfarbe fuer Knopf 5-8 (LEDs und Encoder-Ansicht)."""
    h = hexcolor.lstrip("#")
    return "#" + "".join(f"{round(int(h[i:i + 2], 16) + (255 - int(h[i:i + 2], 16)) * amount):02x}" for i in (0, 2, 4))
COUNTS_PER_DETENT = 2
MAX_JUMP = 400              # groessere Spruenge zwischen zwei Abfragen: Einheit neu gestartet, ignorieren

# (Pause zwischen "Register schreiben" und "lesen", Pause nach jedem Lesen) in s
SLOW = (0.005, 0.02)        # Bus 1: so am Pi getestet, schneller laeuft in Timeouts
FAST = (0.0005, 0.002)      # eigener Bus (i2c-gpio): eine Runde ueber 17 Register ~0,1 s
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
    """Lesen nach Art der Einheit: Register schreiben, kurz warten, getrennt lesen, warten (gaps).

    Direkt ueber /dev/i2c-N mit os.write/os.read (je ein eigener Zugriff mit Stopp, wie i2c_rdwr
    mit einer Nachricht). Nicht smbus2: dessen i2c_rdwr geht durch fcntl.ioctl mit kopiertem Puffer,
    und dabei haelt CPython den GIL fuer den ganzen Bus-Zugriff, bei einem Timeout bis zu einer
    Sekunde. Dann stehen Web-UI, MIDI und Audio still. os.read/os.write und ioctl mit Zahl geben
    den GIL frei."""

    def __init__(self, bus: int = DEFAULT_BUS, sleep=time.sleep, fast: bool = False):
        self._fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
        self._addr: int | None = None
        self._sleep = sleep
        self.gaps = FAST if fast else SLOW

    def slow_down(self) -> bool:
        """Nach einem Fehler: lange Pausen. True = war schnell (fuers Log)."""
        was, self.gaps = self.gaps != SLOW, SLOW
        return was

    def _select(self, addr: int):
        if addr != self._addr:
            fcntl.ioctl(self._fd, I2C_SLAVE, addr)      # Zahl als Argument: GIL frei
            self._addr = addr

    def read(self, addr: int, reg: int, n: int) -> bytes:
        try:
            self._select(addr)
            if os.write(self._fd, bytes([reg])) != 1:
                raise OSError(errno.EIO, "Register nicht geschrieben")
            self._sleep(self.gaps[0])
            data = os.read(self._fd, n)
            if len(data) != n:
                raise OSError(errno.EIO, f"{len(data)} statt {n} Byte gelesen")
        finally:
            self._sleep(self.gaps[1])
        return data

    def write(self, addr: int, reg: int, data: bytes):
        """Register + Daten in einem Schreibzugriff, danach die Pause wie beim Lesen."""
        try:
            self._select(addr)
            if os.write(self._fd, bytes([reg, *data])) != len(data) + 1:
                raise OSError(errno.EIO, "nicht ganz geschrieben")
        finally:
            self._sleep(self.gaps[1])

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
    switch: int | None = None
    online: bool = False
    leds: list | None = None                     # zuletzt geschriebene Farben; None = alle neu schreiben
    failures: int = 0
    retry_at: float = 0.0

    def reset(self):
        self.leds = None                         # nach einem Fehler/Neustart der Einheit neu setzen
        self.counters = None
        self.switch = None
        self.buttons = [False] * N_ENC

    def update(self, counters: list[int], buttons: bytes, switch: int) -> list[tuple]:
        """Rohwerte -> Ereignisse ("turn", knob, counts, gedrueckt) / ("press", knob) / ("switch", value).
        "press" kommt sofort beim Druecken: ein kurzer Tipper geht so nicht verloren, und ein
        Wackeln am Knopf beim Druecken verhindert ihn nicht."""
        ev: list[tuple] = []
        if self.released is None:                # Ruhewert: was die meisten Tasten gerade zeigen
            self.released = max(set(buttons), key=list(buttons).count)
        pressed = [b != self.released for b in buttons]
        if self.counters is None:                # erste Runde: nur merken, Schalterstellung melden (Ebene)
            self.counters, self.buttons, self.switch = list(counters), pressed, switch
            return [("switch", switch)]
        for k in range(N_ENC):
            d = wrap32(counters[k] - self.counters[k])
            if d and abs(d) <= MAX_JUMP:
                ev.append(("turn", k, d, pressed[k]))
            if pressed[k] and not self.buttons[k]:
                ev.append(("press", k))
        if switch != self.switch:
            ev.append(("switch", switch))
        self.counters, self.buttons, self.switch = list(counters), pressed, switch
        return ev


class EncoderPoller:
    """Fragt alle Einheiten nacheinander ab (Thread "encoders") und ruft on_event(unit, event)."""

    def __init__(self, addresses, on_event, bus_factory=None, clock=time.monotonic, sleep=time.sleep,
                 on_view=None):
        self.units = [Unit(a, i) for i, a in enumerate(addresses)]
        self.on_event = on_event
        self.leds = getattr(on_event, "leds", None)    # leds(unit) -> [(r, g, b)] * N_LEDS
        self.on_view = on_view                         # on_view(view()): Web-UI (Encoder-Ansicht)
        self._view: dict | None = None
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
            self._write_leds(u)
        except OSError as e:
            slower = getattr(self._bus, "slow_down", None)
            if slower and slower():
                log.info("Encoder 0x%02x: Fehler mit kurzen Pausen (%s), lese ab jetzt langsamer", u.address, e)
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

    def _write_leds(self, u: Unit):
        """Nur geaenderte LEDs schreiben, je ein kurzer Zugriff (4 Byte)."""
        if self.leds is None:
            return
        want = list(self.leds(u))
        for i, c in enumerate(want):
            if u.leds is None or u.leds[i] != c:
                self._bus.write(u.address, REG_RGB + 3 * i, bytes(c))
                if u.leds is not None:
                    u.leds[i] = c
        u.leds = want

    def poll_once(self):
        for u in self.units:
            self.poll_unit(u)
        self._report()

    # ----------------------------- Web-UI -----------------------------
    def view(self) -> dict:
        """Was die Encoder-Ansicht zeigt: Ebene der ersten Einheit (Schalter) und die Ebene global."""
        if self._view is not None:
            return self._view
        return self._make_view()

    def _make_view(self) -> dict:
        u = self.units[0]
        layer = getattr(self.on_event, "view", None)
        v = layer(u) if layer and u.online else {"layer": "banks"}
        return {"online": u.online, **v}

    def _report(self):
        """Ebene oder Anzeige geaendert: an die Web-UI melden (nur bei Aenderung)."""
        if not self.units:
            return
        v = self._make_view()
        if v != self._view:
            self._view = v                             # ganz ersetzt: HTTP-Threads lesen ohne Lock
            if self.on_view:
                try:
                    self.on_view(v)
                except Exception:                   # noqa: BLE001 - Anzeige darf das Abfragen nicht stoppen
                    log.exception("Encoder-Anzeige")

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


ACCEL_MAX = 6               # schnell gedreht: hoechstens so viel groessere Schritte


def accel(detents: float) -> float:
    """Beschleunigung aus der Drehgeschwindigkeit (Rasten seit der letzten Abfrage, ~0,1 s):
    langsam (1-2 Rasten) = fein, jede weitere Raste pro Abfrage macht die Schritte groesser."""
    return max(1.0, min(ACCEL_MAX, abs(detents) - 1))


BARS_KNOB = 4                                     # Knopf 5 gedrueckt drehen: Looper-Takte
PRESS_TRANSPORT = {5: "stop", 6: "play", 7: "record"}   # Knopf 6/7/8 (ctrlconfig.TRANSPORT)

# Ebene "global" (Schalter auf 0): feste Spielhilfen statt der Baenke. Je Knopf (Drehen, Druecken).
GLOBAL_LAYER = (
    ("master.volume", "panic"),              # 1 Lautstaerke / alle Noten aus
    ("voice.count", "voice_mode"),           # 2 Stimmen / Poly -> Mono -> Mono+Legato
    ("glide.time", "glide"),                 # 3 Glide-Zeit / Glide an-aus
    ("arp.mode", "arp"),                     # 4 Arp-Muster / Arp aus -> an -> Hold
    ("voice.transpose", "transpose_reset"),  # 5 Transponieren / zurueck auf 0
    ("arp.rate", None),                      # 6 Arp-Teilung
    ("looper.bpm", None),                    # 7 BPM
    ("looper.click_level", "click"),         # 8 Click-Lautstaerke / Click an-aus
)
VOICE_MODES = (("poly", "off"), ("mono", "off"), ("mono", "on"))     # (voice.mode, voice.legato)
ARP_STATES = ("off", "on", "hold")
GLIDE_DEFAULT = 0.1         # Glide wieder an ohne vorherige Zeit
GLOBAL_DIM, GLOBAL_ON = 0.06, 0.35      # Ebene global: Knopf-LED weiss, heller wenn etwas an ist
GLOBAL_LABELS = {          # Drucken auf der Ebene global, fuer die Web-UI (deutsch, Browser uebersetzt)
    "panic": "Panic", "transpose_reset": "auf 0",
}
SWITCH_GLOBAL, SWITCH_BANKS = "#ff0000", "#00ff00"   # Schalter-LED: rot = global (0), gruen = Baenke (1)


def rgb(hexcolor: str, brightness: float = LED_BRIGHTNESS) -> tuple[int, int, int]:
    """'#f0a03c' -> (r, g, b) gedimmt."""
    h = hexcolor.lstrip("#")
    return tuple(round(int(h[i:i + 2], 16) * brightness) for i in (0, 2, 4))


class EncoderBinding:
    """Ereignisse der Einheiten -> Controller (Baenke, Looper) oder Ebene "global".
    Schalter 1 = Baenke (Einheit u steuert Bank aktiv + u), Schalter 0 = GLOBAL_LAYER."""

    def __init__(self, controller, n_banks: int, panic=None):
        self.c = controller
        self.n_banks = n_banks
        self.panic = panic or (lambda: None)          # alle Noten aus (engine.panic)
        self._bars_rest: dict = {}                    # Einheit -> angefangene Raste (Takte)
        self._global: dict = {}                       # Einheit -> Schalter auf 0
        self._glide = GLIDE_DEFAULT                   # letzte Glide-Zeit fuer "an"

    def is_global(self, unit: Unit) -> bool:
        return self._global.get(unit.index, False)

    def __call__(self, unit: Unit, ev: tuple):
        kind = ev[0]
        if kind == "switch":
            self._global[unit.index] = ev[1] == 0
            return
        if self.is_global(unit):
            return self._global_event(ev)
        if kind == "turn":
            _, k, counts, held = ev
            if k == BARS_KNOB and held:               # Takte statt Regler
                rest = self._bars_rest.get(unit.index, 0.0) + counts / COUNTS_PER_DETENT
                n = int(rest)
                self._bars_rest[unit.index] = rest - n
                for _ in range(abs(n)):
                    self.c.transport("bar_add" if n > 0 else "bar_remove")
                return
            bank = (self.c.bank + unit.index) % self.n_banks
            detents = counts / COUNTS_PER_DETENT
            self.c.nudge(bank, k, detents, accel=accel(detents))
        elif kind == "press":
            if ev[1] < self.n_banks:
                self.c.set_bank(ev[1])
            elif ev[1] in PRESS_TRANSPORT:
                self.c.transport(PRESS_TRANSPORT[ev[1]])
            elif ev[1] == BARS_KNOB:
                self._bars_rest[unit.index] = 0.0

    # ----------------------------- Ebene global -----------------------------
    def _global_event(self, ev: tuple):
        if ev[0] == "turn":
            _, k, counts, _ = ev
            detents = counts / COUNTS_PER_DETENT
            self.c.nudge_param(GLOBAL_LAYER[k][0], detents, accel=accel(detents))
        elif ev[0] == "press":
            action = GLOBAL_LAYER[ev[1]][1]
            if action:
                getattr(self, "_press_" + action)()

    def _set(self, pid: str, value):
        self.c.params.set(pid, value, source="midi")

    def _press_panic(self):
        self.panic()

    def _press_voice_mode(self):
        v = self.c.params.values
        cur = (v["voice.mode"], v["voice.legato"] if v["voice.mode"] == "mono" else "off")
        i = VOICE_MODES.index(cur) if cur in VOICE_MODES else -1
        mode, legato = VOICE_MODES[(i + 1) % len(VOICE_MODES)]
        self._set("voice.mode", mode)
        if mode == "mono":
            self._set("voice.legato", legato)

    def _press_glide(self):
        cur = self.c.params.values["glide.time"]
        if cur > 0:
            self._glide = cur
            self._set("glide.time", 0.0)
        else:
            self._set("glide.time", self._glide)

    def _press_arp(self):
        cur = self.c.params.values["arp.on"]
        i = ARP_STATES.index(cur) if cur in ARP_STATES else -1
        self._set("arp.on", ARP_STATES[(i + 1) % len(ARP_STATES)])

    def _press_transpose_reset(self):
        self._set("voice.transpose", 0)

    def _press_click(self):
        self._set("looper.click", "off" if self.c.params.values["looper.click"] == "on" else "on")

    def _global_on(self) -> list[bool]:
        """Je Knopf: ist etwas eingeschaltet? (hellere LED)"""
        v = self.c.params.values
        return [False, v["voice.mode"] == "mono", v["glide.time"] > 0, v["arp.on"] != "off",
                v["voice.transpose"] != 0, False, False, v["looper.click"] == "on"]

    def _global_press(self) -> list:
        """Je Knopf: was Druecken tut bzw. gerade eingestellt ist (Text fuer die Web-UI) oder None."""
        v = self.c.params.values
        mode = "Poly" if v["voice.mode"] != "mono" else "Mono + Legato" if v["voice.legato"] == "on" else "Mono"
        arp = {"on": "Arp an", "hold": "Arp Hold"}.get(v["arp.on"], "Arp aus")
        out = []
        for pid, action in GLOBAL_LAYER:
            out.append({"voice_mode": mode, "arp": arp, "glide": "Glide an" if v["glide.time"] > 0 else "Glide aus",
                        "click": "Click an" if v["looper.click"] == "on" else "Click aus"}.get(
                            action, GLOBAL_LABELS.get(action)))
        return out

    def view(self, unit: Unit) -> dict:
        """Fuer die Encoder-Ansicht der Web-UI: Ebene, und auf der Ebene global die 8 Knoepfe."""
        if not self.is_global(unit):
            return {"layer": "banks"}
        return {"layer": "global",
                "knobs": [{"id": pid, "press": press, "on": on} for (pid, _), press, on
                          in zip(GLOBAL_LAYER, self._global_press(), self._global_on())]}

    def leds(self, unit: Unit) -> list:
        """Baenke: LEDs in der Farbe der Bank (5-8 heller), Schalter gruen. Global: weiss (hell = an), Schalter rot."""
        if self.is_global(unit):
            knobs = [rgb("#ffffff", GLOBAL_ON if on else GLOBAL_DIM) for on in self._global_on()]
            return knobs + [rgb(SWITCH_GLOBAL)]
        bank = (self.c.bank + unit.index) % self.n_banks
        color = BANK_COLORS[bank % len(BANK_COLORS)]          # Knopf 1-4 Bankfarbe, 5-8 heller
        return [rgb(color)] * 4 + [rgb(pale(color))] * (N_LEDS - 5) + [rgb(SWITCH_BANKS)]
