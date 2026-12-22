"""Pi ausschalten / neu starten aus der Web-UI, dazu IP-Adressen und Einrichtungs-Befehle.
Das Update (git pull, Probelauf, Rueckweg) steht in update.py.

Der Dienst laeuft als User pynth ohne root-Rechte. Erlaubt sind per sudo genau diese
Befehle (deploy/pynth-system.sudoers, eingerichtet mit deploy/install-system.sh), sonst nichts.
Fehlt die Regel (z.B. am Laptop), meldet die API das nur.
"""
from __future__ import annotations

import logging
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

from . import events
from .i18n import Msg, lines

log = logging.getLogger("pynth.system")

SYSTEMCTL = "/usr/bin/systemctl"
COMMANDS = {
    "poweroff": [SYSTEMCTL, "--no-block", "poweroff"],
    "reboot": [SYSTEMCTL, "--no-block", "reboot"],
}
RESTART = [SYSTEMCTL, "--no-block", "restart", "pynth.service"]   # fuer das Update (update.py)
MESSAGES = {
    "poweroff": "Pi fährt herunter. Wenn die grüne LED aus ist (ca. 20 s), kannst du den Stecker ziehen.",
    "reboot": "Pi startet neu. Die Seite lädt von selbst neu, sobald Pynth wieder läuft (ca. 1 Minute).",
}
CUTOFF_MSG = "Pi fährt herunter. Der Akku schaltet sich danach selbst ab (ca. 30 s, dann sind alle LEDs aus)."
BUSY_TEXT = {"poweroff": "Ausschalten", "reboot": "Neustart", "update": "Update"}   # "Läuft schon: ..."


HOTSPOT_NET = "10.42."      # NetworkManager-Hotspot (shared), der Pi ist dort 10.42.0.1


def parse_addresses(out: str) -> list[dict]:
    """Ausgabe von `ip -4 -o addr show` -> [{"iface", "ip", "kind"}], ohne Loopback.
    kind: "lan" (Kabel), "wlan", "hotspot" (eigener Hotspot) oder "other"."""
    res = []
    for line in out.splitlines():
        f = line.split()
        if len(f) < 4 or f[2] != "inet" or f[1] == "lo" or "host" in f[4:6]:
            continue
        iface, ip = f[1].split("@")[0], f[3].split("/")[0]
        if iface.startswith(("wl", "ap")):
            kind = "hotspot" if ip.startswith(HOTSPOT_NET) else "wlan"
        elif iface.startswith(("eth", "en")):
            kind = "lan"
        else:
            kind = "other"
        res.append({"iface": iface, "ip": ip, "kind": kind})
    return res


def addresses() -> dict:
    """IP-Adressen des Pi fuer die System-Karte (bei jedem Aufruf neu, WLAN/Hotspot wechseln).
    Ohne `ip` (z.B. am Mac): leere Liste."""
    try:
        r = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=5)
        ips = parse_addresses(r.stdout) if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        ips = []
    return {"host": socket.gethostname(), "ips": ips}


def _sudo(args, timeout=10) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo", "-n", *args], capture_output=True, text=True, timeout=timeout)


def notify_ready():
    """systemd (Type=notify) melden: spielbereit. Ohne NOTIFY_SOCKET (Laptop) passiert nichts."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(b"READY=1", addr)
    except OSError as e:
        log.warning("systemd-Meldung 'bereit' fehlgeschlagen: %s", e)


def install_cmd(repo: Path | None, script: str) -> str:
    """Befehl zum Einrichten am Pi, mit dem echten Pfad des Checkouts (fuer Hinweise in der UI)."""
    return f"sudo bash {Path(repo) if repo else '.'}/deploy/{script}"


_allowed: dict[str, bool] = {}


def allowed(cmd: str) -> bool:
    """Darf pynth den Befehl ("poweroff", "reboot", "restart") per sudo ausfuehren?
    (sudo -l prueft nur, fuehrt nichts aus). Nur "ja" wird gemerkt: die Regel kann spaeter dazukommen."""
    if not _allowed.get(cmd):
        args = RESTART if cmd == "restart" else COMMANDS[cmd]
        try:
            _allowed[cmd] = _sudo(["-l", *args], timeout=5).returncode == 0
        except (OSError, subprocess.SubprocessError):
            _allowed[cmd] = False
    return _allowed[cmd]


class Busy:
    """Was gerade laeuft (Ausschalten, Neustart, Update): nie zwei davon gleichzeitig.
    System und Updater teilen sich ein Busy (app.py)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.label: str | None = None

    def take(self, label: str) -> Msg | None:
        """None = belegt fuer label, sonst Fehlertext."""
        with self.lock:
            if self.label:
                return Msg("Läuft schon: {what}", what=Msg(BUSY_TEXT.get(self.label, self.label)))
            self.label = label
            return None

    def release(self):
        self.label = None


class System:
    def __init__(self, broadcast, before_shutdown=None, repo: Path | None = None, busy: Busy | None = None,
                 cuts_power=None):
        """broadcast(event, data): Live-Meldung an alle Browser.
        before_shutdown(): Zustand sichern, Noten aus (vor Ausschalten/Neustart).
        repo: Git-Checkout (nur fuer den Einrichtungs-Befehl in der UI).
        cuts_power(): trennt der Akku nach dem Ausschalten selbst den Strom? (battery.py)"""
        self.cuts_power = cuts_power or (lambda: False)
        self.broadcast = broadcast
        self.before_shutdown = before_shutdown or (lambda: None)
        self.busy = busy or Busy()
        self.setup_cmd = install_cmd(repo, "install-system.sh")

    def status(self) -> dict:
        return {"setup": all(allowed(c) for c in COMMANDS), "busy": self.busy.label,
                "setup_cmd": self.setup_cmd, "network": addresses()}

    def power(self, cmd: str, why: Msg | None = None) -> dict:
        """cmd = "poweroff" oder "reboot". why: Grund, wenn nicht jemand in der Web-UI gedrueckt hat."""
        if cmd not in COMMANDS:
            raise ValueError("unbekannter Befehl")
        if not allowed(cmd):
            return {"ok": False, "error": Msg("Nicht eingerichtet. Einmal am Pi ausführen: {cmd}", cmd=self.setup_cmd)}
        err = self.busy.take(cmd)
        if err:
            return {"ok": False, "error": err}
        try:
            self.before_shutdown()
        except Exception:                       # Ausschalten trotzdem, Zustand ist ohnehin max. 5 s alt
            log.exception("Zustand vor dem %s nicht gesichert", cmd)
        time.sleep(0.3)                          # Release der Noten ausklingen lassen
        log.info("System: %s (%s)", cmd, why or "aus der Web-UI")
        msg = CUTOFF_MSG if cmd == "poweroff" and self.cuts_power() else MESSAGES[cmd]
        if why:
            msg = lines(why, Msg(msg))
        try:
            r = _sudo(COMMANDS[cmd])
        except (OSError, subprocess.SubprocessError) as e:
            r = None
            err = str(e)
        if r is None or r.returncode != 0:
            err = err if r is None else (r.stderr or r.stdout).strip()[-300:] or Msg("Fehler {code}", code=r.returncode)
            log.warning("System: %s fehlgeschlagen: %s", cmd, err)
            self.busy.release()
            return {"ok": False, "error": err}
        self.broadcast(events.SYSTEM, {"state": cmd, "msg": msg})
        return {"ok": True, "msg": msg}
