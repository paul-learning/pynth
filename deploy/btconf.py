"""/etc/bluetooth/main.conf fuer BLE-MIDI einstellen (install-bluetooth.sh).

Aufruf: python3 btconf.py /etc/bluetooth/main.conf   (aendert die Datei, Sicherung macht das Skript)

- Verbindungsintervall 7,5 bis 15 ms statt 30 bis 50 ms (Standard des Kernels): sonst kommt jede
  Note bis zu 50 ms spaeter. Die BLE-MIDI-Spezifikation empfiehlt 15 ms oder weniger.
- AutoEnable: Bluetooth ist nach dem Booten an (alte BlueZ-Fassungen hatten das aus).

Neue BlueZ (ab 5.6x): Abschnitt [LE], MinConnectionInterval. Alte: [Controller], LEMinConnectionInterval.
Die Werte zaehlen in 1,25 ms. Inline-Kommentare kennt BlueZ nicht: die Markierung steht in einer
eigenen Zeile darueber (pynth/btmidi.py erkennt daran, dass das Skript lief). Mehrfach ausfuehren
aendert nichts mehr.
"""
from __future__ import annotations

import re
import sys

MARK = "# pynth: BLE-MIDI (deploy/install-bluetooth.sh)"
MIN_IV, MAX_IV = 6, 12          # 7,5 ms und 15 ms


def settings(text: str) -> dict[str, dict[str, str]]:
    if re.search(r"^\s*#?\s*LEMinConnectionInterval\s*=", text, re.M):      # altes BlueZ
        le = {"Controller": {"LEMinConnectionInterval": str(MIN_IV), "LEMaxConnectionInterval": str(MAX_IV),
                             "LEConnectionLatency": "0"}}
    else:
        le = {"LE": {"MinConnectionInterval": str(MIN_IV), "MaxConnectionInterval": str(MAX_IV),
                     "ConnectionLatency": "0"}}
    return {**le, "Policy": {"AutoEnable": "true"}}


def apply(text: str) -> str:
    want = settings(text)
    lines = [ln for ln in text.splitlines() if ln.strip() != MARK]       # alte Markierungen weg
    out: list[str] = []
    done: set[tuple[str, str]] = set()
    section = ""

    def finish(sec):
        """Was im Abschnitt fehlte, am Ende des Abschnitts anhaengen."""
        for key, val in want.get(sec, {}).items():
            if (sec, key) not in done:
                while out and not out[-1].strip():
                    out.pop()
                out.extend([MARK, f"{key}={val}", ""])
                done.add((sec, key))

    for ln in lines:
        m = re.match(r"^\s*\[(.+?)\]\s*$", ln)
        if m:
            finish(section)
            section = m[1]
            out.append(ln)
            continue
        k = re.match(r"^\s*#?\s*(\w+)\s*=", ln)
        if k and k[1] in want.get(section, {}):
            key = k[1]
            if (section, key) in done:
                if not ln.lstrip().startswith("#"):
                    out.append("#" + ln)        # doppelt gesetzt: auskommentieren
                else:
                    out.append(ln)
                continue
            out.extend([MARK, f"{key}={want[section][key]}"])
            done.add((section, key))
            continue
        out.append(ln)
    finish(section)
    for sec, keys in want.items():               # Abschnitt fehlt ganz
        if any((sec, k) not in done for k in keys):
            while out and not out[-1].strip():
                out.pop()
            out.extend(["", f"[{sec}]"])
            section = sec
            finish(sec)
    return "\n".join(out).rstrip("\n") + "\n"


if __name__ == "__main__":
    path = sys.argv[1]
    try:
        with open(path, encoding="utf-8") as f:
            old = f.read()
    except FileNotFoundError:
        old = ""
    new = apply(old)
    if new != old:
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)
        print("geaendert:", path)
    else:
        print("schon eingestellt:", path)
