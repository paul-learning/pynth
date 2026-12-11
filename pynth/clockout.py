"""MIDI-Clock senden: der Pi als Master (Regler looper.sync = "send").

Das Gegenstueck zu midiclock.py. Steht Sync auf "Master", schickt pynth 24 Clock-Ticks pro
Viertel im Tempo des BPM-Reglers an die MIDI-Ausgaenge, dazu Start und Stop mit dem Looper:
- Start, wenn die Schleife von vorn losgeht (Play, erster Ton nach Record), Stop bei Stop.
  Die Clock laeuft auch, wenn der Looper steht (so halten Drum-Machines das Tempo).
- Die Ticks haengen am Looper: der Audio-Thread legt pro Block nur einen Schnappschuss ab
  (Engine.transport, kein Lock, #65). Daraus rechnet dieser Thread, wann der Looper Schlag
  n/24 spielt, und zieht die Ticks sanft dorthin (Soundkarten-Takt und Systemuhr laufen
  minimal auseinander). Die Latenz der Soundkarte kommt dazu, damit Clock und Ton zusammen
  ankommen. Tick 0 nach dem Start liegt auf der Eins.
- Ausgang: alle MIDI-Ausgaenge oder einer (Web-UI, gemerkt in midi_out.json), auch Netzwerk-MIDI
  (rtpmidid, midiports.py). Neue Geraete werden alle paar Sekunden erkannt.

Threads: `clock-out` (Ticks, schlaeft bis zum naechsten) und `clock-out-scan` (Ports suchen,
nur waehrend Sync = Master). Beide normale Threads; `_lock` schuetzt die offenen Ports.
"""
from __future__ import annotations

import logging
import threading
import time

from . import midiports
from .storage import load_json, save_json

log = logging.getLogger("pynth.clockout")

TICKS = 24              # Clock-Ticks pro Viertel (MIDI-Standard)
ALL = "all"             # Auswahl: an alle Ausgaenge
GAIN = 0.1              # Anteil des Phasenfehlers, der pro Tick ausgeglichen wird
MAX_FIX = 0.2           # hoechstens so viel eines Tick-Abstands pro Tick verschieben
MAX_LATE = 4            # so viele verpasste Ticks werden nachgeholt, sonst neu einsetzen
IDLE = 0.05             # s: so oft schaut der Thread nach, solange nichts zu senden ist


class ClockOut:
    def __init__(self, params, engine, path, publish=None, latency=lambda: 0.0,
                 clock=time.monotonic):
        self.params = params
        self.engine = engine                # liest nur engine.transport
        self.path = path                    # midi_out.json
        self.publish = publish              # publish(info) bei neuer Port-Liste / Auswahl
        self.latency = latency              # s vom Rendern bis zum Ton (Soundkarte)
        self.clock = clock
        st = load_json(path)
        self.choice: str = st.get("port", ALL) if isinstance(st, dict) else ALL
        self.ports: dict[str, object] = {}  # offene Ausgaenge (Name -> mido-Port)
        self._lock = threading.Lock()
        self._next: float | None = None     # Zeit des naechsten Ticks, None = Clock aus
        self._n = 0                         # Ticks seit dem letzten Start
        self._starts = None                 # zuletzt gesehener Looper-Start
        self._start_at: float | None = None # Start ist faellig mit diesem Tick
        self._running = False               # Start gesendet, noch kein Stop
        self._stop = threading.Event()
        self._msgs: dict = {}

    @property
    def on(self) -> bool:
        return self.params.values.get("looper.sync") == "send"

    def info(self) -> dict:
        """Kopie fuer die Web-UI."""
        with self._lock:
            ports = sorted(self.ports)
        return {"port": self.choice, "ports": ports, "labels": midiports.labels(ports), "on": self.on}

    def select(self, port: str) -> dict:
        """Ausgang waehlen ("all" = alle). Gemerkt in midi_out.json."""
        port = str(port or ALL)
        self.choice = port
        save_json(self.path, {"port": port})
        info = self.info()
        if self.publish:
            self.publish(info)
        return info

    # ------------------------------ Takt ------------------------------
    def step(self, now: float) -> list[str]:
        """Was jetzt zu senden ist ("start", "stop", "clock"). Ohne I/O, fuer Tests."""
        out: list[str] = []
        if not self.on:
            if self._running:
                out.append("stop")
            self._running, self._next, self._start_at = False, None, None
            self._starts = None
            return out
        snap = self.engine.transport
        if snap is None:
            return out
        t, since, bpm, starts, running = snap
        spb = 60.0 / max(1.0, bpm)          # Sekunden pro Schlag
        spt = spb / TICKS
        lat = self.latency()
        if self._starts is None:            # gerade eingeschaltet: ein laufender Looper zaehlt
            self._starts = starts           # erst ab dem naechsten Start
        elif starts != self._starts:
            self._starts = starts
            if running:                     # Eins der Schleife: Start + Tick 0
                self._start_at = max(now, t + lat - since * spb)
                self._next = self._start_at
        if not running:
            self._start_at = None
            if self._running:
                out.append("stop")
                self._running = False
        if self._next is None:
            self._next = now
        late = 0
        while now >= self._next:
            if self._start_at is not None and self._next >= self._start_at - 1e-9:
                out.append("start")
                self._running, self._n, self._start_at = True, 0, None
            out.append("clock")
            self._n += 1
            nxt = self._next + spt
            if self._running and running and self._start_at is None:
                target = t + lat + (self._n / TICKS - since) * spb    # Looper spielt Schlag n/24
                nxt += max(-MAX_FIX * spt, min(MAX_FIX * spt, (target - nxt) * GAIN))
            self._next = nxt
            late += 1
            if late >= MAX_LATE and now >= self._next:      # Thread hing: nicht hinterherrennen
                self._next = now + spt
                break
        if self._start_at is not None and self._start_at < self._next:
            self._next = self._start_at     # Start kommt vor dem naechsten freien Tick
        return out

    def wait_time(self, now: float) -> float:
        if self._next is None:
            return IDLE
        return max(0.0, min(IDLE, self._next - now))

    # ------------------------------ Ports ------------------------------
    def _send(self, kinds: list[str]):
        if not kinds:
            return
        with self._lock:
            net = midiports.net_allowed(self.params.values)
            targets = [p for n, p in self.ports.items() if self.choice in (ALL, n)
                       and (net or not midiports.is_network(n))]
            for k in kinds:
                m = self._msgs.get(k)
                for p in targets:
                    try:
                        p.send(m)
                    except Exception as e:          # Geraet gerade abgezogen: der Scan raeumt auf
                        log.debug("Clock an %s: %s", p, e)

    def scan(self, mido):
        """Ausgaenge oeffnen/schliessen. Nur waehrend Sync = Master offen."""
        names: set[str] = set()
        if self.on:
            try:
                net = midiports.net_allowed(self.params.values)
                names = {n for n in mido.get_output_names() if midiports.usable(n, net)}
            except Exception as e:
                log.warning("MIDI-Ausgaenge: Suche fehlgeschlagen: %s", e)
                return
        with self._lock:
            changed = names != set(self.ports)
            for name in [n for n in self.ports if n not in names]:
                try:
                    self.ports.pop(name).close()
                except Exception:
                    pass
                log.info("MIDI-Ausgang getrennt: %s", name)
            for name in names - set(self.ports):
                try:
                    self.ports[name] = mido.open_output(name)
                    log.info("MIDI-Ausgang verbunden: %s", name)
                except Exception as e:
                    log.warning("Kann Ausgang %s nicht oeffnen: %s", name, e)
        if changed and self.publish:
            self.publish(self.info())

    def start(self, interval: float = 3.0):
        try:
            import mido
        except ImportError:
            log.warning("mido nicht installiert - keine MIDI-Clock nach aussen")
            return
        self._msgs = {k: mido.Message(k) for k in ("clock", "start", "stop")}

        def ticks():
            while not self._stop.is_set():
                now = self.clock()
                self._send(self.step(now))
                time.sleep(self.wait_time(self.clock()))

        def scan():                         # Sync gerade auf Master: gleich suchen, nicht erst in 3 s
            last, was = -interval, None
            while not self._stop.is_set():
                if self.on != was or self.clock() - last >= interval:
                    was, last = self.on, self.clock()
                    self.scan(mido)
                self._stop.wait(0.2)

        threading.Thread(target=ticks, name="clock-out", daemon=True).start()
        threading.Thread(target=scan, name="clock-out-scan", daemon=True).start()

    def stop(self):
        self._send(["stop"] if self._running else [])
        self._stop.set()
        with self._lock:
            for p in self.ports.values():
                try:
                    p.close()
                except Exception:
                    pass
            self.ports = {}
