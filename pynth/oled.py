"""Displays ueber den Encodern: je Encoder-Einheit ein 1,3"-OLED (SH1106, 128x64, I2C 0x3C) (#141).

Display 1 gehoert zu Encoder 1, Display 2 zu Encoder 2. Jedes zeigt oben die Seite (gruen/rot) und
darunter in 8 Spalten die 8 Regler der Einheit, in derselben Reihenfolge wie die Knoepfe: Balken mit
dem Wert, darunter ein Kuerzel (Mockup mockups/pynth-pult-encoder-displays). Knopf gehalten: die
"gedrueckt drehen"-Belegung. Gerade gedreht: der Regler gross mit Namen und Wert (TOUCH_SHOW s lang),
beim Preset-Knopf das gewaehlte Preset.

Jedes Display haengt an seinem eigenen Software-I2C-Bus (Adresse 0x3C ist fest): Display 1 Bus 5
(GPIO16/26), Display 2 Bus 6 (GPIO24/25). Geschrieben wird wie bei den Encodern direkt ueber
/dev/i2c-N mit os.write (gibt den GIL frei, anders als smbus2/luma, siehe Review-Lehre), seitenweise
und nur die Seiten, die sich geaendert haben. Alles im eigenen Thread "displays", nie im Audio-Thread.
Fehlt ein Bus oder ein Display, laeuft pynth normal weiter (Log-Hinweis, spaeter neuer Versuch).
"""
from __future__ import annotations

import errno
import fcntl
import logging
import os
import threading
import time

from . import i18n

log = logging.getLogger("pynth.oled")

W, H = 128, 64
PAGES = H // 8
ADDRESS = 0x3C
BUSES = (5, 6)                  # Display 1, 2 (i2c-gpio, README "Displays")
I2C_SLAVE = 0x0703
COL_OFFSET = 2                  # SH1106: 132 Spalten RAM, sichtbar ab Spalte 2
CONTRAST = 0xCF
TOUCH_SHOW = 1.5                # s: gedrehter Regler gross
INTERVAL = 0.05                 # s zwischen zwei Blicken auf den Zustand (gezeichnet nur bei Aenderung)
MIN_REDRAW = 0.1                # s: hoechstens 10 Bilder pro Sekunde beim Drehen (Bus und CPU schonen)
NICE = 10                       # Thread "displays" hinter allen anderen (Audio ist ohnehin SCHED_FIFO)
SLEEP_AFTER = 600.0             # s ohne Aenderung: Display aus (OLEDs brennen ein), naechste Aenderung weckt
BACKOFF_START, BACKOFF_MAX = 2.0, 30.0

# Steuerbyte 0x00 = Befehle folgen. Wie luma.oled sh1106, plus DC-DC an (0xAD 0x8B).
INIT = bytes([0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40, 0xAD, 0x8B, 0xA1, 0xC8, 0xDA, 0x12,
              0x81, CONTRAST, 0xD9, 0x22, 0xDB, 0x40, 0xA4, 0xA6, 0xAF])
DISPLAY_OFF, DISPLAY_ON = 0xAE, 0xAF


def parse_buses(text: str | None) -> tuple | None:
    """--displays: '5,6' -> (5, 6); 'off' -> (); None = automatisch (BUSES, soweit eingerichtet)."""
    if text is None:
        return None
    text = text.strip().lower()
    if text in ("", "off", "aus", "none", "0"):
        return ()
    out = tuple(int(p) for p in text.split(","))
    if any(b < 0 for b in out):
        raise ValueError(f"I2C-Bus ungueltig: {text}")
    return out


def resolve_buses(buses, exists=os.path.exists) -> tuple:
    """Busse, die es gibt (am Laptop / in CI keiner). Reihenfolge = Display 1, 2."""
    if buses is None:
        buses = BUSES
    return tuple(b for b in buses if exists(f"/dev/i2c-{b}"))


# ----------------------------- Schrift -----------------------------
# 5x7 (Namen, Werte) und 3x5 (Kuerzel unter den Spalten). Nur Grossbuchstaben: Text wird mit
# norm() umgewandelt (Umlaute -> AE, OE, UE). Je Zeichen Zeilen von oben, '#' = Pixel an.
_FONT5 = """
A .###. #...# #...# ##### #...# #...# #...#
B ####. #...# #...# ####. #...# #...# ####.
C .###. #...# #.... #.... #.... #...# .###.
D ####. #...# #...# #...# #...# #...# ####.
E ##### #.... #.... ####. #.... #.... #####
F ##### #.... #.... ####. #.... #.... #....
G .###. #...# #.... #.### #...# #...# .####
H #...# #...# #...# ##### #...# #...# #...#
I .###. ..#.. ..#.. ..#.. ..#.. ..#.. .###.
J ..### ...#. ...#. ...#. ...#. #..#. .##..
K #...# #..#. #.#.. ##... #.#.. #..#. #...#
L #.... #.... #.... #.... #.... #.... #####
M #...# ##.## #.#.# #.#.# #...# #...# #...#
N #...# #...# ##..# #.#.# #..## #...# #...#
O .###. #...# #...# #...# #...# #...# .###.
P ####. #...# #...# ####. #.... #.... #....
Q .###. #...# #...# #...# #.#.# #..#. .##.#
R ####. #...# #...# ####. #.#.. #..#. #...#
S .#### #.... #.... .###. ....# ....# ####.
T ##### ..#.. ..#.. ..#.. ..#.. ..#.. ..#..
U #...# #...# #...# #...# #...# #...# .###.
V #...# #...# #...# #...# #...# .#.#. ..#..
W #...# #...# #...# #.#.# #.#.# #.#.# .#.#.
X #...# #...# .#.#. ..#.. .#.#. #...# #...#
Y #...# #...# .#.#. ..#.. ..#.. ..#.. ..#..
Z ##### ....# ...#. ..#.. .#... #.... #####
0 .###. #...# #..## #.#.# ##..# #...# .###.
1 ..#.. .##.. ..#.. ..#.. ..#.. ..#.. .###.
2 .###. #...# ....# ...#. ..#.. .#... #####
3 ##### ...#. ..#.. ...#. ....# #...# .###.
4 ...#. ..##. .#.#. #..#. ##### ...#. ...#.
5 ##### #.... ####. ....# ....# #...# .###.
6 ..##. .#... #.... ####. #...# #...# .###.
7 ##### ....# ...#. ..#.. .#... .#... .#...
8 .###. #...# #...# .###. #...# #...# .###.
9 .###. #...# #...# .#### ....# ...#. .##..
. ..... ..... ..... ..... ..... .##.. .##..
, ..... ..... ..... ..... .##.. ..#.. .#...
- ..... ..... ..... ##### ..... ..... .....
+ ..... ..#.. ..#.. ##### ..#.. ..#.. .....
/ ..... ....# ...#. ..#.. .#... #.... .....
: ..... .##.. .##.. ..... .##.. .##.. .....
% ##... ##..# ...#. ..#.. .#... #..## ...##
( ...#. ..#.. .#... .#... .#... ..#.. ...#.
) .#... ..#.. ...#. ...#. ...#. ..#.. .#...
' ..#.. ..#.. .#... ..... ..... ..... .....
> .#... ..#.. ...#. ....# ...#. ..#.. .#...
< ...#. ..#.. .#... #.... .#... ..#.. ...#.
= ..... ..... ##### ..... ##### ..... .....
? .###. #...# ....# ...#. ..#.. ..... ..#..
! ..#.. ..#.. ..#.. ..#.. ..#.. ..... ..#..
_ ..... ..... ..... ..... ..... ..... #####
# .#.#. .#.#. ##### .#.#. ##### .#.#. .#.#.
* ..... ..#.. #.#.# .###. #.#.# ..#.. .....
"""
_FONT3 = """
A .#. #.# ### #.# #.#
B ##. #.# ##. #.# ##.
C .## #.. #.. #.. .##
D ##. #.# #.# #.# ##.
E ### #.. ##. #.. ###
F ### #.. ##. #.. #..
G .## #.. #.# #.# .##
H #.# #.# ### #.# #.#
I ### .#. .#. .#. ###
J ..# ..# ..# #.# .#.
K #.# #.# ##. #.# #.#
L #.. #.. #.. #.. ###
M #.# ### ### #.# #.#
N ##. #.# #.# #.# #.#
O .#. #.# #.# #.# .#.
P ##. #.# ##. #.. #..
Q .#. #.# #.# ### .##
R ##. #.# ##. #.# #.#
S .## #.. .#. ..# ##.
T ### .#. .#. .#. .#.
U #.# #.# #.# #.# ###
V #.# #.# #.# #.# .#.
W #.# #.# ### ### #.#
X #.# #.# .#. #.# #.#
Y #.# #.# .#. .#. .#.
Z ### ..# .#. #.. ###
0 ### #.# #.# #.# ###
1 .#. ##. .#. .#. ###
2 ##. ..# .#. #.. ###
3 ##. ..# .#. ..# ##.
4 #.# #.# ### ..# ..#
5 ### #.. ##. ..# ##.
6 .## #.. ### #.# ###
7 ### ..# .#. .#. .#.
8 ### #.# ### #.# ###
9 ### #.# ### ..# ##.
- ... ... ### ... ...
+ ... .#. ### .#. ...
/ ..# ..# .#. #.. #..
. ... ... ... ... .#.
"""


def _parse_font(text: str) -> dict:
    """-> {Zeichen: [Spalte, ...]}, Spalte = Bits von oben (Bit 0 = oberste Zeile)."""
    font = {}
    for line in text.strip().splitlines():
        ch, *rows = line.split(" ")
        cols = []
        for x in range(len(rows[0])):
            cols.append(sum(1 << y for y, r in enumerate(rows) if r[x] == "#"))
        font[ch] = cols
    font[" "] = [0] * len(next(iter(font.values())))
    return font


FONT5, FONT3 = _parse_font(_FONT5), _parse_font(_FONT3)
_UMLAUTE = str.maketrans({"Ä": "AE", "Ö": "OE", "Ü": "UE", "ß": "SS", "·": "-", "→": ">", "←": "<", "−": "-"})


def norm(text: str) -> str:
    return str(text).upper().translate(_UMLAUTE)


def text_width(text: str, small: bool = False, scale: int = 1) -> int:
    n = len(norm(text))
    return (n * (4 if small else 6) - 1) * scale if n else 0


# ----------------------------- Bild -----------------------------
class Frame:
    """128x64 Pixel, 1 Bit, so abgelegt wie im SH1106: 8 Seiten zu je 128 Bytes (Bit 0 = oben)."""

    def __init__(self):
        self.buf = bytearray(W * PAGES)

    def pixel(self, x: int, y: int, on: bool = True):
        if 0 <= x < W and 0 <= y < H:
            i, bit = (y >> 3) * W + x, 1 << (y & 7)
            if on:
                self.buf[i] |= bit
            else:
                self.buf[i] &= ~bit & 0xFF

    def get(self, x: int, y: int) -> bool:
        return bool(self.buf[(y >> 3) * W + x] & (1 << (y & 7)))

    def fill(self, x: int, y: int, w: int, h: int, on: bool = True):
        """Rechteck fuellen (spaltenweise je Seite, schneller als Pixel fuer Pixel)."""
        x0, x1, y0, y1 = max(0, x), min(W, x + w), max(0, y), min(H, y + h)
        if x0 >= x1 or y0 >= y1:
            return
        for page in range(y0 >> 3, ((y1 - 1) >> 3) + 1):
            lo, hi = max(y0, page * 8) - page * 8, min(y1, page * 8 + 8) - page * 8
            mask = ((1 << hi) - 1) & ~((1 << lo) - 1)
            base = page * W
            for xx in range(x0, x1):
                if on:
                    self.buf[base + xx] |= mask
                else:
                    self.buf[base + xx] &= ~mask & 0xFF

    def rect(self, x: int, y: int, w: int, h: int):
        self.fill(x, y, w, 1)
        self.fill(x, y + h - 1, w, 1)
        self.fill(x, y, 1, h)
        self.fill(x + w - 1, y, 1, h)

    def line(self, x0: int, y0: int, x1: int, y1: int, on: bool = True):
        """Linie (Bresenham)."""
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        while True:
            self.pixel(x0, y0, on)
            if x0 == x1 and y0 == y1:
                return
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def circle(self, cx: int, cy: int, r: int, on: bool = True):
        """Kreislinie (Mittelpunkt-Verfahren)."""
        x, y, err = r, 0, 1 - r
        while x >= y:
            for px, py in ((x, y), (y, x), (-y, x), (-x, y), (-x, -y), (-y, -x), (y, -x), (x, -y)):
                self.pixel(cx + px, cy + py, on)
            y += 1
            if err < 0:
                err += 2 * y + 1
            else:
                x -= 1
                err += 2 * (y - x) + 1

    def text(self, x: int, y: int, text: str, small: bool = False, scale: int = 1, on: bool = True) -> int:
        """Text ab (x, y) = links oben. Gibt das x hinter dem Text zurueck."""
        font = FONT3 if small else FONT5
        buf = self.buf
        for ch in norm(text):
            cols = font.get(ch) or font.get("?") or font["-"]
            if scale == 1 and 0 <= y < H:                     # schnell: Spalte als Byte in 1-2 Seiten
                page, shift = y >> 3, y & 7
                for cx, bits in enumerate(cols):
                    xx = x + cx
                    if not 0 <= xx < W:
                        continue
                    v = bits << shift
                    for i, part in ((page * W + xx, v & 0xFF), ((page + 1) * W + xx, v >> 8)):
                        if part and i < len(buf):
                            if on:
                                buf[i] |= part
                            else:
                                buf[i] &= ~part & 0xFF
                x += len(cols) + 1
                continue
            for cx, bits in enumerate(cols):
                y_ = 0
                while bits:
                    if bits & 1:
                        if scale == 1:
                            self.pixel(x + cx, y + y_, on)
                        else:
                            self.fill(x + cx * scale, y + y_ * scale, scale, scale, on)
                    bits >>= 1
                    y_ += 1
            x += (len(cols) + 1) * scale
        return x

    def center(self, y: int, text: str, small: bool = False, scale: int = 1, x0: int = 0, w: int = W,
               on: bool = True):
        self.text(x0 + (w - text_width(text, small, scale)) // 2, y, text, small, scale, on)

    def page(self, p: int) -> bytes:
        return bytes(self.buf[p * W:(p + 1) * W])


# ----------------------------- Was gezeigt wird -----------------------------
# Texte deutsch im Code, angezeigt in LANG ueber i18n.EN (wie die Web-UI, #40). Der Pi kennt die
# Sprache des Browsers nicht, darum die Standardsprache der UI (englisch).
LANG = i18n.DEFAULT_LANG


def tr(text: str) -> str:
    return i18n.EN.get(text, text) if LANG == "en" else text


# Kopfzeile je (Seite, Encoder): Seite 1 = Schalter 1 (gruen), Seite 2 = Schalter 0 (rot).
TITLES = {("green", 1): "E1 Osc Hülle", ("green", 2): "E2 Filter FX",
          ("red", 1): "E1 Global", ("red", 2): "E2 Arp Preset"}
PAGE_TAGS = {"green": "Seite 1", "red": "Seite 2"}
# Kuerzel je Regler (Mockup), aus den englischen Namen (Synth-Begriffe, in beiden Sprachen gleich)
SHORT = {
    "mix.osc1": "OS1", "mix.osc2": "OS2", "osc2.detune": "DET", "mix.noise": "NOI",
    "env.attack": "ATK", "env.decay": "DEC", "env.sustain": "SUS", "env.release": "REL",
    "osc1.wave": "WV1", "osc2.wave": "WV2", "osc1.octave": "OC1", "osc2.octave": "OC2", "looper.bars": "BAR",
    "filter.cutoff": "CUT", "filter.resonance": "RES", "filter.env_amount": "ENV", "filter.drive": "DRV",
    "lfo.rate": "LFO", "lfo.depth": "DEP", "fx.delay": "DLY", "fx.reverb_mix": "REV",
    "lfo.wave": "LWV", "lfo.target": "TGT", "fx.delay_time": "DLT", "fx.reverb_size": "SIZ",
    "master.volume": "VOL", "voice.count": "VCE", "glide.time": "GLD", "voice.transpose": "TRP",
    "bend.range": "PB", "looper.bpm": "BPM", "looper.click_level": "CLK", "looper.quantize": "QNT",
    "arp.on": "ARP", "arp.mode": "PAT", "arp.rate": "DIV", "arp.octaves": "OCT",
    "fx.analog": "ANA", "noise.type": "CLR", "looper.sync": "SYN", "@preset": "PRE",
}
# Lange Namen, wo Param.label allein nicht reicht ("Wellenform" gibt es dreimal)
LONG = {
    "mix.osc1": "Osc 1 Mix", "mix.osc2": "Osc 2 Mix", "mix.noise": "Noise Mix",
    "osc1.wave": "Osc 1 Welle", "osc2.wave": "Osc 2 Welle", "osc1.octave": "Osc 1 Oktave",
    "osc2.octave": "Osc 2 Oktave", "lfo.wave": "LFO Welle", "lfo.target": "LFO Ziel", "lfo.rate": "LFO Rate",
    "lfo.depth": "LFO Tiefe", "noise.type": "Noise Farbe", "arp.mode": "Arp Muster", "arp.rate": "Arp Teilung",
    "arp.octaves": "Arp Oktaven", "fx.delay": "Delay Mix", "env.release": "Release",
}
BAR_TOP, BAR_H = 13, 38          # Spaltenbalken: y 13..50, Kuerzel darunter
PRESET, SAVED = "@preset", "@saved"   # wie in encoders.py (hier ohne Import, damit oled.py allein testbar ist)
NAME_COLS = 10                   # so viele Zeichen passen doppelt gross nebeneinander


def fmt(p, v) -> str:
    """Wert fuer die Anzeige, kurz (passt doppelt gross auf 128 Pixel)."""
    if p.is_choice:
        i = p.choices.index(v) if v in p.choices else 0
        return tr(str(p.labels[i] if p.labels else v))
    v = float(v)
    if p.unit == "Hz":
        if v >= 1000:
            return f"{v / 1000:.1f}k Hz" if v < 10000 else f"{v / 1000:.0f}k Hz"
        return f"{v:.0f} Hz" if v >= 10 else f"{v:.2f} Hz"
    if p.unit == "s":
        return f"{v * 1000:.0f} ms" if v < 1 else f"{v:.2f} s"
    if p.step:
        s = f"{v:+.0f}" if p.min < 0 and v else f"{v:.0f}"
        return f"{s} {tr(p.unit)}".strip()
    if p.unit:                                  # z.B. Verstimmung in ct
        return f"{v:+.0f} {tr(p.unit)}" if p.min < 0 and v else f"{v:.0f} {tr(p.unit)}"
    pct = v * 100 if p.max <= 1 else v          # 0..1 und -1..1 als Prozent
    return f"{pct:+.0f}" if p.min < 0 and round(pct) else f"{pct:.0f}"


def fill_span(p, v) -> tuple[float, float]:
    """(von, bis) als Anteil der Balkenhoehe: Werte von 0 (bzw. der Mitte) aus, Auswahl als Stufe."""
    if p.is_choice:
        n = len(p.choices)
        i = p.choices.index(v) if v in p.choices else 0
        return i / n, (i + 1) / n
    x = max(0.0, min(1.0, p.to_norm(v)))
    z = p.to_norm(0) if p.min < 0 < p.max else 0.0
    return min(x, z), max(x, z)


def scene(unit: dict | None, encoder: int, params, touched=None, now: float = 0.0) -> tuple:
    """Was ein Display zeigen soll, als vergleichbares Tupel (gezeichnet nur bei Aenderung).
    unit: Eintrag aus EncoderPoller.view()["units"] (None = keine Einheit), encoder: 1 oder 2,
    touched: (Regler-ID, Zeit) des zuletzt gedrehten Reglers dieser Einheit."""
    if not unit or not unit.get("online"):
        return ("msg", f"Encoder {encoder}", tr("nicht verbunden"))
    page = unit.get("page", "green")
    title = tr(TITLES.get((page, unit.get("encoder", encoder)), f"E{encoder}"))
    knobs = unit.get("knobs") or []
    held = unit.get("held")
    alt = held is not None and held < len(knobs) and bool(knobs[held].get("alt"))
    tag = tr("Halten" if alt else PAGE_TAGS.get(page, ""))
    naming = unit.get("naming")
    if naming:                                      # Preset-Name eingeben: bleibt stehen, bis er fertig ist
        return ("name", title, tag, tr("Preset-Name"), naming["text"], naming["cursor"], tr(naming["hint"]))
    if touched and now - touched[1] < TOUCH_SHOW:
        pid = touched[0]
        if pid in (PRESET, SAVED):
            name, hint = unit.get("preset") or "", "Drücken: laden" if pid == PRESET else "Gespeichert"
            if unit.get("preset_new"):
                name, hint = tr(name), "Drücken: Name"
            return ("big", title, tag, "Preset", name, None, tr(hint))
        p = params.params.get(pid)
        if p is not None:
            v = params.values[pid]
            lo, hi = fill_span(p, v)
            return ("big", title, tag, tr(LONG.get(pid, p.label)), fmt(p, v),
                    (round(lo * (W - 4)), round(hi * (W - 4))), "")
    cols = []
    for k in knobs:
        pid = k.get("alt") if alt else k.get("id")
        p = params.params.get(pid) if pid else None
        if p is not None:
            lo, hi = fill_span(p, params.values[pid])
            span = (round(lo * (BAR_H - 2)), max(round(hi * (BAR_H - 2)), round(lo * (BAR_H - 2)) + 1))
        else:
            span = None
        cols.append((SHORT.get(pid, "-") if pid else "-", span, bool(k.get("on")) and not alt))
    return ("knobs", title, tag, tuple(cols))


BATTERY_W = 17                   # Akku-Symbol rechts in der Kopfzeile


def battery_text(info: dict | None) -> str | None:
    """Ladestand im Akku-Symbol, "+" = laedt. None = kein Akku."""
    if not info:
        return None
    return f"{info['percent']}{'+' if info['charging'] else ''}"


def draw_battery(f: Frame, text: str):
    """Akku-Symbol mit Prozentzahl, dunkel auf der hellen Kopfzeile."""
    x = W - BATTERY_W
    f.fill(x, 1, BATTERY_W - 2, 9, on=False)
    f.fill(W - 2, 4, 1, 3, on=False)                          # Pluspol
    f.center(3, text, small=True, x0=x, w=BATTERY_W - 2)


def render(sc: tuple, battery: str | None = None) -> Frame:
    """scene() -> Bild."""
    kind = sc[0]
    if kind == "splash":                                      # Startbild (splash.py)
        from .splash import draw
        return draw(*sc[1:])
    f = Frame()
    if kind == "msg":
        f.center(18, sc[1])
        f.center(34, sc[2])
        return f
    _, title, tag = sc[:3]
    f.fill(0, 0, W, 11)                                       # Kopfzeile invertiert
    f.text(2, 2, title, on=False)
    right = W - 2
    if battery is not None:
        draw_battery(f, battery)
        right = W - BATTERY_W - 3
    f.text(right - text_width(tag), 2, tag, on=False)
    if kind == "knobs":
        for i, (label, span, on) in enumerate(sc[3]):
            x = i * 16
            if span is not None:
                f.rect(x + 4, BAR_TOP, 8, BAR_H)
                lo, hi = span
                f.fill(x + 5, BAR_TOP + BAR_H - 1 - hi, 6, hi - lo)
            if on:                                            # an (z.B. LFO, Delay): Kuerzel invertiert
                f.fill(x + 1, 55, 15, 9)
            f.center(57, label, small=True, x0=x, w=16, on=not on)
    elif kind == "big":
        _, _, _, label, value, bar, hint = sc
        f.center(14, label)
        scale = 2 if text_width(value, scale=2) <= W else 1
        f.center(27 if scale == 2 else 31, value, scale=scale)
        if bar is not None:
            f.rect(0, 50, W, 10)
            f.fill(2 + bar[0], 52, max(1, bar[1] - bar[0]), 6)
        elif hint:
            f.center(53, hint)
    elif kind == "name":
        _, _, _, label, text, cursor, hint = sc
        f.center(14, label)
        draw_name(f, text, cursor)
        f.center(53, hint)
    return f


def draw_name(f: Frame, text: str, cursor: int | None):
    """Name doppelt gross, Strich unter der Schreibstelle (None: unter dem ganzen Vorschlag).
    Laengere Namen wandern nach links, damit die Schreibstelle sichtbar bleibt."""
    end = len(text) if cursor is None else cursor + 1
    start = max(0, end - NAME_COLS) if cursor is not None else 0
    shown = text[start:start + NAME_COLS]
    x = (W - NAME_COLS * 12) // 2
    f.text(x, 27, shown, scale=2)
    a, b = (0, len(shown)) if cursor is None else (cursor - start, cursor - start + 1)
    f.fill(x + a * 12, 44, (b - a) * 12 - 2, 2)


# ----------------------------- SH1106 -----------------------------
class SH1106:
    """Ein Display an /dev/i2c-N, geschrieben mit os.write (je Befehl/Seite ein Zugriff)."""

    def __init__(self, bus: int, address: int = ADDRESS):
        self.bus, self.address = bus, address
        self._fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
        fcntl.ioctl(self._fd, I2C_SLAVE, address)          # Zahl als Argument: GIL frei

    def _write(self, data: bytes):
        if os.write(self._fd, data) != len(data):
            raise OSError(errno.EIO, "nicht ganz geschrieben")

    def command(self, *cmd: int):
        self._write(bytes([0x00, *cmd]))

    def init(self):
        self.command(*INIT)

    def page(self, p: int, data: bytes, x0: int = 0):
        """Bytes ab Spalte x0 der Seite p (nur der geaenderte Teil wird geschickt)."""
        col = COL_OFFSET + x0
        self.command(0xB0 | p, col & 0x0F, 0x10 | (col >> 4))
        self._write(b"\x40" + data)

    def close(self):
        try:
            os.close(self._fd)
        except OSError:
            pass


class Screen:
    """Zustand eines Displays: was zuletzt drauf ist, Fehler, Schlafen. Ohne Thread testbar."""

    def __init__(self, index: int, bus: int, factory=SH1106, backoff=(BACKOFF_START, BACKOFF_MAX)):
        self.index, self.bus = index, bus                   # index 0 = Display 1 (Encoder 1)
        self.backoff = backoff                              # (erste Pause, laengste Pause) nach Fehlern
        self._factory = factory
        self.dev = None
        self.pages: list | None = None                     # zuletzt geschriebene Seiten; None = alles neu
        self.scene = None
        self.battery: str | None = None                    # Text im Akku-Symbol
        self.changed_at = 0.0
        self.drawn_at = float("-inf")
        self.asleep = False
        self.failures = 0
        self.retry_at = 0.0
        self.online = False

    def name(self) -> str:
        return f"Display {self.index + 1} (Bus {self.bus}, 0x{ADDRESS:02x})"

    def show(self, sc: tuple, now: float, battery: str | None = None):
        """Neues Bild nur bei Aenderung; nach SLEEP_AFTER ohne Aenderung aus. Fehler: spaeter neu.
        battery: Text im Akku-Symbol. Er zaehlt nicht als Aenderung: ein ladender Akku weckt das
        Display nicht und haelt es nicht wach."""
        if now < self.retry_at:
            return
        try:
            if self.dev is None:
                self.dev = self._factory(self.bus)
                self.dev.init()
                self.pages, self.asleep = None, False
            changed = sc != self.scene or self.pages is None
            dirty = changed or (battery != self.battery and not self.asleep)
            if dirty and self.pages is not None and now - self.drawn_at < MIN_REDRAW:
                pass                                        # gleich wieder: beim naechsten Blick
            elif dirty:
                if self.asleep:
                    self.dev.command(DISPLAY_ON)
                    self.asleep = False
                frame = render(sc, battery)
                for p in range(PAGES):
                    data = frame.page(p)
                    if self.pages is None:
                        self.dev.page(p, data)
                    elif self.pages[p] != data:                # nur die geaenderten Spalten schicken
                        old = self.pages[p]
                        a = next(i for i in range(W) if old[i] != data[i])
                        b = next(i for i in range(W - 1, -1, -1) if old[i] != data[i]) + 1
                        self.dev.page(p, data[a:b], a)
                        self.pages[p] = data
                if self.pages is None:
                    self.pages = [frame.page(p) for p in range(PAGES)]
                self.scene, self.battery, self.drawn_at = sc, battery, now
                if changed:
                    self.changed_at = now
            elif not self.asleep and now - self.changed_at > SLEEP_AFTER:
                self.dev.command(DISPLAY_OFF)
                self.asleep = True
        except OSError as e:
            self._failed(e, now)
            return
        if not self.online:
            log.info("%s verbunden", self.name())
        self.online, self.failures = True, 0

    def _failed(self, e: OSError, now: float):
        self.failures += 1
        wait = min(self.backoff[1], self.backoff[0] * 2 ** min(self.failures - 1, 10))
        self.retry_at = now + wait
        if self.online:
            log.warning("%s antwortet nicht mehr (%s), neuer Versuch in %.0f s", self.name(), e, wait)
        elif self.failures == 1:
            log.info("%s nicht gefunden (%s), versuche es weiter", self.name(), e)
        self.online = False
        self.close()

    def off(self):
        """Beim Beenden: Display dunkel (sonst bleibt das letzte Bild stehen und brennt ein)."""
        if self.dev is not None:
            try:
                self.dev.command(DISPLAY_OFF)
            except OSError:
                pass
        self.close()

    def close(self):
        if self.dev is not None:
            self.dev.close()
        self.dev, self.pages, self.scene = None, None, None


class Displays:
    """Thread "displays": schaut alle INTERVAL s auf Encoder-Ansicht und Werte, zeichnet bei Aenderung.

    view() -> EncoderPoller.view() (wird dort als Ganzes ersetzt, also ohne Lock lesbar),
    touched(i) -> (Regler-ID, Zeit) des zuletzt gedrehten Reglers von Einheit i (EncoderBinding)."""

    def __init__(self, buses, view, params, touched=None, factory=SH1106, clock=time.monotonic,
                 battery=None):
        self.screens = [Screen(i, b, factory) for i, b in enumerate(buses)]
        self.view, self.params = view, params
        self.touched = touched or (lambda i: None)
        self.clock = clock
        self.battery = battery                              # BatteryMonitor (battery.py) oder None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def info(self) -> list[dict]:
        return [{"bus": s.bus, "address": f"0x{ADDRESS:02x}", "online": s.online} for s in self.screens]

    def tick(self):
        now = self.clock()
        units = (self.view() or {}).get("units") or []
        info = self.battery.info() if self.battery else None
        alarm = self._battery_alarm(info)
        for s in self.screens:
            unit = units[s.index] if s.index < len(units) else None
            try:
                sc = scene(unit, s.index + 1, self.params, self.touched(s.index), now)
            except Exception:                   # noqa: BLE001 - Anzeige darf den Thread nicht stoppen
                log.exception("Display %d: Bild", s.index + 1)
                continue
            last = s is self.screens[-1]                    # Akku nur auf dem rechten Display
            s.show(alarm if alarm and last else sc, now, battery_text(info) if last else None)

    def _battery_alarm(self, info: dict | None) -> tuple | None:
        """Grosse Meldung statt der Regler: Akku leer (bleibt stehen) oder gerade schwach geworden."""
        if info and info["empty"]:
            return ("msg", f"{tr('Akku leer')} {info['percent']} %", tr("Netzteil anstecken"))
        if info and info["low"] and self.battery.warning():
            return ("msg", f"{tr('Akku schwach')} {info['percent']} %", tr("Netzteil anstecken"))
        return None

    def _run(self):
        try:                                                # nur dieser Thread (Linux: Thread-ID)
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), NICE)
        except (OSError, AttributeError):
            pass
        from . import splash
        if splash.stop():                                   # Startbild beim Booten: Busse freigeben
            log.info("Startbild beendet, Displays zeigen jetzt pynth")
        try:
            while not self._stop.wait(INTERVAL):
                self.tick()
        finally:
            for s in self.screens:
                s.off()

    def start(self):
        if self.screens and self._thread is None:
            self._thread = threading.Thread(target=self._run, name="displays", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
