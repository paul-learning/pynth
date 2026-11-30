"""WLAN-Status und -Wechsel fuer die Web-UI.

Status liest nmcli ohne Rechte. Scannen, Verbinden und Hotspot laufen ueber das
root-Skript /usr/local/sbin/pynth-wifi (per sudo, siehe deploy/install-wifi.sh).
Fehlt das (z.B. am Laptop), meldet die API das nur, der Synth laeuft normal weiter.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading

from .i18n import Msg
from .system import install_cmd

log = logging.getLogger("pynth.wifi")

HELPER = "/usr/local/sbin/pynth-wifi"
HOTSPOT = "pynth-hotspot"

# Hotspot-Passwort (#67): WPA2-Passphrase, 8 bis 63 druckbare ASCII-Zeichen. Gespeichert vom
# root-Skript ausserhalb des Repos; ohne eigenes Passwort erzeugt es einmal ein zufaelliges.
PSK_MIN, PSK_MAX = 8, 63
MSG_PSK_LEN = "Passwort muss 8 bis 63 Zeichen haben"
MSG_PSK_CHARS = "Nur Buchstaben a-z/A-Z, Ziffern, Leerzeichen und einfache Zeichen (keine Umlaute)"
MSG_PSK_BUSY = "Ändere Hotspot-Passwort ..."
MSG_PSK_MISSING = "Hotspot-Passwort nicht lesbar: deploy/install-wifi.sh nochmal ausführen"
MESSAGES = (MSG_PSK_LEN, MSG_PSK_CHARS, MSG_PSK_BUSY, MSG_PSK_MISSING)


def check_psk(pw) -> str:
    """Neues Hotspot-Passwort pruefen; ValueError mit Text fuer die UI."""
    pw = str(pw or "")
    if not PSK_MIN <= len(pw) <= PSK_MAX:
        raise ValueError(MSG_PSK_LEN)
    if not all(" " <= c <= "~" for c in pw):
        raise ValueError(MSG_PSK_CHARS)
    return pw


# Ausgaben des root-Skripts (deploy/pynth-wifi) -> Meldung fuer die Web-UI (#107)
HELPER_PATTERNS = (
    (re.compile(r"^Verbunden mit (.+)$"), "Verbunden mit {ssid}"),
    (re.compile(r"^Verbindung mit (.+) fehlgeschlagen \(falsches Passwort oder Netz nicht in Reichweite\)$"),
     "Verbindung mit {ssid} fehlgeschlagen (falsches Passwort oder Netz nicht in Reichweite)"),
)


def helper_msg(line: str):
    """Letzte Zeile des Skripts als Msg; feste Texte bleiben Text (tr kennt sie direkt)."""
    for rx, text in HELPER_PATTERNS:
        m = rx.match(line)
        if m:
            return Msg(text, ssid=m[1])
    return line


def split_terse(line: str) -> list[str]:
    """nmcli -t: Felder mit ':' getrennt, ':' und '\\' im Wert mit '\\' maskiert."""
    out, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


class Wifi:
    def __init__(self, on_change=None, repo=None):
        self.on_change = on_change or (lambda status: None)
        self.setup_cmd = install_cmd(repo, "install-wifi.sh")     # Hinweis in der UI, falls nicht eingerichtet
        self.busy = None          # z.B. "Verbinde mit X ..."
        self.last = None          # {"ok": bool, "msg": str}
        self._lock = threading.Lock()

    def _run(self, args, stdin=None, timeout=20):
        return subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout)

    def _helper(self, cmd, stdin=None, timeout=150):
        return self._run(["sudo", "-n", HELPER, cmd], stdin, timeout)

    def status(self) -> dict:
        st = {"available": False, "setup": False, "setup_cmd": self.setup_cmd, "mode": "offline", "connection": None,
              "ip": None, "busy": self.busy, "last": self.last}
        if not shutil.which("nmcli"):
            return st
        st["setup"] = os.path.exists(HELPER)
        try:
            r = self._run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev"], timeout=5)
        except (OSError, subprocess.SubprocessError):
            return st
        for line in r.stdout.splitlines():
            f = split_terse(line)
            if len(f) < 4 or f[1] != "wifi":
                continue
            st["available"], st["iface"] = True, f[0]
            if f[2] == "connected":
                st["mode"] = "hotspot" if f[3] == HOTSPOT else "client"
                st["connection"] = f[3]
            elif f[2].startswith("connecting"):
                st["mode"] = "connecting"
            try:
                ip = self._run(["nmcli", "-g", "IP4.ADDRESS", "dev", "show", f[0]], timeout=5).stdout
                st["ip"] = ip.split("|")[0].strip().split("/")[0] or None
            except (OSError, subprocess.SubprocessError):
                pass
            break
        return st

    def scan(self) -> dict:
        try:
            r = self._helper("scan", timeout=40)
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "error": Msg("Scan fehlgeschlagen: {e}", e=str(e))}
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or r.stdout).strip()[-300:]
                    or "WLAN-Setup nicht installiert (deploy/install-wifi.sh)"}
        nets, known, mode = {}, set(), None
        for line in r.stdout.splitlines():
            kind, _, rest = line.partition(":")
            if kind == "mode":
                mode = rest
            elif kind == "known":
                known.add(split_terse(rest)[0])
            elif kind == "net":
                f = split_terse(rest)
                if len(f) < 3 or not f[2]:
                    continue
                sig = int(f[0]) if f[0].isdigit() else 0
                if f[2] not in nets or nets[f[2]]["signal"] < sig:
                    nets[f[2]] = {"ssid": f[2], "signal": sig, "secure": f[1] not in ("", "--")}
        for n in nets.values():
            n["known"] = n["ssid"] in known
        seen = sorted(nets.values(), key=lambda n: -n["signal"])
        unseen = [{"ssid": k, "signal": None, "secure": True, "known": True}
                  for k in sorted(known) if k and k not in nets]     # gespeichert, gerade nicht gesehen
        return {"ok": True, "mode": mode, "cached": mode == "hotspot", "networks": seen + unseen}

    def _background(self, label, cmd, stdin=None):
        with self._lock:
            if self.busy:
                return False
            self.busy = label
        self.on_change(self.status())

        def work():
            try:
                r = self._helper(cmd, stdin)
                msg = (r.stdout.strip().splitlines() or [r.stderr.strip() or "fertig"])[-1]
                self.last = {"ok": r.returncode == 0, "msg": helper_msg(msg)}
            except (OSError, subprocess.SubprocessError) as e:
                self.last = {"ok": False, "msg": str(e)}
            log.info("WLAN: %s", self.last["msg"])
            self.busy = None
            self.on_change(self.status())
        threading.Thread(target=work, name="wifi", daemon=True).start()
        return True

    def connect(self, ssid: str, password: str = "") -> bool:
        ssid, password = str(ssid), str(password or "")
        if not ssid or "\n" in ssid or "\n" in password:
            raise ValueError("ungueltige Eingabe")
        return self._background(Msg("Verbinde mit {ssid} ...", ssid=ssid), "connect", f"{ssid}\n{password}\n")

    def hotspot(self) -> bool:
        return self._background("Starte Hotspot ...", "hotspot")

    def known(self) -> bool:
        return self._background("Suche bekanntes WLAN ...", "known")

    def rescan(self) -> bool:
        return self._background("Suche WLANs ...", "rescan")

    def hotspot_info(self) -> dict:
        """Name und Passwort des Hotspots fuer die Web-UI, dazu die Grenzen fuer die Eingabe."""
        out = {"ok": False, "ssid": None, "password": None, "min": PSK_MIN, "max": PSK_MAX, "error": None}
        try:
            r = self._helper("psk", timeout=10)
        except (OSError, subprocess.SubprocessError):
            r = None
        lines = r.stdout.splitlines() if r and r.returncode == 0 else []
        if len(lines) >= 2 and lines[1]:
            out.update(ok=True, ssid=lines[0], password=lines[1])
        else:
            out["error"] = MSG_PSK_MISSING
        return out

    def set_hotspot_psk(self, password) -> bool:
        """Neues Passwort speichern; laeuft der Hotspot, startet er damit neu (im Hintergrund)."""
        pw = check_psk(password)
        return self._background(MSG_PSK_BUSY, "setpsk", pw + "\n")
