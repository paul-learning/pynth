"""Bluetooth-MIDI (BLE): Geraete suchen, koppeln, verbinden, vergessen (Web-UI, Karte Bluetooth).

Beispiel: Akai LPK25 Wireless (Taste PAIR), Korg microKEY Air, ESP32 mit BLE-MIDI.

BlueZ macht die eigentliche Arbeit: bluetoothd ist auf Raspberry Pi OS mit MIDI gebaut
(--enable-midi). Ist ein BLE-MIDI-Geraet verbunden, legt er einen ALSA-Port an
("LPK25 Wireless:LPK25 Wireless Bluetooth 129:0", midiports.py). Den oeffnet pynth wie ein
USB-Keyboard (midi.py), und clockout.py schickt die Clock auch dorthin. Gekoppelte, vertraute
Geraete verbindet bluetoothd selbst wieder, sobald sie eingeschaltet sind.

Wie pynth mit bluetoothd spricht (beides ohne root, die D-Bus-Regel von BlueZ erlaubt org.bluez):
- Zustand: `busctl --json=short call org.bluez / ...ObjectManager GetManagedObjects`.
- Suchen: `bluetoothctl --timeout N scan on` (die Suche laeuft nur, solange der Aufrufer lebt).
- Koppeln: `bluetoothctl --agent NoInputNoOutput pair` ("Just Works", ohne PIN).
- Vertrauen, Verbinden, Trennen, Vergessen: `busctl call/set-property` auf dem Geraet.
Kann ein Geraet nicht koppeln (manche BLE-MIDI-Geraete speichern nichts), verbindet pynth trotzdem.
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
_ADDR = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")

MSG_NO_ADAPTER = "Kein Bluetooth am Pi gefunden"
MSG_SCAN = "Suche Bluetooth-MIDI-Geräte ..."
MSG_NOT_FOUND = "Gerät nicht gefunden: am Gerät Pairing starten (z.B. PAIR drücken) und neu suchen"
MESSAGES = (MSG_NO_ADAPTER, MSG_SCAN, MSG_NOT_FOUND)


def _val(v):
    """busctl --json: Varianten sind {"type": "s", "data": ...}."""
    return v.get("data") if isinstance(v, dict) and "type" in v else v


def parse_objects(text: str) -> tuple[dict | None, list[dict]]:
    """Ausgabe von GetManagedObjects -> (Adapter, Geraete). Adapter: erster gefundener.

    Geraete: alle mit Namen, dazu namenlose mit MIDI-Dienst. Viele Keyboards (z.B. LPK25 Wireless)
    kuendigen den MIDI-Dienst beim Suchen nicht an, er ist erst nach dem Verbinden sichtbar: darum
    nicht nur nach MIDI filtern, sondern MIDI-Geraete nur nach oben sortieren ("midi")."""
    try:
        objs = json.loads(text)["data"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return None, []
    adapter, devices = None, []
    for path in sorted(objs):
        ifaces = objs[path]
        if ADAPTER in ifaces and adapter is None:
            a = ifaces[ADAPTER]
            adapter = {"path": path, "powered": bool(_val(a.get("Powered"))),
                       "discovering": bool(_val(a.get("Discovering")))}
        d = ifaces.get(DEVICE)
        if not d:
            continue
        uuids = [str(u).lower() for u in _val(d.get("UUIDs")) or []]
        midi = MIDI_UUID in uuids
        name = _val(d.get("Name"))
        if not (midi or name):          # namenlose Funk-Bakens (Uhren, Tracker ...) weglassen
            continue
        addr = str(_val(d.get("Address")) or "")
        devices.append({
            "path": path, "address": addr,
            "name": str(_val(d.get("Alias")) or name or addr), "midi": midi,
            "paired": bool(_val(d.get("Paired"))), "trusted": bool(_val(d.get("Trusted"))),
            "connected": bool(_val(d.get("Connected"))), "rssi": _val(d.get("RSSI")),
        })
    # Verbundene zuerst, dann bekannte, dann MIDI, dann nach Empfang (staerkster zuerst)
    devices.sort(key=lambda d: (not d["connected"], not (d["paired"] or d["trusted"]), not d["midi"],
                                -(d["rssi"] if isinstance(d["rssi"], int) else -999), d["name"]))
    return adapter, devices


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

    def _objects(self):
        if not shutil.which("busctl"):
            return None, []
        try:
            r = self._run(["busctl", "--json=short", "call", SERVICE, "/",
                           "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"], timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None, []
        return parse_objects(r.stdout) if r.returncode == 0 else (None, [])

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
        """Koppeln (falls moeglich), vertrauen (damit es sich selbst wieder verbindet), verbinden."""
        adapter, dev = self._device(address)

        def work():
            err = self._power_on(adapter)
            if err:
                return err
            if dev is None:
                return {"ok": False, "msg": MSG_NOT_FOUND}
            if not dev["paired"]:
                r = self._run(["bluetoothctl", "--agent", "NoInputNoOutput", "--timeout", "30",
                               "pair", dev["address"]], timeout=40)
                if r.returncode != 0:      # manche BLE-MIDI-Geraete koppeln nicht: trotzdem verbinden
                    log.info("Bluetooth: Koppeln von %s ging nicht (%s), verbinde ohne", dev["name"], last_line(r))
            if not dev["trusted"]:
                self._set(dev["path"], DEVICE, "Trusted", "b", "true")
            r = self._call(dev["path"], DEVICE, "Connect")
            if r.returncode != 0:
                return {"ok": False, "msg": Msg("Verbinden mit {name} fehlgeschlagen: {err}",
                                                name=dev["name"], err=last_line(r))}
            return {"ok": True, "msg": Msg("Verbunden mit {name}", name=dev["name"])}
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
