"""Mini-Webserver nur mit der Python-Standardbibliothek (keine Extra-Pakete).

GET  /                 -> Web-UI
GET  /manifest.webmanifest, /icon-192.png, ...  -> Web-App-Manifest + Icons (Home-Bildschirm)
GET  /app.css, /js/*.js -> Code der Web-UI (feste Liste UI_FILES)
GET  /js/texts.js      -> Uebersetzungen aus pynth/i18n.py
GET  /api/state        -> Schema, Werte, Presets, MIDI-Status
GET  /api/events       -> Server-Sent Events (Live-Updates, z.B. wenn ein MIDI-Knopf dreht)
POST /api/param        {"id": "filter.cutoff", "value": 1200}  oder  {"id":..., "norm": 0.5}
POST /api/note         {"note": 60, "velocity": 100, "on": true}
POST /api/preset/load  {"name": "Warm Pad"}
POST /api/preset/save  {"name": "Mein Sound", "overwrite": false}   vorhanden -> {"ok": false, "exists": name}
POST /api/preset/rename{"from": "Alt", "to": "Neu", "overwrite": false}   wie save
POST /api/preset/delete{"name": "Mein Sound"}
POST /api/midi/learn   {"id": "filter.cutoff"}   (id null = abbrechen)
POST /api/midi/unmap   {"id": "filter.cutoff"}
POST /api/panic
POST /api/range        {"id": "looper.bpm", "min": 60, "max": 180}   Reglerbereich (nur wo erlaubt)
POST /api/looper       {"cmd": "record"}                   record | stop | play | clear
POST /api/ctrl/bank    {"bank": 0}                         aktive Knob-Bank (0-3)
POST /api/ctrl/learn   {"slot": "knob", "index": 0, "wizard": true}   (slot null = abbrechen)
POST /api/ctrl/clear   {"slot": "pad", "index": 2}
POST /api/ctrl/assign  {"bank": 1, "knob": 7, "id": "lfo.rate"}   (id null = leer)
POST /api/ctrl/bankname{"bank": 1, "name": "Filter"}   (leer = kein Name)
POST /api/ctrl/modwheel{"id": "lfo.depth"}
POST /api/ctrl/takeover{"mode": "jump"}                    "jump" oder "pickup" (Soft-Takeover)
GET  /api/wifi        WLAN-Status (Modus client/hotspot, Verbindung, IP)
POST /api/wifi/scan                                       WLANs suchen
POST /api/wifi/connect{"ssid": "MeinWLAN", "password": "..."}  verbindet im Hintergrund
POST /api/wifi/hotspot                                    Hotspot jetzt starten
POST /api/wifi/known                                      Hotspot aus, bekanntes WLAN suchen (sonst Hotspot wieder an)
POST /api/wifi/rescan                                     WLAN-Liste neu (im Hotspot ca. 20 s weg)
GET  /api/wifi/hotspot                                    Hotspot-Name und -Passwort (#67)
POST /api/wifi/hotspot/password  {"password": "..."}      Hotspot-Passwort aendern (Hotspot startet neu)
GET  /api/bluetooth   Bluetooth-MIDI: Funk an?, gefundene/gekoppelte Geraete (btmidi.py)
POST /api/bluetooth/scan                                  BLE-MIDI-Geraete suchen (~10 s, Ergebnis per SSE "bluetooth")
POST /api/bluetooth/connect {"address": "AA:BB:CC:DD:EE:FF"}  koppeln + verbinden (merkt sich das Geraet)
POST /api/bluetooth/disconnect | /api/bluetooth/forget {"address": ...}  trennen | Kopplung loeschen
GET  /api/diag        Diagnose: CPU, Audio-Last, Python-Verzoegerung, Temperatur (siehe diag.py)
GET  /api/system      {"setup": true, "busy": null, ...}  Ausschalten/Neustart/Update eingerichtet? (system.py, update.py)
POST /api/system/poweroff                                 Zustand sichern, Pi ausschalten
POST /api/system/reboot                                   Zustand sichern, Pi neu starten
POST /api/system/update {"pin": "1234"}                  git pull + Pynth neu starten (Fortschritt per SSE "update")
GET  /api/audio          Audio-Ausgang: Wahl, aktuelles Geraet, Liste (audiodev.py)
POST /api/audio/select {"device": "Scarlett 4i4 USB: Audio"}   "auto" = externe Karte bevorzugen
POST /api/audio/rescan                                       Soundkarten neu suchen (kurz still)
POST /api/audio/monitor {"inputs": [0, 1]}                    Eingaenge 1+2 der Karte mithoeren
GET  /api/rec            Aufnahme: laeuft?, Sitzungen, freier Platz (recorder.py)
POST /api/rec/start | /api/rec/stop                           Mehrspur-Aufnahme an/aus
POST /api/rec/delete {"name": "2026-12-03_15-30-00"}          Sitzung loeschen (Platz frei machen)
POST /api/midiout {"port": "all"}                             MIDI-Clock senden an: alle Ausgaenge oder einen (clockout.py)
GET  /rec/<sitzung>.zip, /rec/<sitzung>/<datei>.wav            Download (ZIP ohne Kompression)

Schutz gegen fremde Webseiten (die Web-UI hat keine Anmeldung):
- Jede Anfrage muss an einen bekannten Namen gehen (Host-Kopfzeile, siehe host_allowed):
  IP-Adressen, localhost, pynth.local, pynth.home und <rechnername>.<lan-endung>.
  Weitere Namen: --allow-host. Das verhindert DNS-Rebinding (fremde Seite unter eigenem Namen).
- POST nur mit Content-Type application/json. Eine fremde Seite kann JSON nur mit
  CORS-Vorabfrage schicken, und die beantwortet der Server nicht.
- POST mit Origin-Kopfzeile nur von einem erlaubten Namen.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import queue
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import events, i18n
from .looper import COMMANDS as LOOPER_COMMANDS
from .params import GROUP_LABELS

log = logging.getLogger("pynth.web")

# Weitere Dateien aus web/ (feste Liste, keine beliebigen Pfade)
STATIC = {
    "/manifest.webmanifest": "application/manifest+json",
    "/icon-192.png": "image/png",
    "/icon-512.png": "image/png",
    "/apple-touch-icon.png": "image/png",
    "/wach.mp4": "video/mp4",      # stilles Video, haelt das Display an (live.js, ohne HTTPS)
}
# Code der Web-UI (feste Liste, Reihenfolge wie in index.html). Ohne Cache, wie index.html:
# nach einem Update soll der Browser sofort den neuen Stand laden.
UI_FILES = {"/app.css": "text/css; charset=utf-8"} | {
    f"/js/{n}.js": "text/javascript; charset=utf-8"
    for n in ("core", "ctrl", "looper", "live", "main", "wifi", "bt", "system", "rec")}
# Uebersetzungen (#40): aus pynth/i18n.py erzeugt, in index.html vor core.js
TEXTS_JS = "/js/texts.js"


# Namen, unter denen die Web-UI erreichbar ist (zusaetzlich: jede IP-Adresse, --allow-host)
KNOWN_HOSTS = {"localhost", "pynth.local", "pynth.home"}
LAN_SUFFIXES = ("", ".local", ".home", ".lan", ".fritz.box", ".localdomain", ".home.arpa")


def default_hosts() -> set[str]:
    """Bekannte Namen plus Rechnername mit ueblichen Heimnetz-Endungen (z.B. pynth.fritz.box)."""
    names = set(KNOWN_HOSTS)
    try:
        h = socket.gethostname().split(".")[0].lower()
    except OSError:
        h = ""
    for base in {"pynth", h} - {""}:
        names.update(base + suf for suf in LAN_SUFFIXES)
    return names


def _hostname(value: str | None) -> str | None:
    """'pynth.local:8080' -> 'pynth.local', '[::1]:8080' -> '::1'. None bei Unsinn."""
    if not value:
        return None
    try:
        h = urlsplit("//" + value.strip()).hostname
    except ValueError:
        return None
    return h.rstrip(".").lower() if h else None


def host_allowed(value: str | None, allowed: set[str]) -> bool:
    """Host- bzw. Origin-Name erlaubt? IP-Adressen immer (DNS-Rebinding braucht einen Namen)."""
    h = _hostname(value)
    if not h:
        return False
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return h in allowed


class App:
    """Was die HTTP-Handler brauchen. Gebaut und verdrahtet in app.py (build_web)."""

    def __init__(self, params, engine, presets, midi, web_dir: Path, audio_info: dict, controller,
                 wifi, system, updater, diag, allow_hosts=(), audio=None, recorder=None,
                 encoders=None, clock_out=None, bluetooth=None, battery=None):
        self.params, self.engine, self.presets, self.midi = params, engine, presets, midi
        self.allowed_hosts = default_hosts() | {h.lower() for h in allow_hosts}
        self.controller = controller
        self.web_dir = Path(web_dir)
        self.audio_info = audio_info
        self.wifi, self.system, self.updater, self.diag = wifi, system, updater, diag
        self.audio = audio                     # AudioOut (audiodev.py) oder None (--no-audio)
        self.recorder = recorder               # Recorder (recorder.py) oder None
        self.encoders = encoders               # EncoderPoller (encoders.py) oder None
        self.clock_out = clock_out             # ClockOut (clockout.py) oder None (--no-midi)
        self.bluetooth = bluetooth             # Bluetooth (btmidi.py) oder None
        self.battery = battery                 # BatteryMonitor (battery.py) oder None

    def state(self) -> dict:
        return {
            "schema": self.params.schema(),
            "groups": GROUP_LABELS,
            "values": self.params.values,
            "preset": self.params.preset_name,
            "presets": self.presets.list(),
            "midi": self.midi.info() if self.midi else None,
            "controller": self.controller.info() if self.controller else None,
            "status": self.status(),
            "looper": self.engine.looper.info(),
            "encoders": self.encoders.view() if self.encoders else None,
            "battery": self.battery.info() if self.battery else None,
            "midiout": self.clock_out.info() if self.clock_out else None,
        }

    def status(self) -> dict:
        s = dict(self.engine.stats)
        s.update(self.audio_info)
        return s


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # TCP_NODELAY: Kopf und Body einer Antwort (und jedes Live-Event) gehen sofort raus.
        # Ohne wartet der Kernel bei Keep-Alive auf das verzoegerte ACK des Browsers
        # (Nagle + Delayed ACK): jede Antwort kam 40-200 ms zu spaet, Regler hinkten hinterher.
        disable_nagle_algorithm = True

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _json(self, data, code=200):
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _forbidden(self, why: str) -> bool:
            log.warning("Web: abgewiesen (%s) %s %s", why, self.command, self.path)
            body = (f"pynth: {why}. Erreichbar unter http://pynth.local:8080 oder der IP-Adresse; "
                    "weitere Namen mit --allow-host.").encode()
            self.send_response(403)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False

        def _check_host(self) -> bool:
            host = self.headers.get("Host")
            if host_allowed(host, app.allowed_hosts):
                return True
            return self._forbidden(f"unbekannter Name {_hostname(host) or '-'}")

        def _check_post(self) -> bool:
            if not self._check_host():
                return False
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return self._forbidden("POST nur mit Content-Type application/json")
            origin = self.headers.get("Origin")          # fehlt z.B. bei curl: dann reicht der Host
            if origin is not None and not host_allowed(urlsplit(origin).netloc, app.allowed_hosts):
                return self._forbidden(f"fremde Seite {origin}")
            return True

        def do_GET(self):
            if not self._check_host():
                return
            if self.path in ("/", "/index.html"):        # nach Update immer die neue UI
                self._send((app.web_dir / "index.html").read_bytes(), "text/html; charset=utf-8", "no-cache")
            elif self.path == TEXTS_JS:
                self._send(i18n.js_source().encode(), "text/javascript; charset=utf-8", "no-cache")
            elif self.path in STATIC or self.path in UI_FILES:
                try:
                    body = (app.web_dir / self.path.lstrip("/")).read_bytes()
                except OSError:
                    return self._json({"error": "not found"}, 404)
                if self.path in UI_FILES:
                    self._send(body, UI_FILES[self.path], "no-cache")
                else:
                    self._send(body, STATIC[self.path], "max-age=86400")
            elif self.path in GET:
                self._json(GET[self.path](app))
            elif self.path == "/api/events":
                self._sse()
            elif self.path.startswith("/rec/") and app.recorder:
                self._download(app.recorder.download(self.path))
            else:
                self._json({"error": "not found"}, 404)

        def _send(self, body: bytes, ctype: str, cache: str):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _download(self, dl):
            """Aufnahme als Datei (recorder.Download). ZIP ohne Laenge: Verbindung danach zu."""
            if dl is None:
                return self._json({"error": "not found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip" if dl.filename.endswith(".zip") else "audio/wav")
            self.send_header("Content-Disposition", f'attachment; filename="{dl.filename}"')
            if dl.size is None:
                self.send_header("Connection", "close")
                self.close_connection = True
            else:
                self.send_header("Content-Length", str(dl.size))
            self.end_headers()
            try:
                dl.write(self.wfile)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

        def _sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            sub = app.params.bus.subscribe()
            try:
                while not sub.dropped:             # Queue voll gelaufen: trennen, Browser laedt neu
                    try:
                        event, data = sub.get(timeout=1.0)
                    except queue.Empty:
                        event, data = events.STATUS, app.status()
                    self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                app.params.bus.unsubscribe(sub)
                self.close_connection = True

        def do_POST(self):
            if not self._check_post():
                self.close_connection = True       # Body nicht gelesen
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json({"error": "bad json"}, 400)
            route = POST.get(self.path)
            if route is None:
                return self._json({"error": "not found"}, 404)
            try:
                res = route(app, data)
                return self._json(*res) if isinstance(res, tuple) else self._json(res)
            except KeyError as e:
                return self._json({"error": i18n.Msg("unbekannt: {what}", what=str(e))}, 404)
            except ValueError as e:
                return self._json({"ok": False, "error": str(e)}, 400)

    return Handler


# ------------------------------- Routen ------------------------------------
GET = {
    "/api/state": lambda a: a.state(),
    "/api/wifi": lambda a: a.wifi.status(),
    "/api/wifi/hotspot": lambda a: a.wifi.hotspot_info(),
    "/api/bluetooth": lambda a: _need(a.bluetooth).status(),
    "/api/diag": lambda a: {**a.diag.snap, "text": a.diag.text()},
    "/api/system": lambda a: {**a.system.status(), **a.updater.status()},
    "/api/audio": lambda a: a.audio.info() if a.audio else {"devices": [], "choice": None},
    "/api/rec": lambda a: a.recorder.info() if a.recorder else {"sessions": [], "on": False},
}


# Jeder Handler bekommt (app, data) und liefert die JSON-Antwort oder (antwort, status).
# Nur Aufrufe, keine Feature-Regeln (die stehen in den Modulen). KeyError -> 404, ValueError -> 400.
OK = {"ok": True}


def _need(obj):
    """Controller/MIDI fehlen (z.B. --no-midi): Route wie unbekannt behandeln."""
    if obj is None:
        raise KeyError("nicht verfuegbar")
    return obj


def _param(app, d):
    ok = (app.params.set_norm(d["id"], d["norm"], source="web") if "norm" in d
          else app.params.set(d["id"], d["value"], source="web"))
    return {"ok": ok}, 200 if ok else 404


def _note(app, d):
    if d.get("on", True):
        app.engine.note_on(int(d["note"]), int(d.get("velocity", 100)))
    else:
        app.engine.note_off(int(d["note"]))
    return OK


def _ctrl_learn(app, d):
    if app.midi:
        app.midi.map.learn(None)              # nur ein Learn gleichzeitig
    _need(app.controller).learn(d.get("slot"), int(d.get("index", 0)), bool(d.get("wizard")))
    return OK


def _looper(app, d):
    cmd = str(d.get("cmd"))
    if cmd not in LOOPER_COMMANDS:
        return {"error": "cmd"}, 400
    app.engine.looper_cmd(cmd, source="web")
    return OK


def _range(app, d):
    ok = app.params.set_range(d["id"], d["min"], d["max"])
    return {"ok": ok, "param": app.params.schema_of(d["id"])}, 200 if ok else 400


def _busy(ok):
    return {"ok": ok, "error": None if ok else "WLAN ist gerade beschaeftigt"}


def _bt(action):
    """Bluetooth-Aktion im Hintergrund; laeuft schon eine, meldet die Route das."""
    def handler(app, d):
        ok = action(_need(app.bluetooth), d)
        return {"ok": ok, "error": None if ok else "Bluetooth ist gerade beschaeftigt"}
    return handler


def _wifi_connect(app, d):
    return _busy(app.wifi.connect(d["ssid"], d.get("password", "")))


def _do(fn):
    """Handler fuer Aufrufe ohne Rueckgabe: fn(app, data), Antwort {"ok": true}."""
    def handler(app, d):
        fn(app, d)
        return OK
    return handler


POST = {
    "/api/param": _param,
    "/api/note": _note,
    "/api/panic": _do(lambda a, d: a.engine.panic()),
    "/api/looper": _looper,
    "/api/range": _range,
    "/api/preset/load": _do(lambda a, d: a.params.load_flat(a.presets.load(d["name"]), d["name"])),
    "/api/preset/save": lambda a, d: a.presets.save_current(a.params, d["name"], bool(d.get("overwrite"))),
    "/api/preset/rename": lambda a, d: a.presets.rename(a.params, d["from"], d["to"], bool(d.get("overwrite"))),
    "/api/preset/delete": lambda a, d: {"ok": a.presets.remove(a.params, d["name"])},
    "/api/midi/learn": _do(lambda a, d: _need(a.midi).map.learn(d.get("id"))),
    "/api/midi/unmap": _do(lambda a, d: _need(a.midi).map.unmap(d["id"])),
    "/api/ctrl/bank": _do(lambda a, d: _need(a.controller).set_bank(int(d["bank"]))),
    "/api/ctrl/learn": _ctrl_learn,
    "/api/ctrl/clear": _do(lambda a, d: _need(a.controller).clear(d["slot"], int(d["index"]))),
    "/api/ctrl/assign": _do(lambda a, d: _need(a.controller).assign(int(d["bank"]), int(d["knob"]),
                                                                    d.get("id") or None)),
    "/api/ctrl/bankname": _do(lambda a, d: _need(a.controller).set_bank_name(int(d["bank"]),
                                                                             str(d.get("name") or ""))),
    "/api/ctrl/modwheel": _do(lambda a, d: _need(a.controller).set_modwheel(d.get("id") or None)),
    "/api/ctrl/takeover": _do(lambda a, d: _need(a.controller).set_takeover(str(d.get("mode")))),
    "/api/wifi/scan": lambda a, d: a.wifi.scan(),
    "/api/wifi/connect": _wifi_connect,
    "/api/wifi/hotspot": lambda a, d: {"ok": a.wifi.hotspot()},
    "/api/wifi/known": lambda a, d: {"ok": a.wifi.known()},
    "/api/wifi/rescan": lambda a, d: {"ok": a.wifi.rescan()},
    "/api/wifi/hotspot/password": lambda a, d: _busy(a.wifi.set_hotspot_psk(d.get("password"))),
    "/api/bluetooth/scan": _bt(lambda b, d: b.scan()),
    "/api/bluetooth/connect": _bt(lambda b, d: b.connect(d["address"])),
    "/api/bluetooth/disconnect": _bt(lambda b, d: b.disconnect(d["address"])),
    "/api/bluetooth/forget": _bt(lambda b, d: b.forget(d["address"])),
    "/api/system/poweroff": lambda a, d: a.system.power("poweroff"),
    "/api/system/reboot": lambda a, d: a.system.power("reboot"),
    "/api/system/update": lambda a, d: a.updater.update(d.get("pin")),
    "/api/audio/select": lambda a, d: _need(a.audio).select(str(d.get("device") or "auto")),
    "/api/audio/rescan": lambda a, d: _need(a.audio).rescan(),
    "/api/audio/monitor": lambda a, d: _need(a.audio).set_monitor(list(d.get("inputs") or [])),
    "/api/rec/start": lambda a, d: _need(a.recorder).start(),
    "/api/rec/stop": lambda a, d: _need(a.recorder).stop(),
    "/api/rec/delete": lambda a, d: _need(a.recorder).delete(str(d.get("name") or "")),
    "/api/midiout": lambda a, d: _need(a.clock_out).select(str(d.get("port") or "all")),
}


def serve(app: App, host: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, name="web", daemon=True).start()
    log.info("Web-UI: http://%s:%d", "pynth.local" if host in ("0.0.0.0", "") else host, port)
    return httpd
