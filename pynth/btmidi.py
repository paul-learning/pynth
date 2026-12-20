"""Bluetooth-MIDI (BLE): Geraete suchen, koppeln, verbinden, vergessen (Web-UI, Karte Bluetooth).

Beispiel: Akai LPK25 Wireless (Taste PAIR), Korg microKEY Air, ESP32 mit BLE-MIDI.

BlueZ macht die eigentliche Arbeit: bluetoothd ist auf Raspberry Pi OS mit MIDI gebaut
(--enable-midi). Ist ein BLE-MIDI-Geraet verbunden, legt er einen ALSA-Port an
("LPK25 Wireless:LPK25 Wireless Bluetooth 129:0", midiports.py). Den oeffnet pynth wie ein
USB-Keyboard (midi.py), und clockout.py schickt die Clock auch dorthin. Gekoppelte, vertraute
Geraete verbindet bluetoothd selbst wieder, sobald sie eingeschaltet sind.

Wie pynth mit bluetoothd spricht (beides ohne root, die D-Bus-Regel von BlueZ erlaubt org.bluez):
- Zustand: `busctl --list tree org.bluez`, dann `busctl --json=short get-property` je Objekt.
- Suchen: `bluetoothctl --timeout N scan on` (die Suche laeuft nur, solange der Aufrufer lebt).
- Verbinden: vertrauen (Trusted), dann `Connect`, waehrenddessen sucht `bluetoothctl scan on` weiter.
  Nicht koppeln: das LPK25 Wireless kann es nicht (am Pi getestet), und der Versuch kostete so viel
  Zeit, dass es danach nicht mehr sendete. BLE-MIDI braucht keine Kopplung.
- Vertrauen, Verbinden, Trennen, Vergessen: `busctl call/set-property` auf dem Geraet.
Wiederverbinden nach dem Einschalten macht bluetoothd selbst: vertraute Geraete mit MIDI-Dienst
verbindet er, sobald sie senden (am Pi gesehen).
Einrichten (Funk an, kurzes Verbindungsintervall fuer wenig Latenz): deploy/install-bluetooth.sh.

Threads: HTTP ruft status()/Aktionen auf, Aktionen laufen im Thread "bluetooth" (wie wifi.py),
`_lock` schuetzt nur `busy`.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import time

from .i18n import Msg
from .system import install_cmd

log = logging.getLogger("pynth.btmidi")

MIDI_UUID = "03b80e5a-ede8-4b33-a751-6ce34ec4c700"     # BLE-MIDI-Dienst (MIDI Association)
SERVICE = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
MAIN_CONF = "/etc/bluetooth/main.conf"
CONF_MARK = "# pynth: BLE-MIDI"                         # steht drin, wenn install-bluetooth.sh lief
SCAN_SECONDS = 10
CONNECT_SECONDS = 40       # so lange versucht Verbinden es (Pairing-Modus des Geraets laeuft solange)
_ADDR = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")

MSG_NO_ADAPTER = "Kein Bluetooth am Pi gefunden"
MSG_SCAN = "Suche Bluetooth-MIDI-Geräte ..."
MSG_NOT_FOUND = "Gerät nicht gefunden: am Gerät Pairing starten (z.B. PAIR drücken) und neu suchen"
MESSAGES = (MSG_NO_ADAPTER, MSG_SCAN, MSG_NOT_FOUND)


def _val(v):
    """busctl --json: Varianten sind {"type": "s", "data": ...}."""
    return v.get("data") if isinstance(v, dict) and "type" in v else v


ADAPTER_PROPS = ("Powered", "Discovering")
DEVICE_PROPS = ("Address", "Alias", "Paired", "Trusted", "Connected", "UUIDs")
_ADAPTER_PATH = re.compile(r"^/org/bluez/hci\d+$")
_DEVICE_PATH = re.compile(r"^(/org/bluez/hci\d+)/dev_[0-9A-Fa-f]{2}(_[0-9A-Fa-f]{2}){5}$")


def parse_props(text: str, names) -> dict | None:
    """`busctl --json=short get-property ... A B C`: eine JSON-Zeile je Eigenschaft, in dieser Reihenfolge.
    None, wenn eine fehlt oder kaputt ist."""
    vals = []
    for line in text.splitlines():
        if line.strip():
            try:
                vals.append(_val(json.loads(line)))
            except ValueError:
                return None
    return dict(zip(names, vals)) if len(vals) == len(names) else None


def device_entry(path: str, p: dict) -> dict | None:
    """Ein Geraet fuer die Liste, oder None fuer namenlose Funk-Baken (Uhren, Tracker ...).

    Nicht nur nach MIDI filtern: viele Keyboards (z.B. LPK25 Wireless) zeigen den MIDI-Dienst erst
    nach dem Verbinden. MIDI-Geraete kommen nur nach oben ("midi"). Ohne Namen ist Alias die
    Adresse mit "-" statt ":"."""
    uuids = [str(u).lower() for u in p.get("UUIDs") or []]
    midi = MIDI_UUID in uuids
    addr = str(p.get("Address") or "")
    alias = str(p.get("Alias") or "")
    named = bool(alias) and alias.replace("-", ":").upper() != addr.upper()
    if not (midi or named):
        return None
    return {"path": path, "address": addr, "name": alias if named else addr, "midi": midi,
            "paired": bool(p.get("Paired")), "trusted": bool(p.get("Trusted")),
            "connected": bool(p.get("Connected"))}


def sort_devices(devices: list[dict]) -> list[dict]:
    """Verbundene zuerst, dann bekannte, dann MIDI, dann nach Name."""
    return sorted(devices, key=lambda d: (not d["connected"], not (d["paired"] or d["trusted"]),
                                          not d["midi"], d["name"].lower()))


def last_line(r) -> str:
    """Letzte sinnvolle Zeile einer Ausgabe (Fehlertext von busctl/bluetoothctl)."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", (r.stderr or "") + "\n" + (r.stdout or ""))
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1][:200] if lines else ""


def conf_ready(path: str = MAIN_CONF) -> bool:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return CONF_MARK in f.read()
    except OSError:
        return False


class Bluetooth:
    def __init__(self, on_change=None, repo=None, conf: str = MAIN_CONF):
        self.on_change = on_change or (lambda status: None)
        self.setup_cmd = install_cmd(repo, "install-bluetooth.sh")
        self.conf = conf
        self.busy = None          # Text, solange eine Aktion laeuft
        self.last = None          # {"ok": bool, "msg": str|Msg}
        self._lock = threading.Lock()

    # ------------------------------ Befehle ---------------------------------
    def _run(self, args, timeout=40):
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)

    def _start(self, args):
        """Befehl im Hintergrund (Suche waehrend des Verbindens); None, wenn er nicht startet."""
        try:
            return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return None

    _clock = staticmethod(time.monotonic)
    _sleep = staticmethod(time.sleep)

    def _connected(self, path) -> bool:
        p = self._props(path, DEVICE, ("Connected",))
        return bool(p and p["Connected"])

    def _props(self, path, iface, names):
        r = self._run(["busctl", "--json=short", "get-property", SERVICE, path, iface, *names], timeout=5)
        return parse_props(r.stdout, names) if r.returncode == 0 else None

    def _objects(self):
        """(Adapter, Geraete). Nicht GetManagedObjects mit --json: busctl scheitert daran, sobald ein
        Geraet ManufacturerData (a{qv}, Zahl als Schluessel) hat ("Failed to create new json object"),
        z.B. das LPK25. Darum Pfade per `tree` und je Objekt nur die Eigenschaften, die wir brauchen."""
        if not shutil.which("busctl"):
            return None, []
        try:
            r = self._run(["busctl", "--list", "tree", SERVICE], timeout=5)
            if r.returncode != 0:
                return None, []
            paths = sorted(r.stdout.split())
            adapter = None
            for path in paths:
                if _ADAPTER_PATH.match(path):
                    p = self._props(path, ADAPTER, ADAPTER_PROPS)
                    if p is not None:
                        adapter = {"path": path, "powered": bool(p["Powered"]),
                                   "discovering": bool(p["Discovering"])}
                        break
            if adapter is None:
                return None, []
            devices = []
            for path in paths:
                m = _DEVICE_PATH.match(path)
                if m and m[1] == adapter["path"]:
                    p = self._props(path, DEVICE, DEVICE_PROPS)
                    entry = device_entry(path, p) if p else None
                    if entry:
                        devices.append(entry)
        except (OSError, subprocess.SubprocessError):
            return None, []
        return adapter, sort_devices(devices)

    def _call(self, path, iface, method, *args, timeout=35):
        return self._run(["busctl", f"--timeout={timeout}s", "call", SERVICE, path, iface, method, *args],
                         timeout=timeout + 5)

    def _set(self, path, iface, prop, sig, value):
        return self._run(["busctl", "set-property", SERVICE, path, iface, prop, sig, value], timeout=10)

    # ------------------------------ Zustand ---------------------------------
    def status(self) -> dict:
        adapter, devices = self._objects()
        return {"available": adapter is not None, "powered": bool(adapter and adapter["powered"]),
                "setup": conf_ready(self.conf), "setup_cmd": self.setup_cmd,
                "busy": self.busy, "last": self.last,
                "devices": [{k: v for k, v in d.items() if k != "path"} for d in devices]}

    def _device(self, address):
        address = str(address or "").upper()
        if not _ADDR.match(address):
            raise ValueError("ungueltige Adresse")
        adapter, devices = self._objects()
        if adapter is None:
            raise ValueError(MSG_NO_ADAPTER)
        for d in devices:
            if d["address"].upper() == address:
                return adapter, d
        return adapter, None

    # ----------------------------- Aktionen ---------------------------------
    def _background(self, label, work):
        with self._lock:
            if self.busy:
                return False
            self.busy = label
        self.on_change(self.status())

        def run():
            try:
                self.last = work()
            except Exception as e:      # busy darf nie haengen bleiben (Knopf waere sonst aus)
                log.exception("Bluetooth-Aktion fehlgeschlagen")
                self.last = {"ok": False, "msg": str(e)}
            finally:
                self.busy = None
            log.info("Bluetooth: %s", self.last["msg"])
            self.on_change(self.status())
        threading.Thread(target=run, name="bluetooth", daemon=True).start()
        return True

    def _power_on(self, adapter) -> dict | None:
        """Fehler-Ergebnis oder None, wenn der Adapter (jetzt) an ist."""
        if adapter is None:
            return {"ok": False, "msg": MSG_NO_ADAPTER}
        if not adapter["powered"]:
            r = self._set(adapter["path"], ADAPTER, "Powered", "b", "true")
            if r.returncode != 0:
                return {"ok": False, "msg": Msg("Bluetooth lässt sich nicht einschalten: {err}", err=last_line(r))}
        return None

    def scan(self) -> bool:
        def work():
            adapter, _ = self._objects()
            err = self._power_on(adapter)
            if err:
                return err
            r = self._run(["bluetoothctl", "--timeout", str(SCAN_SECONDS), "scan", "on"],
                          timeout=SCAN_SECONDS + 10)
            _, devices = self._objects()
            if r.returncode != 0 and not devices:
                return {"ok": False, "msg": last_line(r) or MSG_SCAN}
            return {"ok": True, "msg": Msg("{n} Bluetooth-Gerät(e) gefunden", n=len(devices))}
        return self._background(MSG_SCAN, work)

    def connect(self, address) -> bool:
        """Vertrauen (damit es sich selbst wieder verbindet) und verbinden, bis CONNECT_SECONDS."""
        adapter, dev = self._device(address)

        def work():
            err = self._power_on(adapter)
            if err:
                return err
            if dev is None:
                return {"ok": False, "msg": MSG_NOT_FOUND}
            if not dev["trusted"]:         # bluetoothd verbindet es dann auch selbst, sobald es sendet
                self._set(dev["path"], DEVICE, "Trusted", "b", "true")
            # Weitersuchen, solange wir verbinden: sonst vergisst bluetoothd das Geraet oder findet es nicht
            scan = self._start(["bluetoothctl", "--timeout", str(CONNECT_SECONDS), "scan", "on"])
            try:
                deadline, err = self._clock() + CONNECT_SECONDS, ""
                while True:
                    r = self._call(dev["path"], DEVICE, "Connect", timeout=15)
                    if r.returncode == 0 or self._connected(dev["path"]):
                        return {"ok": True, "msg": Msg("Verbunden mit {name}", name=dev["name"])}
                    err = last_line(r) or err
                    if self._clock() >= deadline:
                        return {"ok": False, "msg": Msg("Verbinden mit {name} fehlgeschlagen: {err}",
                                                        name=dev["name"], err=err)}
                    self._sleep(1)
            finally:
                if scan is not None:
                    scan.terminate()
        return self._background(Msg("Verbinde mit {name} ...", name=dev["name"] if dev else address), work)

    def disconnect(self, address) -> bool:
        _, dev = self._device(address)

        def work():
            if dev is None:
                return {"ok": False, "msg": MSG_NOT_FOUND}
            r = self._call(dev["path"], DEVICE, "Disconnect", timeout=10)
            if r.returncode != 0:
                return {"ok": False, "msg": last_line(r)}
            return {"ok": True, "msg": Msg("{name} getrennt", name=dev["name"])}
        return self._background(Msg("Trenne {name} ...", name=dev["name"] if dev else address), work)

    def forget(self, address) -> bool:
        """Kopplung loeschen: verbindet sich nicht mehr von selbst (z.B. Leihgabe zurueck)."""
        adapter, dev = self._device(address)

        def work():
            if dev is None:
                return {"ok": False, "msg": MSG_NOT_FOUND}
            r = self._call(adapter["path"], ADAPTER, "RemoveDevice", "o", dev["path"], timeout=10)
            if r.returncode != 0:
                return {"ok": False, "msg": last_line(r)}
            return {"ok": True, "msg": Msg("{name} vergessen", name=dev["name"])}
        return self._background(Msg("Vergesse {name} ...", name=dev["name"] if dev else address), work)
