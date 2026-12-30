"""Baut pynth zusammen: der einzige Ort, an dem Objekte erzeugt und verbunden werden.

  build(args)  Objekte bauen und verdrahten (Bus, Regler, Engine, Controller, MIDI)
  run(app)     Audio, MIDI und Web-UI starten, Zustand alle 5 s sichern, sauber beenden

Ein neues Feature bekommt sein eigenes Modul und wird hier mit einer Zeile verdrahtet
(Callbacks, Events); `__main__`, `midi.py` und `web.py` bleiben davon unberuehrt.
`__main__.py` ist nur noch Kommandozeile.
"""
from __future__ import annotations

import gc
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import events, midiports
from .audiodev import SAFE, AudioOut
from .dacmute import disable_auto_mute
from .datadir import default_dir, prepare
from .engine import Engine
from .events import EventBus
from .looper import REPORT_INTERVAL, LooperReporter
from .loopfile import LoopFile
from .params import ParamStore
from .presets import PresetStore, flatten, nest
from .recorder import Recorder
from .storage import load_json, save_json

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("pynth")


class AudioReport:
    """Was der Audio-Callback zu melden hat, ohne im Audio-Thread zu loggen (#109).

    Der Callback legt nur ab (Zaehler, letzte Exception, Ergebnis der Echtzeit-Prioritaet);
    check() laeuft in einem normalen Thread (looper-report in run) und schreibt ins Log:
    den ersten Fehler mit Traceback, danach hoechstens alle ERROR_LOG_GAP s eine Zusammenfassung."""

    ERROR_LOG_GAP = 10.0

    def __init__(self, rt_prio: int = 0, clock=time.monotonic):
        self.rt_prio = rt_prio
        self.rt: tuple | None = None        # (prio, Fehlertext oder None), einmal vom Audio-Thread
        self.errors = 0                     # nur der Audio-Thread zaehlt hoch
        self.last: BaseException | None = None
        self.clock = clock
        self._rt_logged = False
        self._logged = 0
        self._last_log = -float("inf")

    def check(self):
        if self.rt is not None and not self._rt_logged:
            self._rt_logged = True
            prio, err = self.rt
            if err is None:
                log.info("Audio-Thread laeuft mit Echtzeit-Prioritaet %d", prio)
            else:
                log.warning("Keine Echtzeit-Prioritaet fuer Audio (%s). Dienst-Datei neu kopieren, "
                            "siehe README 'Latenz'", err)
        n = self.errors
        if n == self._logged or self.clock() - self._last_log < self.ERROR_LOG_GAP:
            return
        exc, new = self.last, n - self._logged
        self._logged, self._last_log = n, self.clock()
        if n == new:                        # erster Fehler: mit Traceback
            log.error("Fehler im Audio-Callback (Block still)", exc_info=exc)
        else:
            log.error("Fehler im Audio-Callback: %d weitere Bloecke still, zuletzt %r", new, exc)


@dataclass
class App:
    args: object
    data: Path                       # Nutzerdaten (~/pynth-data)
    bus: EventBus
    params: ParamStore
    presets: PresetStore
    engine: Engine
    controller: object
    midi: object = None              # MidiManager oder None (--no-midi)
    audio_info: dict = field(default_factory=dict)
    loop_file: LoopFile | None = None    # Looper-Schleife in loop.json (#95)
    looper_reporter: LooperReporter | None = None    # Looper-Meldungen an die Web-UI (#65)
    audio_report: AudioReport = field(default_factory=AudioReport)   # Fehler im Audio-Callback (#109)
    audio: object = None             # AudioOut (audiodev.py) oder None (--no-audio)
    recorder: Recorder | None = None     # Mehrspur-Aufnahme (recorder.py)
    encoders: object = None          # EncoderPoller (encoders.py) oder None (kein I2C / --encoders off)
    displays: object = None          # Displays (oled.py) ueber den Encodern oder None
    battery: object = None           # BatteryMonitor (battery.py) oder None (kein I2C / --battery off)
    clock_out: object = None         # ClockOut (clockout.py, Pi als MIDI-Clock-Master) oder None (--no-midi)

    @property
    def state_file(self) -> Path:
        return self.data / "state.json"

    def save_state(self):
        save_state(self.state_file, self.params)

    def save_all(self):
        """Ausschalten/Neustart/Beenden: Aufnahme abschliessen, Regler und Looper-Schleife sichern."""
        if self.recorder:
            self.recorder.stop()
        self.save_state()
        if self.loop_file:
            self.loop_file.save()


# ------------------------------ Zustand ------------------------------------
def save_state(state_file, params):
    try:
        st = nest(params.values, params.preset_name)
        st["ranges"] = params.ranges()                 # z.B. eingestellter BPM-Bereich
        save_json(state_file, st)
    except OSError as e:
        log.warning("Kann %s nicht schreiben: %s", state_file, e)


def load_params(args, bus: EventBus | None = None):
    """Nutzerdaten-Ordner, Presets und Regler mit dem letzten Zustand (oder --preset)."""
    data = prepare(args.data or default_dir(), ROOT)
    log.info("Nutzerdaten: %s", data)
    presets = PresetStore(data / "presets", builtin=ROOT / "presets")
    params = ParamStore(bus)
    if args.preset:
        params.load_flat(presets.load(args.preset), args.preset)
    else:                                              # letzter Zustand vor dem Neustart
        st = load_json(data / "state.json")
        if isinstance(st, dict):
            for pid, r in (st.pop("ranges", None) or {}).items():
                try:
                    params.set_range(pid, *r)
                except (TypeError, ValueError):
                    pass
            params.load_flat(flatten(st), st.get("name", "Init"))
    params.dirty = False
    return data, presets, params


# ------------------------------ Verdrahtung --------------------------------
def build(args) -> App:
    bus = EventBus()
    data, presets, params = load_params(args, bus)
    engine = Engine(params, args.samplerate)
    reporter = LooperReporter(engine.looper, lambda info: bus.publish(events.LOOPER, info))
    loop_file = LoopFile(data / "loop.json", engine.looper)
    loop_file.load(params.values["looper.bars"])        # gestoppt, kein Auto-Play

    from .controller import Controller
    controller = Controller(params, data / "controller.json")
    controller.on_transport = engine.looper_cmd        # Record/Stop/Play, Vor/Zurueck = Takt +/-
    midi = None
    if not args.no_midi:
        from .midi import MidiManager
        from .midimap import MidiMap
        midimap = MidiMap(params, data / "midi_map.json", controller)
        midi = MidiManager(engine, bus, midimap, controller)
        midimap.on_change = midi.announce              # Belegung/Learn geaendert: Web-UI
        controller.on_learned = midimap.forget_spec    # als Knob gelernt: alte Direkt-Belegung weg
        from .midiclock import MidiClock
        engine.clock = MidiClock(params, engine.looper_cmd)    # Looper-Takt von der Drum-Machine
        midi.on_clock = engine.clock.message
        midi.net_allowed = lambda: midiports.net_allowed(params.values)   # Schalter Netzwerk-MIDI

    bs = args.blocksize or SAFE[0]                      # bis der Stream laeuft (audiodev.buffer_for)
    audio_info = {"samplerate": args.samplerate, "blocksize": bs,
                  "latency_ms": round(bs / args.samplerate * 1000), "audio": "aus"}
    app = App(args, data, bus, params, presets, engine, controller, midi, audio_info, loop_file, reporter)
    if midi:
        from .clockout import ClockOut                  # Pi als Master: Clock + Start/Stop senden
        app.clock_out = ClockOut(params, engine, data / "midi_out.json",
                                 publish=lambda info: bus.publish(events.MIDIOUT, info),
                                 latency=lambda: audio_info.get("latency_ms", 0) / 1000.0)
    app.encoders = build_encoders(args, controller, panic=engine.panic, presets=presets, params=params,
                                  on_view=lambda v: bus.publish(events.ENCODERS, v))
    app.battery = build_battery(args, bus)
    app.displays = build_displays(args, app.encoders, params, app.battery)
    app.recorder = Recorder(data / "recordings", args.samplerate,
                            publish=lambda info: bus.publish(events.RECORDER, info),
                            inputs=lambda: app.audio.open_inputs() if app.audio else 0)
    return app


def build_encoders(args, controller, panic=None, on_view=None, presets=None, params=None):
    """Drehgeber-Einheiten am I2C-Bus (M5Stack 8-Encoder). None, wenn keine gewuenscht oder kein Bus.
    Standard: Encoder 1 an Bus 3 (sonst 1), Encoder 2 an Bus 4, wenn eingerichtet (encoders.auto_units)."""
    from . import encoders
    units = encoders.resolve_units(getattr(args, "encoders", None), getattr(args, "i2c_bus", None))
    units = tuple(u for u in units if encoders.available(u[0]))
    if not units:
        return None
    binding = encoders.EncoderBinding(
        controller, panic=panic,
        presets=presets.list if presets else None,
        load_preset=(lambda name: params.load_flat(presets.load(name), name)) if presets and params else None,
        save_preset=(lambda name: presets.save_current(params, name, overwrite=True)) if presets and params else None)
    from . import gpio
    switches = gpio.page_switches(getattr(args, "page_switches", None))
    return encoders.EncoderPoller(units, binding, on_view=on_view,
                                  page_switch=switches.read if switches else None)


def build_battery(args, bus):
    """Akku-Anzeige und Schutz vor leerem Akku (PiSugar 3, battery.py). None ohne I2C-Bus oder --battery off."""
    from . import battery
    if getattr(args, "battery", "auto") == "off" or not battery.available():
        return None
    return battery.BatteryMonitor(publish=lambda info: bus.publish(events.BATTERY, info))


def build_displays(args, poller, params, battery=None):
    """OLEDs ueber den Encodern (oled.py, #141): Display 1 an Bus 5, Display 2 an Bus 6, soweit
    eingerichtet (--displays). None ohne Encoder (nichts zu zeigen) oder ohne Bus."""
    from . import oled
    buses = oled.resolve_buses(getattr(args, "displays", None))
    if not buses or poller is None:
        from . import splash
        splash.stop(wait=0)                            # Startbild beim Booten aus, es zeigt sonst niemand etwas
        if buses:
            log.info("Displays an Bus %s, aber keine Encoder: Displays bleiben aus", buses)
        return None
    binding = poller.on_event
    return oled.Displays(buses, poller.view, params,
                         touched=lambda i: getattr(binding, "touched", {}).get(i), battery=battery)


def build_web(bus, params, engine, presets, midi, controller, audio_info: dict, pin_file: Path,
              save_state=None, allow_hosts=(), web_dir: Path = ROOT / "web", repo: Path | None = ROOT,
              audio=None, recorder=None, encoders=None, clock_out=None, battery=None):
    """Web-UI samt WLAN, Bluetooth-MIDI, System und Diagnose (auch fuer tests/test_web.py)."""
    from .btmidi import Bluetooth
    from .diag import Diag
    from .system import Busy, System
    from .update import Updater
    from .web import App as WebApp
    from .wifi import Wifi

    def before_shutdown():
        engine.panic()
        if save_state:
            save_state()
    wifi = Wifi(on_change=lambda st: bus.publish(events.WIFI, st), repo=repo)
    bluetooth = Bluetooth(on_change=lambda st: bus.publish(events.BLUETOOTH, st), repo=repo)
    busy = Busy()                                       # Ausschalten und Update nie gleichzeitig
    system = System(bus.publish, before_shutdown, repo, busy,
                    cuts_power=battery.cuts_power if battery else None)
    updater = Updater(bus.publish, before_shutdown, repo, pin_file, data=pin_file.parent, busy=busy)
    diag = Diag(engine, subscribers=bus.count)
    return WebApp(params, engine, presets, midi, web_dir, audio_info, controller, wifi, system, updater,
                  diag, allow_hosts=allow_hosts, audio=audio, recorder=recorder, encoders=encoders,
                  clock_out=clock_out, bluetooth=bluetooth, battery=battery)


# ------------------------------ Laufen -------------------------------------
def import_sounddevice():
    os.environ.setdefault("SOUNDDEVICE_BACKEND", "alsa")   # wie im funktionierenden Setup
    import sounddevice as sd
    return sd


def make_realtime(prio: int) -> str | None:
    """Aufrufenden Thread (den Audio-Thread) auf SCHED_FIFO setzen, damit Web/MIDI/WLAN ihn nicht
    ausbremsen. Braucht LimitRTPRIO im systemd-Dienst oder die Gruppe audio mit rtprio.
    Loggt nicht selbst (Audio-Thread, #65): liefert None oder den Fehlertext."""
    try:
        os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(prio))   # 0 = dieser Thread
        return None
    except (PermissionError, OSError, AttributeError) as e:
        return str(e)


def make_callback(engine, channels: int, report: AudioReport, monitor=None, recorder=None):
    """Der sounddevice-Callback (Audio-Thread): rendern, bei Fehler Stille. Kein Log, kein Lock.
    Mit monitor (audiodev.Monitor) ein Duplex-Callback: die angehakten Eingaenge kommen dazu.
    recorder (recorder.py): Synth und Eingaenge nur in den Ringpuffer kopieren; ein Fehler dort
    stoppt die Aufnahme, nicht den Ton."""
    rt_pending = [report.rt_prio > 0]

    def render(outdata, frames, status, indata=None):
        if rt_pending[0]:                  # einmalig im Audio-Thread selbst
            rt_pending[0] = False
            report.rt = (report.rt_prio, make_realtime(report.rt_prio))
        if status.output_underflow:
            engine.stats["underruns"] += 1
        try:
            block = engine.render(frames)
            if recorder is not None and recorder.ring is not None:
                try:
                    recorder.push(block, indata)
                except Exception as e:     # noqa: BLE001 - Aufnahme aus, Spielen geht weiter
                    recorder.fail(e)
            if indata is not None:
                gains = monitor.gains      # ein Schnappschuss pro Block
                if gains.any():
                    block = np.clip(block + indata @ gains, -1.0, 1.0)
        except Exception as e:             # noqa: BLE001 - jeder Fehler: Stille statt Abbruch
            report.last = e
            report.errors += 1
            outdata.fill(0)
            return
        outdata[:] = block[:, None] if channels > 1 else block.reshape(-1, 1)

    if monitor is None:
        def callback(outdata, frames, time_info, status):
            render(outdata, frames, status)
    else:
        def callback(indata, outdata, frames, time_info, status):
            render(outdata, frames, status, indata)
    return callback


def start_audio(app: App, log_startup):
    """Soundkarte starten (oder ohne Soundkarte die Engine trotzdem takten). Waehlt per Name, siehe audiodev."""
    args, engine, audio_info = app.args, app.engine, app.audio_info
    if args.no_audio:
        bs = args.blocksize or SAFE[0]

        def dummy_audio():
            while True:
                app.recorder.push(engine.render(bs))
                time.sleep(bs / args.samplerate)
        threading.Thread(target=dummy_audio, name="dummy-audio", daemon=True).start()
        return

    sd = import_sounddevice()
    app.audio_report.rt_prio = args.rt_prio
    try:
        latency = float(args.latency) if args.latency is not None else None
    except ValueError:
        latency = args.latency

    def open_stream(device, ch, monitor, blocksize, latency):
        if isinstance(device, int):                    # DAC-HAT: Auto-Mute knackt nach jeder Note
            disable_auto_mute(sd.query_devices(device)["name"])
        cb = make_callback(engine, ch, app.audio_report, monitor, app.recorder)
        common = dict(samplerate=args.samplerate, blocksize=blocksize, latency=latency,
                      dtype="float32", callback=cb)
        if monitor is None:
            stream = sd.OutputStream(channels=ch, device=device, **common)
        else:                                          # Mithoeren: Ein- und Ausgang derselben Karte
            stream = sd.Stream(channels=(monitor.inputs, ch), device=(device, device), **common)
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        return stream

    def rescan():                                      # PortAudio liest die Karten nur beim Start
        sd._terminate()
        sd._initialize()

    app.audio = AudioOut(app.data / "audio.json", open_stream, sd.query_devices, rescan, audio_info,
                         channels=args.channels, device_arg=args.device,
                         blocksize=args.blocksize, latency=latency)
    try:
        app.audio.start()
    except Exception:
        log.exception("Audio konnte nicht starten")
        raise
    log_startup("Audio laeuft")


def run(app: App, led, log_startup):
    """log_startup(stage): Startzeit ins Log (siehe __main__)."""
    args, params = app.args, app.params
    if app.midi:
        app.midi.start()
    start_audio(app, log_startup)

    # Weniger Aussetzer im Audio-Thread: andere Threads geben den GIL frueher ab,
    # und der Garbage Collector muss die beim Start angelegten Objekte nie mehr pruefen.
    sys.setswitchinterval(0.001)
    gc.collect()
    gc.freeze()

    from .system import notify_ready
    from .web import serve
    web = build_web(app.bus, params, app.engine, app.presets, app.midi, app.controller, app.audio_info,
                    app.data / "pin.json", save_state=app.save_all, allow_hosts=args.allow_host,
                    audio=app.audio, recorder=app.recorder, encoders=app.encoders,
                    clock_out=app.clock_out, battery=app.battery)
    httpd = serve(web, args.host, args.port)
    log_startup("Web-UI laeuft")
    led.ready()
    web.updater.started()                              # Update bestaetigen bzw. Rueckweg melden (#62)
    notify_ready()                                     # systemd: gestartet (Type=notify, sonst Rueckweg)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    def report():                                      # meldet, was der Audio-Thread nur ablegt (#65)
        while not stop.wait(REPORT_INTERVAL):
            app.looper_reporter.check()
            app.audio_report.check()
    threading.Thread(target=report, name="looper-report", daemon=True).start()
    if app.encoders:                                   # eigener Thread, nie im Audio-Thread
        app.encoders.start()
    if app.displays:                                   # eigener Thread, zeichnet nur bei Aenderung
        app.displays.start()
    if app.battery:                                    # Akku fast leer: herunterfahren wie in der Web-UI
        from .battery import EMPTY_MSG
        app.battery.on_empty = lambda: web.system.power("poweroff", EMPTY_MSG)
        app.battery.start()
    if app.clock_out:
        app.clock_out.start()
    while not stop.wait(5.0):                          # alle 5 s Zustand sichern, falls geaendert
        if params.dirty:
            params.dirty = False
            app.save_state()
        app.loop_file.save()                           # Looper-Schleife, nur wenn geaendert
        if app.audio:                                  # zu viele Underruns: groesserer Puffer
            app.audio.check_underruns(app.engine.stats["underruns"], time.monotonic())
    log.info("Beende ...")
    if app.battery:
        app.battery.stop()
    if app.displays:
        app.displays.stop()
    if app.encoders:
        app.encoders.stop()
    if app.recorder:
        app.recorder.stop()
    if params.dirty:
        app.save_state()
    app.loop_file.save()
    if app.clock_out:
        app.clock_out.stop()
    if app.audio:
        app.audio.close()
    if app.midi:
        app.midi.stop()
    httpd.shutdown()
