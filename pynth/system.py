"""Pi ausschalten / neu starten und Pynth aktualisieren (git pull + Neustart) aus der Web-UI.

Der Dienst laeuft als User pynth ohne root-Rechte. Erlaubt sind per sudo genau diese
Befehle (deploy/pynth-system.sudoers, eingerichtet mit deploy/install-system.sh), sonst nichts.
Fehlt die Regel (z.B. am Laptop), meldet die API das nur.

Das Update braucht kein root: das Repo gehoert dem User pynth. Weil die Web-UI keine
Anmeldung hat, ist es durch eine kurze PIN geschuetzt (nicht das System-Passwort, das wuerde
unverschluesselt uebers WLAN gehen). Gesetzt wird sie am Pi mit `python -m pynth --set-pin`,
gespeichert nur als Hash in pin.json. Nach 5 Fehlversuchen ist 5 Minuten Pause.

Rueckweg (#62): vor dem Neustart rendert der neue Stand einmal zur Probe (--render), sonst
zurueck auf den alten Commit ohne Neustart. Danach merkt update-pending.json den alten Commit;
wird der neue Stand nach dem Neustart nicht spielbereit, setzt deploy/update_guard.py (vor
jedem Start, ausserhalb des Repos installiert) das Repo zurueck. started() meldet den Ausgang.
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import events
from .storage import load_json, save_json

log = logging.getLogger("pynth.system")

SYSTEMCTL = "/usr/bin/systemctl"
COMMANDS = {
    "poweroff": [SYSTEMCTL, "--no-block", "poweroff"],
    "reboot": [SYSTEMCTL, "--no-block", "reboot"],
}
RESTART = [SYSTEMCTL, "--no-block", "restart", "pynth.service"]
BRANCH = "main"
PIN_ITER = 100_000
MAX_FAILS, LOCK_S = 5, 300
GUARD = Path("/usr/local/lib/pynth/update_guard.py")   # von deploy/install-system.sh
PENDING, RESULT = "update-pending.json", "update-result.json"   # wie in deploy/update_guard.py
SMOKE_TIMEOUT = 180
MESSAGES = {
    "poweroff": "Pi fährt herunter. Wenn die grüne LED aus ist (ca. 20 s), kannst du den Stecker ziehen.",
    "reboot": "Pi startet neu. Die Seite lädt von selbst neu, sobald Pynth wieder läuft (ca. 1 Minute).",
}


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


def _hash(pin: str, salt: bytes, iterations: int = PIN_ITER) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, iterations).hex()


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


def set_pin(pin_file: Path) -> int:
    """Kommandozeile: PIN fuer das Update aus der Web-UI setzen (python -m pynth --set-pin)."""
    print("PIN fuer 'Update' in der Web-UI (4 bis 32 Zeichen, z.B. 4-6 Ziffern).")
    pin = getpass.getpass("Neue PIN: ")
    if not 4 <= len(pin) <= 32:
        print("Die PIN muss 4 bis 32 Zeichen haben. Nichts geaendert.")
        return 1
    if getpass.getpass("PIN wiederholen: ") != pin:
        print("Die beiden Eingaben sind verschieden. Nichts geaendert.")
        return 1
    salt = secrets.token_bytes(16)
    save_json(pin_file, {"salt": salt.hex(), "iter": PIN_ITER, "hash": _hash(pin, salt)}, backup=False)
    try:
        os.chmod(pin_file, 0o600)
    except OSError:
        pass
    print(f"PIN gespeichert in {pin_file}")
    return 0


class System:
    def __init__(self, broadcast, before_shutdown=None, repo: Path | None = None, pin_file: Path | None = None,
                 data: Path | None = None):
        """broadcast(event, data): Live-Meldung an alle Browser.
        before_shutdown(): Zustand sichern, Noten aus (vor Ausschalten/Neustart).
        repo: Git-Checkout von Pynth, pin_file: pin.json (PIN-Hash fuer das Update),
        data: Nutzerdaten-Ordner (update-pending.json, Standard: Ordner von pin_file)."""
        self.broadcast = broadcast
        self.before_shutdown = before_shutdown or (lambda: None)
        self.repo = Path(repo) if repo else None
        self.pin_file = Path(pin_file) if pin_file else None
        self.data = Path(data) if data else (self.pin_file.parent if self.pin_file else None)
        self.busy = None
        self._lock = threading.Lock()
        self._allowed: dict[str, bool] = {}
        self._fails = 0
        self._locked_until = 0.0
        self.update_log: list[str] = []
        self.update_state = ""
        self._version: dict | None = None
        self.rolled_back = False

    def version(self) -> dict:
        """Laufender Stand fuer die System-Karte: Commit, Commit-Zeit (ISO) und PR-Nummer
        (aus "Merge pull request #93 ..." bzw. "... (#93)"). Einmal gelesen, der Stand
        aendert sich erst mit dem Neustart. Ohne Git: {}."""
        if self._version is None:
            v = {}
            if self.repo and (self.repo / ".git").exists():
                try:
                    r = self._git("log", "-1", "--format=%h%x00%cI%x00%s", timeout=5)
                    rev, date, subject = r.stdout.strip().split("\0", 2) if r.returncode == 0 else ("", "", "")
                except (OSError, subprocess.SubprocessError, ValueError):
                    rev = ""
                if rev:
                    m = re.search(r"pull request #(\d+)", subject) or re.search(r"\(#(\d+)\)\s*$", subject)
                    v = {"rev": rev, "date": date, "pr": int(m.group(1)) if m else None}
            self._version = v
        return {**self._version, "rolled_back": self.rolled_back} if self._version else {}

    def allowed(self, cmd: str) -> bool:
        """Darf pynth den Befehl per sudo ausfuehren? (sudo -l prueft nur, fuehrt nichts aus)"""
        if not self._allowed.get(cmd):          # nur "ja" merken: Regel kann spaeter dazukommen
            args = RESTART if cmd == "restart" else COMMANDS[cmd]
            try:
                self._allowed[cmd] = _sudo(["-l", *args], timeout=5).returncode == 0
            except (OSError, subprocess.SubprocessError):
                self._allowed[cmd] = False
        return self._allowed[cmd]

    def status(self) -> dict:
        return {"setup": all(self.allowed(c) for c in COMMANDS), "busy": self.busy,
                "update_setup": self._update_ready(), "update_log": self.update_log,
                "update_state": self.update_state, "version": self.version(),
                "network": addresses()}

    def power(self, cmd: str) -> dict:
        """cmd = "poweroff" oder "reboot"."""
        if cmd not in COMMANDS:
            raise ValueError("unbekannter Befehl")
        if not self.allowed(cmd):
            return {"ok": False, "error": "Nicht eingerichtet. Einmal am Pi ausführen: "
                                          "sudo bash /home/pynth/pynth/deploy/install-system.sh"}
        with self._lock:
            if self.busy:
                return {"ok": False, "error": "Läuft schon: " + self.busy}
            self.busy = cmd
        try:
            self.before_shutdown()
        except Exception:                       # Ausschalten trotzdem, Zustand ist ohnehin max. 5 s alt
            log.exception("Zustand vor dem %s nicht gesichert", cmd)
        time.sleep(0.3)                          # Release der Noten ausklingen lassen
        log.info("System: %s (aus der Web-UI)", cmd)
        try:
            r = _sudo(COMMANDS[cmd])
        except (OSError, subprocess.SubprocessError) as e:
            r = None
            err = str(e)
        if r is None or r.returncode != 0:
            err = err if r is None else (r.stderr or r.stdout).strip()[-300:] or f"Fehler {r.returncode}"
            log.warning("System: %s fehlgeschlagen: %s", cmd, err)
            self.busy = None
            return {"ok": False, "error": err}
        self.broadcast(events.SYSTEM, {"state": cmd, "msg": MESSAGES[cmd]})
        return {"ok": True, "msg": MESSAGES[cmd]}

    # --- Update: git pull + Neustart -------------------------------------------------

    def _pin(self) -> dict | None:
        d = load_json(self.pin_file) if self.pin_file and self.pin_file.exists() else None
        return d if isinstance(d, dict) and d.get("hash") and d.get("salt") else None

    def _update_ready(self) -> dict:
        """Was fehlt noch fuers Update? (fuer den Hinweis in der Web-UI)"""
        return {"pin": self._pin() is not None, "restart": self.allowed("restart"),
                "git": bool(self.repo and (self.repo / ".git").exists()), "rollback": GUARD.exists()}

    def check_pin(self, pin) -> str | None:
        """None = PIN stimmt, sonst Fehlermeldung."""
        now = time.monotonic()
        if now < self._locked_until:
            return f"Zu viele Fehlversuche, bitte {int(self._locked_until - now) + 1} s warten"
        stored = self._pin()
        if stored is None:
            return ("Keine PIN gesetzt. Einmal am Pi ausführen: "
                    "sudo bash /home/pynth/pynth/deploy/install-system.sh")
        try:
            ok = hmac.compare_digest(_hash(str(pin or ""), bytes.fromhex(stored["salt"]),
                                           int(stored.get("iter", PIN_ITER))), stored["hash"])
        except (ValueError, TypeError):
            ok = False
        if ok:
            self._fails = 0
            return None
        self._fails += 1
        log.warning("Update: falsche PIN (%d. Versuch)", self._fails)
        if self._fails >= MAX_FAILS:
            self._fails = 0
            self._locked_until = now + LOCK_S
            return f"Falsche PIN. Zu viele Fehlversuche, Update für {LOCK_S // 60} Minuten gesperrt"
        return "Falsche PIN"

    def update(self, pin) -> dict:
        """PIN pruefen, dann im Hintergrund: git pull, C-Kern vorab uebersetzen, Pynth neu starten.
        Fortschritt kommt als Live-Meldung "update" an alle Browser."""
        if not (self.repo and (self.repo / ".git").exists()):
            return {"ok": False, "error": "Kein Git-Checkout gefunden"}
        with self._lock:
            if self.busy:
                return {"ok": False, "error": "Läuft schon: " + self.busy}
            err = self.check_pin(pin)
            if err:
                return {"ok": False, "error": err}
            if not self.allowed("restart"):
                return {"ok": False, "error": "Neustart nicht eingerichtet. Einmal am Pi ausführen: "
                                              "sudo bash /home/pynth/pynth/deploy/install-system.sh"}
            self.busy = "update"
        self.update_log, self.update_state = [], ""
        threading.Thread(target=self._update_worker, name="update", daemon=True).start()
        return {"ok": True}

    def _say(self, msg: str, state: str = "running"):
        log.info("Update: %s", msg)
        self.update_log.append(msg)
        self.update_state = state
        self.broadcast(events.UPDATE, {"state": state, "msg": msg, "log": self.update_log})

    def _git(self, *args, timeout=30) -> subprocess.CompletedProcess:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True,
                              timeout=timeout, env=env)

    def _update_worker(self):
        try:
            self._do_update()
        except Exception as e:                  # nie mit busy haengen bleiben
            log.exception("Update fehlgeschlagen")
            self._say(f"Fehler: {e}", "error")
        finally:
            self.busy = None

    def _do_update(self):
        branch = self._git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch != BRANCH:
            return self._say(f"Der Pi ist auf Branch „{branch}“, nicht „{BRANCH}“. Bitte per SSH wechseln.",
                             "error")
        old = self._git("rev-parse", "HEAD").stdout.strip()
        self._say("Hole Änderungen von GitHub ...")
        try:
            r = self._git("pull", "--ff-only", "origin", BRANCH, timeout=120)
        except subprocess.TimeoutExpired:
            return self._say("Keine Antwort von GitHub (Internet?). Nichts geändert.", "error")
        if r.returncode != 0:
            msg = (r.stderr or r.stdout).strip().splitlines()
            return self._say("git pull fehlgeschlagen, nichts neu gestartet:\n" + "\n".join(msg[-6:]), "error")
        new = self._git("rev-parse", "HEAD").stdout.strip()
        if new == old:
            return self._say("Schon aktuell, kein Neustart nötig.", "done")
        commits = self._git("log", "--oneline", "--no-decorate", f"{old}..{new}").stdout.strip().splitlines()
        self._say(f"{len(commits)} neue Änderung(en):\n" + "\n".join(commits[:15])
                  + ("\n..." if len(commits) > 15 else ""))
        changed = set(self._git("diff", "--name-only", old, new).stdout.split())
        notes = []
        if changed & {"deploy/pynth.service", "deploy/pynth-system.sudoers", "deploy/update_guard.py"}:
            notes.append("Dienst-Datei/sudo-Regel geändert: per SSH "
                         "sudo bash /home/pynth/pynth/deploy/install-system.sh ausführen.")
        if "requirements.txt" in changed:
            notes.append("requirements.txt geändert: per SSH ~/pynth_venv/bin/pip install -r ~/pynth/requirements.txt")
        if any(f.startswith("deploy/pynth-wifi") or f == "deploy/install-wifi.sh" for f in changed):
            notes.append("WLAN-Skript geändert: per SSH sudo bash /home/pynth/pynth/deploy/install-wifi.sh")
        for n in notes:
            self._say("Hinweis: " + n)
        # Probelauf im neuen Stand: baut dabei auch den C-Kern, dann startet Pynth gleich schnell
        self._say("Übersetze den C-Kern ..." if "pynth/_kernel.c" in changed else "Teste den neuen Stand ...")
        err = self._smoke_test()
        if err:
            if self._git("reset", "--hard", old).returncode == 0:
                self._precompile()              # C-Kern des alten Stands (meist noch im Cache)
                head = "Der neue Stand startet nicht. Zurück auf den alten Stand, Pynth läuft weiter wie vorher."
            else:
                head = f"Der neue Stand startet nicht, Zurücksetzen fehlgeschlagen. Per SSH: git reset --hard {old[:12]}"
            return self._say(head + "\n" + err, "error")
        self._precompile()
        if not GUARD.exists():
            self._say("Hinweis: Ohne Rückweg, falls der neue Stand nach dem Neustart nicht läuft. Einrichten per SSH: "
                      "sudo bash /home/pynth/pynth/deploy/install-system.sh")
        self._say("Starte Pynth neu ... die Seite lädt gleich von selbst neu.", "restarting")
        try:
            self.before_shutdown()
        except Exception:
            log.exception("Zustand vor dem Neustart nicht gesichert")
        if self.data:
            save_json(self.data / PENDING, {"old": old, "new": new, "tries": 0}, backup=False)
        r = _sudo(RESTART)
        if r.returncode != 0:
            if self.data:
                (self.data / PENDING).unlink(missing_ok=True)
            self._say("Neustart fehlgeschlagen: " + ((r.stderr or r.stdout).strip()[-300:] or str(r.returncode))
                      + ". Das Update ist geladen, wirkt aber erst nach einem Neustart.", "error")

    def _smoke_test(self) -> str:
        """Neuen Stand in einem eigenen Prozess eine kurze Demo rendern lassen.
        Leer = gut, sonst die letzten Zeilen der Fehlermeldung."""
        with tempfile.TemporaryDirectory(prefix="pynth-check-") as tmp:
            cmd = [sys.executable, "-m", "pynth", "--render", str(Path(tmp) / "check.wav")]
            if self.data:
                cmd += ["--data", str(self.data)]
            try:
                r = subprocess.run(cmd, cwd=str(self.repo), capture_output=True, text=True,
                                   timeout=SMOKE_TIMEOUT)
            except subprocess.TimeoutExpired:
                return f"Probelauf nach {SMOKE_TIMEOUT} s abgebrochen"
            except OSError as e:
                return str(e)
            if r.returncode == 0 and (Path(tmp) / "check.wav").exists():
                return ""
            lines = (r.stderr or r.stdout).strip().splitlines()
            return "\n".join(lines[-6:]) or f"Fehler {r.returncode}"

    def _precompile(self):
        """C-Kern und Bytecode bauen, damit der naechste Start schnell ist."""
        try:
            subprocess.run([sys.executable, "-c", "import pynth.fast"], cwd=str(self.repo),
                           capture_output=True, timeout=300)
            subprocess.run([sys.executable, "-m", "compileall", "-q", "pynth"], cwd=str(self.repo),
                           capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            log.info("Vorab-Uebersetzen uebersprungen: %s", e)

    def started(self):
        """Einmal, wenn Pynth spielbereit ist: offenes Update bestaetigen bzw. Rueckweg melden."""
        if not self.data:
            return
        pending, result = self.data / PENDING, self.data / RESULT
        if pending.exists():
            p = load_json(pending) or {}
            pending.unlink(missing_ok=True)
            self.update_log = [f"Update installiert, Pynth läuft (Stand {str(p.get('new', ''))[:8]})"]
            self.update_state = "done"
            log.info("Update: neuer Stand laeuft")
        if result.exists():
            r = load_json(result) or {}
            result.unlink(missing_ok=True)
            old, new = str(r.get("old", ""))[:8], str(r.get("new", ""))[:8]
            if r.get("error"):
                msg = (f"Der neue Stand ({new}) startete nicht, Zurücksetzen fehlgeschlagen. "
                       f"Per SSH: git reset --hard {old}")
            else:
                msg = f"Der neue Stand ({new}) startete nicht. Pynth ist automatisch zurück auf {old}."
            self.update_log, self.update_state = [msg], "error"
            self.rolled_back = True
            log.warning("Update: %s", msg)
