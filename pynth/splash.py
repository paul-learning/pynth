"""Startbild auf den beiden Displays, solange der Pi und pynth hochfahren.

Laeuft als eigener kleiner Dienst (deploy/pynth-splash.service) frueh beim Booten, lange bevor pynth
spielbereit ist: `python -S -m pynth.splash`. Importiert nur oled.py (kein numpy, kein Audio), damit
es schnell da ist. Display 1: das Wort "pynth" wird von links aufgedeckt, darunter laeuft ein Punkt
ueber eine Sinuswelle. Display 2: 8 Knoepfe und eine Tastatur, ein Arpeggio drueckt die Tasten und
dreht dabei je einen Knopf.

Sparsam, weil pynth gleichzeitig startet: 6 Bilder pro Sekunde, nice 10, und pro Bild aendern sich
nur wenige Spalten (oled.Screen schickt nur die). Uebergabe: pynth ruft stop() (Displays.start),
das beendet diesen Prozess per SIGTERM (PID in PID_FILE) und wartet, bis er weg ist; erst dann
zeichnet pynth. Ohne pynth endet das Startbild nach MAX_SECONDS und schaltet die Displays aus.
"""
from __future__ import annotations

import logging
import math
import os
import signal
import time

from . import oled

log = logging.getLogger("pynth.splash")

FPS = 6
MAX_SECONDS = 180.0             # wie TimeoutStartSec in pynth.service
WAIT_FOR_BUS = 30.0             # s: /dev/i2c-N und die Rechte darauf (udev, Gruppe i2c) kommen beim Booten
                                # erst nach und nach
RETRY = (0.3, 1.0)              # Display antwortet (noch) nicht: schnell neu versuchen, nicht wie pynth bis 30 s
PID_FILE = "/dev/shm/pynth-splash.pid"
REVEAL = 12                     # Bilder, bis "pynth" ganz aufgedeckt ist (2 s)
# Standbild noch vor systemd (deploy/pynth-bootlogo.sh, als init= im Kernel-Aufruf): Bytes je Display,
# erzeugt von bootlogo_lines(). Gibt es die Datei, war das Logo schon da: kein Aufdecken mehr.
BOOTLOGO = "/usr/local/lib/pynth/bootlogo.txt"

# "pynth" in Kleinbuchstaben, 5 x 9 (Unterlaengen fuer p und y), 3-fach gross
_LOGO = {
    "p": "..... ..... ####. #...# #...# #...# ####. #.... #....",
    "y": "..... ..... #...# #...# #...# #...# .#### ....# .###.",
    "n": "..... ..... ####. #...# #...# #...# #...# ..... .....",
    "t": ".#... .#... ####. .#... .#... .#..# ..##. ..... .....",
    "h": "#.... #.... ####. #...# #...# #...# #...# ..... .....",
}
LOGO = {ch: [sum(1 << y for y, r in enumerate(rows.split()) if r[x] == "#") for x in range(5)]
        for ch, rows in _LOGO.items()}
LOGO_SCALE, LOGO_Y = 3, 4
WAVE_Y, WAVE_A = 50, 8          # Mitte und Hoehe der Welle unter dem Logo

KNOB_Y, KNOB_R = 10, 6
KEYS_Y, KEY_W, N_WHITE = 26, 9, 14     # zwei Oktaven weisse Tasten, 14 * 9 = 126 Pixel
BLACK_AFTER = (0, 1, 3, 4, 5)          # schwarze Taste rechts neben weisser Taste (je Oktave)
ARP = (0, 2, 4, 7, 9, 11, 13, 11, 9, 7, 4, 2)   # weisse Tasten: Dreiklaenge hoch und runter
GOLDEN = 0.618


def logo_width() -> int:
    return (5 * 5 + 4) * LOGO_SCALE                   # 5 Zeichen, je 1 Spalte Abstand


def wave_y(x: int) -> int:
    return round(WAVE_Y - WAVE_A * math.sin(x / oled.W * 4 * math.pi))


def draw_logo(f: oled.Frame, n: int):
    x = (oled.W - logo_width()) // 2
    for ch in "pynth":
        for cx, bits in enumerate(LOGO[ch]):
            y = 0
            while bits:
                if bits & 1:
                    f.fill(x + cx * LOGO_SCALE, LOGO_Y + y * LOGO_SCALE, LOGO_SCALE, LOGO_SCALE)
                bits >>= 1
                y += 1
        x += 6 * LOGO_SCALE
    for x in range(0, oled.W, 2):                       # Welle gepunktet, der Punkt laeuft darueber
        f.pixel(x, wave_y(x))
    if n < REVEAL:                                      # aufdecken: rechts vom Strich noch dunkel
        edge = (n + 1) * oled.W // REVEAL
        f.fill(edge, 0, oled.W - edge, oled.H, on=False)
        f.fill(edge - 1, 0, 1, oled.H)
        return
    x = ((n - REVEAL) * 4) % oled.W
    y = wave_y(x)
    f.fill(x - 1, y - 1, 3, 3)
    f.pixel(x, y - 2), f.pixel(x, y + 2), f.pixel(x - 2, y), f.pixel(x + 2, y)


def knob_value(k: int, step: int) -> float:
    """Wert von Knopf k (0..1): bei jedem Arp-Schritt dreht sich nur ein Knopf (wenig Bus-Last)."""
    hits = (step - k) // 8 + 1 if step >= k else 0
    return (0.3 + GOLDEN * hits) % 1.0


def draw_board(f: oled.Frame, n: int):
    step = n // 2                                       # 3 Noten pro Sekunde
    for k in range(8):
        cx = 8 + 16 * k
        f.circle(cx, KNOB_Y, KNOB_R)
        a = math.radians(225 - 270 * knob_value(k, step))       # 7 Uhr .. 5 Uhr
        f.line(cx, KNOB_Y, cx + round((KNOB_R - 1) * math.cos(a)), KNOB_Y - round((KNOB_R - 1) * math.sin(a)))
    x0 = (oled.W - N_WHITE * KEY_W) // 2
    held = ARP[step % len(ARP)]
    h = oled.H - KEYS_Y
    for i in range(N_WHITE):
        x = x0 + i * KEY_W
        f.rect(x, KEYS_Y, KEY_W + 1, h)
        if i == held:                                   # gedrueckt: Taste unten hell
            f.fill(x + 2, KEYS_Y + h // 2 + 2, KEY_W - 3, h // 2 - 4)
    for i in range(N_WHITE - 1):
        if i % 7 in BLACK_AFTER:
            f.fill(x0 + (i + 1) * KEY_W - 2, KEYS_Y, 5, h // 2 + 2)


def draw(index: int, n: int) -> oled.Frame:
    """Bild n (ab 0) fuer Display index (0 = Logo, 1 = Knoepfe + Tastatur)."""
    f = oled.Frame()
    (draw_logo if index % 2 == 0 else draw_board)(f, n)
    return f


# ----------------------------- Uebergabe an pynth -----------------------------
def _running_pid(pid_file: str = PID_FILE) -> int | None:
    try:
        with open(pid_file) as fh:
            pid = int(fh.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            if b"pynth.splash" not in fh.read():
                return None                             # PID neu vergeben: nicht unser Startbild
    except (OSError, ValueError):
        return None
    return pid


def stop(wait: float = 2.0, pid_file: str = PID_FILE, sleep=time.sleep) -> bool:
    """Von pynth: Startbild beenden und bis zu wait s warten, bis es die Busse freigibt.
    True = es lief eins."""
    pid = _running_pid(pid_file)
    if pid is None:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            break
        sleep(0.05)
    return True


def uptime() -> float:
    """Sekunden seit dem Einschalten (fuers Log: wann das Startbild kam)."""
    try:
        with open("/proc/uptime") as fh:
            return float(fh.read().split()[0])
    except (OSError, ValueError):
        return -1.0


def _usable(path: str, exists=os.path.exists, access=os.access) -> bool:
    """Bus da und beschreibbar (die Gruppe i2c setzt udev erst etwas nach dem Anlegen)."""
    return exists(path) and access(path, os.R_OK | os.W_OK)


def bootlogo_lines(buses=oled.BUSES) -> str:
    """Standbild fuer deploy/pynth-bootlogo.sh: je Zeile "BUS ANZAHL 0x.. 0x.." = ein I2C-Schreibzugriff
    (i2ctransfer). Je Display: Einrichten (wie oled.INIT), dann 8 Seiten (Adresse setzen, 128 Bytes).
    Das Bild ist das erste fertige Bild des Startbilds, so geht es nahtlos weiter."""
    out = []
    for i, bus in enumerate(buses):
        frame = draw(i, REVEAL if i % 2 == 0 else 0)
        writes = [bytes([0x00, *oled.INIT])]
        for p in range(oled.PAGES):
            writes.append(bytes([0x00, 0xB0 | p, oled.COL_OFFSET & 0x0F, 0x10 | (oled.COL_OFFSET >> 4)]))
            writes.append(b"\x40" + frame.page(p))
        out += [f"{bus} {len(w)} " + " ".join(f"0x{b:02x}" for b in w) for w in writes]
    return "\n".join(out) + "\n"


def run(buses=None, max_seconds: float = MAX_SECONDS, clock=time.monotonic, sleep=time.sleep,
        factory=oled.SH1106, pid_file: str = PID_FILE, exists=os.path.exists, access=os.access) -> int:
    """Animation, bis SIGTERM kommt (pynth uebernimmt) oder max_seconds vorbei sind. Gibt die Zahl der
    Bilder zurueck."""
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(1))
    try:
        os.setpriority(os.PRIO_PROCESS, 0, 10)
    except OSError:
        pass
    try:
        with open(pid_file, "w") as fh:
            fh.write(str(os.getpid()))
    except OSError:
        pass
    start = clock()
    log.info("Startbild gestartet, %.1f s nach dem Einschalten", uptime())
    want = tuple(buses) if buses is not None else oled.BUSES
    seen: dict = {}                                      # Bus -> Zeit seit Einschalten, als /dev/i2c-N kam
    screens: list = []

    def add_ready():
        """Busse, die jetzt da und beschreibbar sind, als Display dazunehmen (jedes fuer sich)."""
        for i, b in enumerate(want):
            if any(s.bus == b for s in screens):
                continue
            path = f"/dev/i2c-{b}"
            if b not in seen and exists(path):
                seen[b] = uptime()
            if _usable(path, exists, access):
                log.info("Bus %d da nach %.1f s, beschreibbar nach %.1f s (seit dem Einschalten)",
                         b, seen.get(b, -1.0), uptime())
                screens.append(oled.Screen(i, b, factory, backoff=RETRY))

    while not stopping and clock() - start < WAIT_FOR_BUS and not screens:
        add_ready()                                      # Busse kommen beim Booten erst nach und nach
        if not screens:
            sleep(0.05)
    if not screens:
        log.info("Keine Display-Busse %s (nicht eingerichtet oder keine Rechte), Startbild endet", want)
    n = n0 = REVEAL if exists(BOOTLOGO) else 0          # Logo stand schon da: nicht nochmal aufdecken
    shown = False
    try:
        while screens and not stopping and clock() - start < max_seconds:
            t = clock()
            if len(screens) < len(want) and t - start < WAIT_FOR_BUS:
                add_ready()                              # das zweite Display kommt etwas spaeter
            for s in screens:
                s.show(("splash", s.index, n), t)
            if not shown and any(s.online for s in screens):
                shown = True
                log.info("Startbild sichtbar, %.1f s nach dem Einschalten", uptime())
            n += 1
            sleep(max(0.0, 1.0 / FPS - (clock() - t)))
    finally:
        log.info("Startbild endet (%s), %.1f s nach dem Einschalten",
                 "pynth uebernimmt" if stopping else "Zeit um" if screens else "keine Displays", uptime())
        for s in screens:
            s.off()                                     # dunkel; pynth zeichnet danach neu (init schaltet an)
        try:
            with open(pid_file) as fh:
                mine = fh.read().strip() == str(os.getpid())
            if mine:
                os.unlink(pid_file)
        except OSError:
            pass
    return n - n0


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--bootlogo"]:                   # fuer deploy/install-bootlogo.sh
        sys.stdout.write(bootlogo_lines())
        sys.exit(0)
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")    # Zeit setzt das Journal
    run()
