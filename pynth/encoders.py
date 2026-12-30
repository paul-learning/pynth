"""Drehgeber am I2C-Bus: M5Stack 8-Encoder Unit (U153, STM32), 8 Encoder mit Taste + 1 Schalter.

Belegung: LAYOUT unten (Issue #139, README "Encoder-Einheit"). Schalter auf 1 = gruene Seite (zum
Spielen), auf 0 = rote Seite (Global, Arp, Presets). Statt des Schalters auf der Einheit kann je
Einheit ein Kippschalter am GPIO die Seite waehlen (gpio.py, --page-switches). Jeder Knopf: drehen, druecken, gedrueckt drehen.
Jeder Regler liegt an genau einer Stelle. Encoder 1 und 2 haben verschiedene Belegungen; ist nur einer
da, hat er die von Encoder 1. Jede Einheit haengt an ihrem eigenen Bus (Standard: Encoder 1 Bus 3,
Encoder 2 Bus 4, je Adresse 0x41), so bleibt Bus 1 allein fuer den DAC.

Register (vom Pi aus getestet): Zaehler 0x00 + 4*i (int32, little endian, mit Vorzeichen,
2 Schritte pro Raste), Tasten 0x50 + i (1 Byte), Schalter 0x60 (1 Byte). LEDs (laut M5Stack-
Bibliothek UNIT_8ENCODER): 0x70 + 3*i je R, G, B; i = 0-7 Knoepfe, 8 = Schalter.

Die Einheit ist empfindlich: schnelle Lesezugriffe hintereinander und SMBus-Blocklesen laufen in
Timeouts, nach vielen Timeouts haengt sie bis zum Aus- und Einstecken. Darum lesen wir immer
"Register schreiben, kurz warten, lesen" als zwei getrennte Zugriffe (os.write/os.read), mit Pausen
dazwischen, und warten nach einem Fehler immer laenger (bis BACKOFF_MAX). Auf Bus 1 (Hardware-I2C,
50 kHz per dtparam=i2c_arm_baudrate=50000) braucht es lange Pausen (SLOW). Auf eigenen Bussen
(OWN_BUS, SECOND_BUS, i2c-gpio) gehen kurze Pausen (FAST, eine Runde ~0,1 s statt ~0,4 s); gibt es dort einen
Fehler, bleibt es bis zum Neustart bei SLOW. Der DAC (0x4C) an Bus 1 wird nie angesprochen.

Alles laeuft im eigenen Thread "encoders", nie im Audio-Thread. Fehlt der Bus (oder das Recht
darauf) oder die Einheit, laeuft pynth normal weiter (nur ein Log-Hinweis).
"""
from __future__ import annotations

import errno
import fcntl
import logging
import os
import threading
import time
from dataclasses import dataclass, field

from . import nameentry

log = logging.getLogger("pynth.encoders")

N_ENC = 8
REG_COUNTER = 0x00
REG_BUTTON = 0x50
REG_SWITCH = 0x60
REG_RGB = 0x70
N_LEDS = 9                  # 8 Knoepfe + Schalter
LED_BRIGHTNESS = 0.2        # WS2812 voll = ~60 mA je LED am 5-V-Pin; so reicht es und blendet nicht
BANK_COLORS = ("#f0a03c", "#4cb3e6", "#8fd14f", "#e66fb3")   # wie --b0..--b3 in web/app.css (Test)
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
DEFAULT_ADDRESS = 0x41
SECOND_BUS = 4              # eigener Bus fuer Encoder 2 (i2c-gpio auf GPIO12/13, README)


def parse_units(text: str | None) -> tuple | None:
    """Encoder-Einheiten als (Bus, Adresse). '3:0x41,4:0x41' -> ((3, 0x41), (4, 0x41));
    ohne Bus ('0x41,0x42') -> (None, Adresse): Bus aus --i2c-bus bzw. automatisch.
    None (nichts angegeben) = automatisch (auto_units); 'off'/'' -> (). Ungueltiges: ValueError."""
    if text is None:
        return None
    text = text.strip().lower()
    if text in ("", "off", "aus", "none", "0"):
        return ()
    out = []
    for part in text.split(","):
        bus, _, adr = part.strip().rpartition(":")
        a = int(adr.strip(), 0)
        if not 0x08 <= a <= 0x77:
            raise ValueError(f"I2C-Adresse ausserhalb 0x08-0x77: {part}")
        b = int(bus) if bus.strip() else None
        if b is not None and b < 0:
            raise ValueError(f"I2C-Bus ungueltig: {part}")
        out.append((b, a))
    return tuple(out)


def auto_units(exists=os.path.exists) -> tuple:
    """Ohne --encoders: Encoder 1 an Bus 3 (sonst Bus 1), Encoder 2 an Bus 4, wenn eingerichtet.
    Je Bus eine Einheit mit 0x41: die Adresse muss nicht umgestellt werden."""
    units = [(auto_bus(exists), DEFAULT_ADDRESS)]
    if exists(f"/dev/i2c-{SECOND_BUS}"):
        units.append((SECOND_BUS, DEFAULT_ADDRESS))
    return tuple(units)


def resolve_units(units, bus: int | None = None, exists=os.path.exists) -> tuple:
    """--encoders/--i2c-bus -> ((Bus, Adresse), ...): fehlender Bus = --i2c-bus bzw. auto_bus()."""
    if units is None:
        units = auto_units(exists) if bus is None else ((bus, DEFAULT_ADDRESS),)
    default = bus if bus is not None else auto_bus(exists)
    return tuple((b if b is not None else default, a) for b, a in units)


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
    index: int = 0                               # 0 = Encoder 1, 1 = Encoder 2 (Belegung LAYOUT)
    bus: int = DEFAULT_BUS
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
        """Rohwerte -> Ereignisse ("turn", knob, counts, gedrueckt) / ("press", knob) / ("release", knob)
        / ("switch", value). "press" kommt sofort beim Druecken: ein kurzer Tipper geht so nicht
        verloren, und ein Wackeln am Knopf beim Druecken verhindert ihn nicht."""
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
            elif self.buttons[k] and not pressed[k]:
                ev.append(("release", k))
        if switch != self.switch:
            ev.append(("switch", switch))
        self.counters, self.buttons, self.switch = list(counters), pressed, switch
        return ev


class EncoderPoller:
    """Fragt alle Einheiten nacheinander ab (Thread "encoders") und ruft on_event(unit, event)."""

    def __init__(self, units, on_event, bus_factory=None, clock=time.monotonic, sleep=time.sleep,
                 on_view=None, page_switch=None):
        """units: ((Bus, Adresse), ...) in Reihenfolge Encoder 1, 2, ...; bus_factory(bus) -> I2C.
        page_switch(index) -> 1/0/None: Kippschalter statt Schalter der Einheit (gpio.PageSwitches)."""
        self.units = [Unit(a, i, b) for i, (b, a) in enumerate(units)]
        self.on_event = on_event
        self.leds = getattr(on_event, "leds", None)    # leds(unit) -> [(r, g, b)] * N_LEDS
        self.on_tick = getattr(on_event, "tick", None)  # tick(unit) nach jeder Abfrage: langes Druecken
        self.on_view = on_view                         # on_view(view()): Web-UI (Encoder-Ansicht)
        self.page_switch = page_switch
        self._view: dict | None = None
        self._bus_factory = bus_factory or (lambda bus: I2C(bus, fast=bus != DEFAULT_BUS))
        self._buses: dict = {}                         # Bus -> I2C (beim ersten Zugriff geoeffnet)
        self.clock, self.sleep = clock, sleep
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def info(self) -> list[dict]:
        return [{"bus": u.bus, "address": f"0x{u.address:02x}", "online": u.online} for u in self.units]

    def _bus(self, u: Unit):
        b = self._buses.get(u.bus)
        if b is None:
            b = self._buses[u.bus] = self._bus_factory(u.bus)     # OSError: wie ein Lesefehler
        return b

    def _name(self, u: Unit) -> str:
        return f"Encoder {u.index + 1} (Bus {u.bus}, 0x{u.address:02x})"

    # ----------------------------- Lesen -----------------------------
    def _read(self, u: Unit) -> tuple[list[int], bytes, int]:
        """Einzeln, wie am Pi getestet (je Zaehler 4 Byte, je Taste 1 Byte). Lesen am Stueck
        (32 Byte) laeuft in einen Timeout und kann die Einheit bis zum Aus-/Einstecken aufhaengen."""
        b = self._bus(u)
        counters = [int.from_bytes(b.read(u.address, REG_COUNTER + 4 * k, 4), "little", signed=True)
                    for k in range(N_ENC)]
        buttons = bytes(b.read(u.address, REG_BUTTON + k, 1)[0] for k in range(N_ENC))
        own = self.page_switch(u.index) if self.page_switch else None
        switch = own if own is not None else b.read(u.address, REG_SWITCH, 1)[0]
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
            slower = getattr(self._buses.get(u.bus), "slow_down", None)
            if slower and slower():
                log.info("%s: Fehler mit kurzen Pausen (%s), lese ab jetzt langsamer", self._name(u), e)
            u.failures += 1
            u.reset()
            wait = min(BACKOFF_MAX, BACKOFF_START * 2 ** min(u.failures - 1, 10))
            u.retry_at = now + wait
            if u.online:
                log.warning("%s antwortet nicht mehr (%s), neuer Versuch in %.1f s", self._name(u), e, wait)
            elif u.failures == 1:
                log.info("%s nicht gefunden (%s), versuche es weiter. Haengt die Einheit "
                         "(Timeouts), hilft Aus- und Einstecken", self._name(u), e)
            u.online = False
            return
        if not u.online:
            log.info("%s verbunden", self._name(u))
        u.online, u.failures = True, 0
        for ev in u.update(*raw):
            try:
                self.on_event(u, ev)
            except Exception:                       # noqa: BLE001 - ein Fehler darf das Abfragen nicht stoppen
                log.exception("Encoder-Ereignis %s", ev)
        if self.on_tick:
            try:
                self.on_tick(u)
            except Exception:                       # noqa: BLE001 - wie oben
                log.exception("Encoder: langes Druecken")

    def _write_leds(self, u: Unit):
        """Nur geaenderte LEDs schreiben, je ein kurzer Zugriff (4 Byte)."""
        if self.leds is None:
            return
        want = list(self.leds(u))
        for i, c in enumerate(want):
            if u.leds is None or u.leds[i] != c:
                self._bus(u).write(u.address, REG_RGB + 3 * i, bytes(c))
                if u.leds is not None:
                    u.leds[i] = c
        u.leds = want

    def poll_once(self):
        for u in self.units:
            self.poll_unit(u)
        self._report()

    # ----------------------------- Web-UI -----------------------------
    def view(self) -> dict:
        """Was die Encoder-Ansicht zeigt: je Einheit Seite (Schalter), Belegung, gehaltener Knopf."""
        if self._view is not None:
            return self._view
        return self._make_view()

    def _make_view(self) -> dict:
        page = getattr(self.on_event, "view", None)
        units = []
        for u in self.units:
            v = page(u) if page and u.online else {}
            units.append({"online": u.online, **v})
        return {"units": units}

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
            while not self._stop.is_set():
                self.poll_once()
                if not any(u.online for u in self.units):   # nichts da: nicht im Kreis drehen
                    wait = min(u.retry_at for u in self.units) - self.clock()
                    self._stop.wait(max(POLL_GAP, wait))
                else:
                    self._stop.wait(POLL_GAP)
        finally:
            for b in self._buses.values():
                b.close()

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


def available(bus: int = DEFAULT_BUS, exists=os.path.exists) -> bool:
    """Gibt es den I2C-Bus? (Am Laptop / in CI nicht: dann gar keinen Thread starten.)"""
    return exists(f"/dev/i2c-{bus}")


ACCEL_MAX = 6               # schnell gedreht: hoechstens so viel groessere Schritte


def accel(detents: float) -> float:
    """Beschleunigung aus der Drehgeschwindigkeit (Rasten seit der letzten Abfrage, ~0,1 s):
    langsam (1-2 Rasten) = fein, jede weitere Raste pro Abfrage macht die Schritte groesser."""
    return max(1.0, min(ACCEL_MAX, abs(detents) - 1))


# ----------------------------- Belegung (#139) -----------------------------
# Je Seite (Schalter 1 = gruen, 0 = rot) und Einheit 8 Knoepfe: (drehen, druecken, gedrueckt drehen).
# drehen/gedrueckt drehen: Regler-ID, BARS (Looper-Takte +/-) oder PRESET (Presets blaettern) oder None.
# druecken: DEFAULT (zurueck auf den Standardwert), TOGGLE (Regler aus/an, merkt sich den Wert),
# Looper "stop"/"play"/"record", "panic", "voice_mode", "arp", "click", "preset_load" oder None.
# Knoepfe mit "gedrueckt drehen" loesen druecken erst beim Loslassen aus (ohne Drehen dazwischen),
# alle anderen sofort beim Druecken.
# Hinter dem letzten Preset kommt "+ Speichern": druecken oeffnet die Namenseingabe (nameentry.py).
BARS, PRESET = "@bars", "@preset"
SAVED = "@saved"                                  # nur in touched: Preset gerade gespeichert (Displays)
NEW = object()                                    # beim Blaettern gewaehlt: "+ Speichern" statt eines Namens
NEW_TEXT = "+ Speichern"
LONG_PRESS = 0.7                                  # s: so lange gedrueckt = lang (Namenseingabe: speichern)
DEFAULT, TOGGLE = "default", "toggle"
PAGES = ("red", "green")                          # Schalter 0 / 1
LAYOUT = {
    "green": (
        (   # Encoder 1: Oszillatoren + Huellkurve + Looper
            ("mix.osc1", DEFAULT, "osc1.wave"),
            ("mix.osc2", DEFAULT, "osc2.wave"),
            ("osc2.detune", DEFAULT, "osc1.octave"),
            ("mix.noise", DEFAULT, "osc2.octave"),
            ("env.attack", None, BARS),
            ("env.decay", "stop", None),
            ("env.sustain", "play", None),
            ("env.release", "record", None),
        ),
        (   # Encoder 2: Filter + LFO + Effekte
            ("filter.cutoff", DEFAULT, None),
            ("filter.resonance", DEFAULT, None),
            ("filter.env_amount", DEFAULT, None),
            ("filter.drive", DEFAULT, None),
            ("lfo.rate", DEFAULT, "lfo.wave"),
            ("lfo.depth", TOGGLE, "lfo.target"),
            ("fx.delay", TOGGLE, "fx.delay_time"),
            ("fx.reverb_mix", TOGGLE, "fx.reverb_size"),
        ),
    ),
    "red": (
        (   # Encoder 1: Global + Looper
            ("master.volume", "panic", None),
            ("voice.count", "voice_mode", None),
            ("glide.time", TOGGLE, None),
            ("voice.transpose", DEFAULT, None),
            ("bend.range", DEFAULT, None),
            ("looper.bpm", DEFAULT, None),
            ("looper.click_level", "click", None),
            ("looper.quantize", DEFAULT, None),
        ),
        (   # Encoder 2: Arp + Rest
            ("arp.on", "arp", None),
            ("arp.mode", DEFAULT, None),
            ("arp.rate", DEFAULT, None),
            ("arp.octaves", DEFAULT, None),
            ("fx.analog", DEFAULT, None),
            ("noise.type", DEFAULT, None),
            ("looper.sync", None, None),
            (PRESET, "preset_load", None),
        ),
    ),
}
VOICE_MODES = (("poly", "off"), ("mono", "off"), ("mono", "on"))     # (voice.mode, voice.legato)
TRANSPORT_LABELS = {"stop": "■ Stop", "play": "▶ Play", "record": "● Rec"}
# gruene Seite: je 4 Knoepfe eine Farbe (wie die Baenke): Encoder 1 orange | blau, Encoder 2 gruen | pink
QUAD_COLORS = ((BANK_COLORS[0], BANK_COLORS[1]), (BANK_COLORS[2], BANK_COLORS[3]))
RED_DIM, RED_ON = 0.06, 0.35            # rote Seite: Knopf-LED weiss, heller wenn etwas an ist
SWITCH_RED, SWITCH_GREEN = "#ff0000", "#00ff00"


def rgb(hexcolor: str, brightness: float = LED_BRIGHTNESS) -> tuple[int, int, int]:
    """'#f0a03c' -> (r, g, b) gedimmt."""
    h = hexcolor.lstrip("#")
    return tuple(round(int(h[i:i + 2], 16) * brightness) for i in (0, 2, 4))


class EncoderBinding:
    """Ereignisse der Einheiten -> Regler, Looper, Presets nach LAYOUT. Einheit i nimmt die Belegung
    von Encoder i+1 (nur eine Einheit: die von Encoder 1)."""

    def __init__(self, controller, panic=None, presets=None, load_preset=None, clock=time.monotonic,
                 save_preset=None):
        self.c = controller
        self.clock = clock
        self.panic = panic or (lambda: None)          # alle Noten aus (engine.panic)
        self.presets = presets or (lambda: [])        # () -> Preset-Namen
        self.load_preset = load_preset or (lambda name: None)
        self.save_preset = save_preset                # (name): aktuellen Klang sichern; None = geht nicht
        self._page: dict = {}                         # Einheit -> "green"/"red"
        self._held: dict = {}                         # Einheit -> gehaltener Knopf (oder None)
        self._turned: set = set()                     # (Einheit, Knopf): beim Halten gedreht
        self._bars_rest: dict = {}                    # Einheit -> angefangene Raste (Takte)
        self._last_on: dict = {}                      # Regler -> letzter Wert vor "aus" (TOGGLE)
        self._preset = None                           # beim Blaettern gewaehlt: Name oder NEW
        self._naming: tuple | None = None             # (Einheit, NameEntry): Namenseingabe offen
        self._name_press: float | None = None         # Preset-Knopf in der Eingabe gedrueckt seit
        self.touched: dict = {}                       # Einheit -> (zuletzt gedreht, Zeit): Displays (oled.py)

    def page(self, unit: Unit) -> str:
        return self._page.get(unit.index, "green")

    def layout(self, unit: Unit) -> tuple:
        return LAYOUT[self.page(unit)][min(unit.index, len(LAYOUT["green"]) - 1)]

    def __call__(self, unit: Unit, ev: tuple):
        kind = ev[0]
        if kind == "switch":
            page = PAGES[1] if ev[1] else PAGES[0]
            if self._entry(unit):                     # kommt auch nach einem Lesefehler: dann offen lassen
                self._name_press = None
                if page != self.page(unit):           # andere Seite: Eingabe abbrechen
                    self._naming = None
            self._page[unit.index] = page
            self._held[unit.index] = None
            return
        knobs = self.layout(unit)
        entry = self._entry(unit)
        if entry and knobs[ev[1]][0] == PRESET:
            self._name_event(unit, entry, ev)
            return
        if kind == "turn":
            _, k, counts, held = ev
            turn, _, alt = knobs[k]
            if held and alt:
                self._turned.add((unit.index, k))
                turn = alt
            self._turn(unit, turn, counts / COUNTS_PER_DETENT)
        elif kind == "press":
            k = ev[1]
            self._held[unit.index] = k
            self._turned.discard((unit.index, k))
            if not knobs[k][2]:                         # ohne "gedrueckt drehen": sofort
                if knobs[k][1] == "preset_load" and self._preset is NEW:
                    self._naming = (unit.index, nameentry.NameEntry(nameentry.suggest(self.presets())))
                    self._name_press = None
                else:
                    self._press(knobs[k])
        elif kind == "release":
            k = ev[1]
            if self._held.get(unit.index) == k:
                self._held[unit.index] = None
            if knobs[k][2] and (unit.index, k) not in self._turned:
                self._press(knobs[k])
            self._turned.discard((unit.index, k))
            if knobs[k][2] == BARS:
                self._bars_rest[unit.index] = 0.0

    # ----------------------------- Preset speichern -----------------------------
    def _entry(self, unit: Unit) -> nameentry.NameEntry | None:
        return self._naming[1] if self._naming and self._naming[0] == unit.index else None

    def _name_event(self, unit: Unit, entry: nameentry.NameEntry, ev: tuple):
        """Preset-Knopf bei offener Namenseingabe. Kurz zaehlt beim Loslassen, lang schon beim Halten (tick)."""
        kind = ev[0]
        if kind == "turn":
            if not ev[3]:                               # Wackeln beim Druecken aendert kein Zeichen
                entry.turn(ev[2] / COUNTS_PER_DETENT)
        elif kind == "press":
            self._held[unit.index] = ev[1]
            self._name_press = self.clock()
        elif kind == "release":
            self._held[unit.index] = None
            since, self._name_press = self._name_press, None
            if since is None:                           # der Druck, der die Eingabe geoeffnet hat
                return
            if self.clock() - since >= LONG_PRESS:
                self._save(unit, entry)
            elif not entry.press():                     # abgebrochen: wieder das aktuelle Preset
                self._naming = self._preset = None
                self.touched[unit.index] = (PRESET, self.clock())

    def tick(self, unit: Unit):
        """Nach jeder Abfrage: lang genug gedrueckt? Dann gleich speichern, nicht erst beim Loslassen."""
        entry = self._entry(unit)
        if entry and self._name_press is not None and self.clock() - self._name_press >= LONG_PRESS:
            self._name_press = None
            self._save(unit, entry)

    def _save(self, unit: Unit, entry: nameentry.NameEntry):
        name = entry.name()
        exists = nameentry.find(self.presets(), name)
        if exists and entry.confirm != exists:          # erst nachfragen, nochmal lang = ueberschreiben
            entry.confirm, entry.failed = exists, False
            return
        try:
            self.save_preset(exists or name)
        except OSError:
            log.exception("Preset speichern")
            entry.failed = True
            return
        self._naming = self._preset = None
        self.touched[unit.index] = (SAVED, self.clock())

    # ----------------------------- Drehen -----------------------------
    def _turn(self, unit: Unit, what, detents: float):
        if what:
            self.touched[unit.index] = ("looper.bars" if what == BARS else what, self.clock())
        if what == BARS:                                # eine Raste = ein Takt
            rest = self._bars_rest.get(unit.index, 0.0) + detents
            n = int(rest)
            self._bars_rest[unit.index] = rest - n
            for _ in range(abs(n)):
                self.c.transport("bar_add" if n > 0 else "bar_remove")
        elif what == PRESET:
            self._browse(detents)
        elif what:
            self.c.nudge_param(what, detents, accel=accel(detents))

    def _browse(self, detents: float):
        names = list(self.presets()) + ([NEW] if self.save_preset else [])
        if not names:
            return
        cur = self._preset if self._preset in names else self.c.params.preset_name
        i = names.index(cur) if cur in names else 0
        step = int(detents) or (1 if detents > 0 else -1)
        self._preset = names[max(0, min(len(names) - 1, i + step))]

    # ----------------------------- Druecken -----------------------------
    def _set(self, pid: str, value):
        self.c.params.set(pid, value, source="midi")

    def _press(self, knob: tuple):
        pid, action, _ = knob
        if action == DEFAULT and pid in self.c.params.params:
            self._set(pid, self.c.params.params[pid].default)
        elif action == TOGGLE:
            self._toggle(pid)
        elif action in TRANSPORT_LABELS:
            self.c.transport(action)
        elif action == "panic":
            self.panic()
        elif action == "voice_mode":
            v = self.c.params.values
            cur = (v["voice.mode"], v["voice.legato"] if v["voice.mode"] == "mono" else "off")
            i = VOICE_MODES.index(cur) if cur in VOICE_MODES else -1
            mode, legato = VOICE_MODES[(i + 1) % len(VOICE_MODES)]
            self._set("voice.mode", mode)
            if mode == "mono":
                self._set("voice.legato", legato)
        elif action == "arp":
            self._set("arp.on", "off" if self.c.params.values["arp.on"] != "off" else "on")
        elif action == "click":
            self._set("looper.click", "off" if self.c.params.values["looper.click"] == "on" else "on")
        elif action == "preset_load" and self._preset:
            self.load_preset(self._preset)

    def _toggle(self, pid: str):
        """Aus = Minimum (merkt sich den Wert), an = gemerkter Wert, sonst Standard oder Mitte."""
        p, cur = self.c.params.params[pid], self.c.params.values[pid]
        if cur > p.min:
            self._last_on[pid] = cur
            self._set(pid, p.min)
        else:
            back = self._last_on.get(pid) or (p.default if p.default > p.min else p.min + (p.max - p.min) / 2)
            self._set(pid, back)

    # ----------------------------- Anzeige -----------------------------
    def _press_text(self, knob: tuple) -> tuple[str | None, bool]:
        """(Text fuer die Web-UI, ist an?). Deutsch, der Browser uebersetzt."""
        pid, action, _ = knob
        v = self.c.params.values
        if action == TOGGLE:
            on = v[pid] > self.c.params.params[pid].min
            return ("an" if on else "aus"), on
        if action in TRANSPORT_LABELS:
            return TRANSPORT_LABELS[action], False
        if action == "panic":
            return "Panic", False
        if action == "voice_mode":
            mono = v["voice.mode"] == "mono"
            return ("Poly" if not mono else "Mono + Legato" if v["voice.legato"] == "on" else "Mono"), mono
        if action == "arp":
            return ("Arp an/aus"), v["arp.on"] != "off"
        if action == "click":
            on = v["looper.click"] == "on"
            return ("Click an" if on else "Click aus"), on
        if action == "preset_load":
            if self._naming:
                return self._naming[1].hint(), True
            return ("Name eingeben" if self._preset is NEW else "Laden"), False
        return None, False

    def view(self, unit: Unit) -> dict:
        """Fuer die Encoder-Ansicht: Seite, gehaltener Knopf und je Knopf was drehen/druecken tut."""
        knobs = []
        for knob in self.layout(unit):
            press, on = self._press_text(knob)
            show = [("looper.bars" if x == BARS else x) for x in (knob[0], knob[2])]   # Takte: Wert zeigen
            knobs.append({"id": show[0], "alt": show[1], "press": press, "on": on})
        out = {"page": self.page(unit), "encoder": min(unit.index, 1) + 1,
               "held": self._held.get(unit.index), "knobs": knobs}
        if any(k[0] == PRESET for k in self.layout(unit)):
            new = self._preset is NEW
            out["preset"] = NEW_TEXT if new else self._preset or self.c.params.preset_name
            out["preset_new"] = new                     # Text statt Name: Anzeige uebersetzt
            entry = self._entry(unit)
            out["naming"] = {**entry.view(), "hint": entry.hint()} if entry else None
        return out

    def leds(self, unit: Unit) -> list:
        """Gruen: je 4 Knoepfe eine Farbe (QUAD_COLORS), Schalter gruen. Rot: weiss (hell = an), Schalter rot."""
        if self.page(unit) == "red":
            return ([rgb("#ffffff", RED_ON if self._press_text(k)[1] else RED_DIM) for k in self.layout(unit)]
                    + [rgb(SWITCH_RED)])
        left, right = QUAD_COLORS[min(unit.index, len(QUAD_COLORS) - 1)]
        return [rgb(left)] * 4 + [rgb(right)] * 4 + [rgb(SWITCH_GREEN)]
