"""MIDI-Eingang (USB, BLE, Netzwerk, alles was ALSA/rtmidi sieht): Nachricht -> Aufruf, sonst nichts.

- Neue Geraete werden alle paar Sekunden automatisch erkannt (Hotplug).
- Reihenfolge je CC: Controller (Knob-Baenke, Pads, Mod-Rad, controller.py), dann die
  Direkt-Belegung samt Learn (midimap.py), dann fest CC 64 = Sustain, CC 123 = All Notes Off.
- MIDI-Clock, Start/Stop/Continue gehen an on_clock (midiclock.py, Looper-Sync).
- MIDI-Monitor (rohe Nachrichten) und "zuletzt"-Anzeige fuer die Web-UI.
- Netzwerk-MIDI (rtpmidid) sind normale ALSA-Ports, welche pynth oeffnet: midiports.py.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

from . import events, midiports
from .ctrlconfig import TRANSPORT, TRANSPORT_LABELS
from .i18n import Msg

log = logging.getLogger("pynth.midi")

SKIP_TYPES = ("active_sensing",)
CLOCK_TYPES = ("clock", "start", "stop", "continue", "songpos")   # -> on_clock (midiclock.py)
CONTINUOUS = ("control_change", "pitchwheel", "aftertouch", "polytouch")   # im Monitor gedrosselt
# MIDI Machine Control (Sysex F0 7F <id> 06 <cmd> F7), senden viele Transport-Tasten ab Werk.
# Vor (Fast Forward) / Zurueck (Rewind) = Looper-Takt dazu / weg.
MMC = {1: "stop", 2: "play", 3: "play", 4: "bar_add", 5: "bar_remove", 6: "record", 9: "stop"}


class MidiManager:
    def __init__(self, engine, bus, midimap, controller=None):
        self.engine = engine
        self.bus = bus
        self.map = midimap                           # Direkt-Belegung + Learn (midimap.py)
        self.controller = controller
        self.on_clock = None                         # (Art, Port, Song Position) -> Meldung oder None
        self.ports: dict[str, object] = {}
        self.net: dict = {"on": False, "name": "", "allowed": True}  # midiports.net_status
        self.net_allowed = lambda: True              # Schalter Netzwerk-MIDI (app.py)
        self.last_message = ""
        self._last_shown = 0.0
        self._hold_until = 0.0
        self.log: deque[str] = deque(maxlen=40)      # MIDI-Monitor (rohe Nachrichten)
        self._last_raw: dict[str, float] = {}
        self._stop = threading.Event()
        # Ein rtmidi-Thread pro Port: Nachrichten nacheinander abarbeiten (#63). Controller und
        # MidiMap haben eigene Locks; dieses wird immer zuerst genommen.
        self._lock = threading.RLock()

    def info(self) -> dict:
        """Kopie: wird spaeter in einem HTTP-Thread zu JSON, waehrend MIDI weiter aendert."""
        with self._lock:
            return {"ports": list(self.ports), "labels": midiports.labels(self.ports),
                    "net": dict(self.net), **self.map.info(), "last": self.last_message,
                    "log": list(self.log)}

    def _raw(self, msg, port: str):
        """Jede Nachricht roh in den MIDI-Monitor (Web-UI), Dauer-Nachrichten gedrosselt."""
        now = time.monotonic()
        if msg.type in CONTINUOUS:
            if now - self._last_raw.get(msg.type, 0.0) < 0.05:
                return
            self._last_raw[msg.type] = now
        d = msg.dict()
        d.pop("time", None)
        typ, ch = d.pop("type"), d.pop("channel", None)
        rest = " ".join(f"{k}={v}" for k, v in d.items())
        line = (f"{time.strftime('%H:%M:%S')}  {port[:20]}  "
                + (f"Kanal {ch + 1:2d}  " if ch is not None else "") + f"{typ} {rest}")
        self.log.append(line)
        self.bus.publish(events.MIDIRAW, line)

    def announce(self):
        self.bus.publish(events.MIDI, self.info())

    def _show(self, text, hold: float = 0.0):
        """Letzte MIDI-Nachricht in der Web-UI anzeigen (max. ~10x pro Sekunde).
        hold > 0: wichtiger Hinweis, sofort zeigen und so viele Sekunden stehen lassen."""
        now = time.monotonic()
        if hold:
            self._hold_until = now + hold
        elif now < self._hold_until:
            return
        self.last_message = text
        if hold or now - self._last_shown > 0.1:
            self._last_shown = now
            self.bus.publish(events.MIDILAST, text)

    # ----------------------------- Eingang -----------------------------
    def _on_message(self, msg, port: str = ""):
        if midiports.is_network(port) and not self.net_allowed():
            return                                  # ausgeschaltet: bis zum naechsten Scan schon still
        with self._lock:
            self._handle(msg, port)

    def _handle(self, msg, port: str):
        try:
            t = msg.type
            if t in SKIP_TYPES:
                return
            if t in CLOCK_TYPES:                  # Clock 24x pro Viertel: nicht in den Monitor
                if t != "clock":
                    self._raw(msg, port)
                note = self.on_clock and self.on_clock(t, port, getattr(msg, "pos", 0))
                if note:
                    self._show(note, hold=2)
                return
            self._raw(msg, port)
            ctl = self.controller
            if t in ("polytouch", "aftertouch"):   # Pad-Druck-Nachdruck: nur im Monitor zeigen
                return
            if t in ("note_on", "note_off"):
                ch = msg.channel + 1
                on = t == "note_on" and msg.velocity > 0
                if on:
                    self._show(Msg("Note {note} (Kanal {ch}) Velocity {v}", note=msg.note, ch=ch, v=msg.velocity))
                learning = ctl and ctl.learn_slot is not None
                if ctl and on and ctl.handle_note(ch, msg.note, msg.velocity):
                    hint = ctl.note_hint(ch, msg.note, learning)
                    if hint:                    # sichtbar machen, warum die Taste nicht spielt
                        self._show(hint, hold=4)
                    return
                if ctl and not on and ctl.handle_note_off(ch, msg.note):
                    return
                if on:
                    self.engine.note_on(msg.note, msg.velocity)
                else:
                    self.engine.note_off(msg.note)
            elif t == "sysex":
                d = msg.data
                if ctl and len(d) >= 4 and d[0] == 0x7F and d[2] == 0x06 and d[3] in MMC:
                    name = TRANSPORT_LABELS[TRANSPORT.index(MMC[d[3]])]
                    self._show(Msg("MMC {name} -> Looper", name=Msg(name)))
                    ctl.transport(MMC[d[3]])
            elif t == "program_change":
                ch = msg.channel + 1
                self._show(Msg("Program Change {p} (Kanal {ch})", p=msg.program, ch=ch))
                if ctl:
                    ctl.handle_program(ch, msg.program)
            elif t == "pitchwheel":
                self.engine.pitch_bend(msg.pitch / 8192.0)
            elif t == "control_change":
                key = f"{msg.channel + 1}:{msg.control}"
                self._show(Msg("CC {cc} (Kanal {ch}) = {v}", cc=msg.control, ch=msg.channel + 1, v=msg.value))
                if not self.map.learn_target and ctl and ctl.handle_cc(msg.channel + 1, msg.control, msg.value):
                    return
                done = self.map.handle_cc(key, msg.value)
                if done is not None:
                    if done[0]:
                        self._show(*done)
                elif msg.control == 64:
                    self.engine.sustain_pedal(msg.value >= 64)
                elif msg.control == 123:
                    self.engine.panic()
        except Exception:                       # ein kaputtes Paket darf nichts abschiessen
            log.exception("MIDI-Fehler bei %s", msg)

    def _scan(self, mido):
        try:
            names = set(mido.get_input_names())
        except Exception as e:
            log.warning("MIDI-Scan fehlgeschlagen: %s", e)
            return
        allowed = self.net_allowed()
        wanted = {n for n in names if midiports.usable(n, allowed)}
        net = midiports.net_status(allowed=allowed)
        # Neue dict-Fassung statt in-place aendern: info() liest self.ports aus anderen Threads.
        # Ohne Lock, weil close() auf den Callback-Thread des Ports warten kann (der das Lock will).
        ports = dict(self.ports)
        for name in list(ports):
            if name not in wanted:
                try:
                    ports.pop(name).close()
                except Exception:
                    pass
                log.info("MIDI getrennt: %s", name)
        for name in wanted - set(ports):
            try:
                ports[name] = mido.open_input(
                    name, callback=lambda m, n=name: self._on_message(m, n))
                log.info("MIDI verbunden: %s", name)
            except Exception as e:
                log.warning("Kann %s nicht oeffnen: %s", name, e)
        if ports.keys() != self.ports.keys() or net != self.net:
            self.ports, self.net = ports, net
            self.announce()

    def start(self, interval: float = 3.0):
        try:
            import mido
        except ImportError:
            log.warning("mido nicht installiert - kein MIDI")
            return

        def loop():
            while not self._stop.is_set():
                self._scan(mido)
                self._stop.wait(interval)

        threading.Thread(target=loop, name="midi-scan", daemon=True).start()

    def stop(self):
        self._stop.set()
        for p in list(self.ports.values()):
            try:
                p.close()
            except Exception:
                pass
