"""Pynth aus der Web-UI aktualisieren: git pull, Probelauf, Neustart, Rueckweg (#62).

Das Update braucht kein root: das Repo gehoert dem User pynth. Nur der Neustart des Dienstes
laeuft per sudo (system.RESTART, deploy/pynth-system.sudoers). Weil die Web-UI keine
Anmeldung hat, ist es durch eine kurze PIN geschuetzt (nicht das System-Passwort, das wuerde
unverschluesselt uebers WLAN gehen). Gesetzt wird sie am Pi mit `python -m pynth --set-pin`,
gespeichert nur als Hash in pin.json. Nach 5 Fehlversuchen ist 5 Minuten Pause.

Neue Python-Pakete: hat sich requirements.txt seit der letzten Installation geaendert, laeuft
vor dem Probelauf pip install -r requirements.txt in der venv von pynth; klappt das nicht, geht
das Repo ohne Neustart zurueck.

Rueckweg: vor dem Neustart rendert der neue Stand einmal zur Probe (--render), sonst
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
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import events, gitutil, system
from .i18n import Msg, lines
from .storage import load_json, save_json
from .system import Busy, install_cmd

log = logging.getLogger("pynth.update")

BRANCH = "main"
PIN_ITER = 100_000
MAX_FAILS, LOCK_S = 5, 300
GUARD = Path("/usr/local/lib/pynth/update_guard.py")   # von deploy/install-system.sh
PENDING, RESULT = "update-pending.json", "update-result.json"   # wie in deploy/update_guard.py
SMOKE_TIMEOUT = 180
PIP_TIMEOUT = 900           # Pakete ohne fertiges Rad baut der Pi selbst, das dauert
REQ_STAMP = "requirements-installed.json"   # Hash der zuletzt installierten requirements.txt (Nutzerdaten)


def _hash(pin: str, salt: bytes, iterations: int = PIN_ITER) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, iterations).hex()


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


class Updater:
    def __init__(self, broadcast, before_shutdown=None, repo: Path | None = None, pin_file: Path | None = None,
                 data: Path | None = None, busy: Busy | None = None):
        """broadcast(event, data): Live-Meldung an alle Browser.
        before_shutdown(): Zustand sichern, Noten aus (vor dem Neustart).
        repo: Git-Checkout von Pynth, pin_file: pin.json (PIN-Hash),
        data: Nutzerdaten-Ordner (update-pending.json, Standard: Ordner von pin_file),
        busy: mit System geteilt (kein Update waehrend des Ausschaltens und umgekehrt)."""
        self.broadcast = broadcast
        self.before_shutdown = before_shutdown or (lambda: None)
        self.repo = Path(repo) if repo else None
        self.pin_file = Path(pin_file) if pin_file else None
        self.data = Path(data) if data else (self.pin_file.parent if self.pin_file else None)
        self.busy = busy or Busy()
        self.setup_cmd = install_cmd(self.repo, "install-system.sh")
        self._fails = 0
        self._locked_until = 0.0
        self.update_log: list[str] = []
        self.update_state = ""
        self._version: dict | None = None
        self.rolled_back = False

    def status(self) -> dict:
        return {"update_setup": self._update_ready(), "update_log": self.update_log,
                "update_state": self.update_state, "version": self.version()}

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

    def _pin(self) -> dict | None:
        d = load_json(self.pin_file) if self.pin_file and self.pin_file.exists() else None
        return d if isinstance(d, dict) and d.get("hash") and d.get("salt") else None

    def _update_ready(self) -> dict:
        """Was fehlt noch fuers Update? (fuer den Hinweis in der Web-UI)"""
        return {"pin": self._pin() is not None, "restart": system.allowed("restart"),
                "git": bool(self.repo and (self.repo / ".git").exists()), "rollback": GUARD.exists()}

    def check_pin(self, pin) -> Msg | str | None:
        """None = PIN stimmt, sonst Fehlermeldung."""
        now = time.monotonic()
        if now < self._locked_until:
            return Msg("Zu viele Fehlversuche, bitte {n} s warten", n=int(self._locked_until - now) + 1)
        stored = self._pin()
        if stored is None:
            return Msg("Keine PIN gesetzt. Einmal am Pi ausführen: {cmd}", cmd=self.setup_cmd)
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
            return Msg("Falsche PIN. Zu viele Fehlversuche, Update für {n} Minuten gesperrt", n=LOCK_S // 60)
        return "Falsche PIN"

    def update(self, pin) -> dict:
        """PIN pruefen, dann im Hintergrund: git pull, C-Kern vorab uebersetzen, Pynth neu starten.
        Fortschritt kommt als Live-Meldung "update" an alle Browser."""
        if not (self.repo and (self.repo / ".git").exists()):
            return {"ok": False, "error": "Kein Git-Checkout gefunden"}
        err = self.check_pin(pin)
        if err:
            return {"ok": False, "error": err}
        if not system.allowed("restart"):
            return {"ok": False, "error": Msg("Neustart nicht eingerichtet. Einmal am Pi ausführen: {cmd}",
                                              cmd=self.setup_cmd)}
        err = self.busy.take("update")
        if err:
            return {"ok": False, "error": err}
        self.update_log, self.update_state = [], ""
        threading.Thread(target=self._update_worker, name="update", daemon=True).start()
        return {"ok": True}

    def _say(self, msg, state: str = "running"):
        log.info("Update: %s", msg)
        self.update_log.append(msg)
        self.update_state = state
        self.broadcast(events.UPDATE, {"state": state, "msg": msg, "log": self.update_log})

    def _git(self, *args, timeout=30) -> subprocess.CompletedProcess:
        return gitutil.run(self.repo, *args, timeout=timeout)

    def _update_worker(self):
        try:
            self._do_update()
        except Exception as e:                  # nie mit busy haengen bleiben
            log.exception("Update fehlgeschlagen")
            self._say(Msg("Fehler: {e}", e=str(e)), "error")
        finally:
            self.busy.release()

    def _do_update(self):
        branch = self._git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch != BRANCH:
            return self._say(Msg("Der Pi ist auf Branch „{branch}“, nicht „{main}“. Bitte per SSH wechseln.",
                                 branch=branch, main=BRANCH), "error")
        old = self._git("rev-parse", "HEAD").stdout.strip()
        self._say("Hole Änderungen von GitHub ...")
        try:
            r = self._git("pull", "--ff-only", "origin", BRANCH, timeout=120)
        except subprocess.TimeoutExpired:
            return self._say("Keine Antwort von GitHub (Internet?). Nichts geändert.", "error")
        if r.returncode != 0:
            msg = (r.stderr or r.stdout).strip().splitlines()
            return self._say(lines(Msg("git pull fehlgeschlagen, nichts neu gestartet:"), "\n".join(msg[-6:])), "error")
        new = self._git("rev-parse", "HEAD").stdout.strip()
        if new == old:
            return self._say("Schon aktuell, kein Neustart nötig.", "done")
        commits = self._git("log", "--oneline", "--no-decorate", f"{old}..{new}").stdout.strip().splitlines()
        self._say(lines(Msg("{n} neue Änderung(en):", n=len(commits)),
                        "\n".join(commits[:15]) + ("\n..." if len(commits) > 15 else "")))
        changed = set(self._git("diff", "--name-only", old, new).stdout.split())
        notes = []
        if changed & {"deploy/pynth.service", "deploy/pynth-system.sudoers", "deploy/update_guard.py",
                      "deploy/pynth-poweroff.sh"}:
            notes.append(Msg("Dienst-Datei/sudo-Regel geändert: per SSH {cmd} ausführen.", cmd=self.setup_cmd))
        if any(f.startswith("deploy/pynth-wifi") or f == "deploy/install-wifi.sh" for f in changed):
            notes.append(Msg("WLAN-Skript geändert: per SSH {cmd}", cmd=install_cmd(self.repo, "install-wifi.sh")))
        for n in notes:
            self._say(Msg("Hinweis: {note}", note=n))
        # Neue Pakete (requirements.txt) vor dem Probelauf, damit er sie schon mitprueft
        req = self._requirements_pending()
        if req:
            self._say("Installiere Python-Pakete (requirements.txt) ...")
            err = self._pip_install()
            if err:
                return self._back(old, Msg("Python-Pakete ließen sich nicht installieren."), err)
            self._mark_requirements(req)
        # Probelauf im neuen Stand: baut dabei auch den C-Kern, dann startet Pynth gleich schnell
        self._say("Übersetze den C-Kern ..." if "pynth/_kernel.c" in changed else "Teste den neuen Stand ...")
        err = self._smoke_test()
        if err:
            return self._back(old, Msg("Der neue Stand startet nicht."), err)
        self._precompile()
        if not GUARD.exists():
            self._say(Msg("Hinweis: {note}", note=Msg(
                "Ohne Rückweg, falls der neue Stand nach dem Neustart nicht läuft. Einrichten per SSH: {cmd}",
                cmd=self.setup_cmd)))
        self._say("Starte Pynth neu ... die Seite lädt gleich von selbst neu.", "restarting")
        try:
            self.before_shutdown()
        except Exception:
            log.exception("Zustand vor dem Neustart nicht gesichert")
        if self.data:
            save_json(self.data / PENDING, {"old": old, "new": new, "tries": 0}, backup=False)
        r = system._sudo(system.RESTART)
        if r.returncode < 0:
            # Von einem Signal beendet (-15): systemd stoppt beim Neustart den ganzen Dienst, auch
            # das sudo dieses Aufrufs. Der Neustart laeuft also, PENDING muss fuer den Waechter bleiben.
            return
        if r.returncode != 0:
            if self.data:
                (self.data / PENDING).unlink(missing_ok=True)
            self._say(Msg("Neustart fehlgeschlagen: {e}. Das Update ist geladen, wirkt aber erst nach einem Neustart.",
                          e=(r.stderr or r.stdout).strip()[-300:] or str(r.returncode)), "error")

    def _back(self, old: str, why, err):
        """Vor dem Neustart gescheitert: Repo zurueck auf old, Pynth laeuft unveraendert weiter."""
        if self._git("reset", "--hard", old).returncode == 0:
            self._precompile()                  # C-Kern des alten Stands (meist noch im Cache)
            head = Msg("{why} Zurück auf den alten Stand, Pynth läuft weiter wie vorher.", why=why)
        else:
            head = Msg("{why} Zurücksetzen fehlgeschlagen. Per SSH: git reset --hard {old}", why=why, old=old[:12])
        return self._say(lines(head, err), "error")

    # ----------------------------- Python-Pakete -----------------------------
    def _requirements_pending(self) -> str | None:
        """Hash von requirements.txt, wenn sie seit der letzten erfolgreichen Installation (REQ_STAMP)
        anders ist, sonst None. Ohne Stempel (z.B. von Hand installiert) einmal installieren:
        pip laesst Vorhandenes stehen, das kostet nur ein paar Sekunden."""
        req = self.repo / "requirements.txt"
        if not self.data or not req.exists():
            return None
        h = hashlib.sha256(req.read_bytes()).hexdigest()[:16]
        stamp = load_json(self.data / REQ_STAMP)
        return None if isinstance(stamp, dict) and stamp.get("hash") == h else h

    def _mark_requirements(self, h: str):
        save_json(self.data / REQ_STAMP, {"hash": h, "time": time.time()}, backup=False)

    def _pip_install(self):
        """pip install -r requirements.txt in die laufende Umgebung (venv von pynth, kein root).
        Standard-Strategie "only-if-needed": schon passende Pakete bleiben, wie sie sind. So laeuft
        auch der alte Stand nach einem Rueckweg weiter (er braucht die neuen Pakete nur nicht).
        Leer = gut, sonst die letzten Zeilen der Fehlermeldung."""
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "-q",
               "-r", str(self.repo / "requirements.txt")]
        try:
            r = subprocess.run(cmd, cwd=str(self.repo), capture_output=True, text=True, timeout=PIP_TIMEOUT)
        except subprocess.TimeoutExpired:
            return Msg("pip nach {n} s abgebrochen (Internet?)", n=PIP_TIMEOUT)
        except OSError as e:
            return str(e)
        if r.returncode == 0:
            return ""
        out = (r.stderr or r.stdout).strip().splitlines()
        return "\n".join(out[-6:]) or Msg("Fehler {code}", code=r.returncode)

    def _smoke_test(self):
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
                return Msg("Probelauf nach {n} s abgebrochen", n=SMOKE_TIMEOUT)
            except OSError as e:
                return str(e)
            if r.returncode == 0 and (Path(tmp) / "check.wav").exists():
                return ""
            out = (r.stderr or r.stdout).strip().splitlines()
            return "\n".join(out[-6:]) or Msg("Fehler {code}", code=r.returncode)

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
            self.update_log = [Msg("Update installiert, Pynth läuft (Stand {rev})", rev=str(p.get("new", ""))[:8])]
            self.update_state = "done"
            log.info("Update: neuer Stand laeuft")
        if result.exists():
            r = load_json(result) or {}
            result.unlink(missing_ok=True)
            old, new = str(r.get("old", ""))[:8], str(r.get("new", ""))[:8]
            if r.get("error"):
                msg = Msg("Der neue Stand ({new}) startete nicht, Zurücksetzen fehlgeschlagen. "
                          "Per SSH: git reset --hard {old}", new=new, old=old)
            else:
                msg = Msg("Der neue Stand ({new}) startete nicht. Pynth ist automatisch zurück auf {old}.",
                          new=new, old=old)
            self.update_log, self.update_state = [msg], "error"
            self.rolled_back = True
            log.warning("Update: %s", msg)
