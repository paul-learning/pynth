"""Start:  python -m pynth            (Audio + MIDI + Web-UI auf Port 8080)

Weitere Modi:
  python -m pynth --list-devices     Audio-Geraete anzeigen
  python -m pynth --bench            CPU-Last pro Block messen (ohne Soundkarte)
  python -m pynth --render demo.wav  Kurze Demo als WAV rendern (ohne Soundkarte)
  python -m pynth --no-audio         Nur Web-UI + MIDI (zum UI-Testen am Laptop)
  python -m pynth --midi-monitor     Eingehende MIDI-Nachrichten anzeigen (Strg+C beendet)
  python -m pynth --set-pin          PIN fuer "Update" in der Web-UI setzen
"""
from __future__ import annotations

import time

T_START = time.monotonic()                  # vor den teuren Importen (numpy, C-Kern)

import os
import sys
import threading

NO_AUDIO_FLAGS = ("--no-audio", "--bench", "--render", "--midi-monitor", "--set-pin", "-h", "--help")


def _preload_audio():
    """sounddevice schon laden, waehrend numpy und der Rest importiert werden: PortAudio sucht beim
    Import die ALSA-Karten ab (C-Code, gibt den GIL frei), das laeuft so parallel zu den Importen.
    Ein Fehler hier ist egal: start_audio importiert dann selbst und meldet ihn."""
    try:
        import sounddevice  # noqa: F401
    except Exception:                        # noqa: BLE001 - z.B. kein PortAudio, siehe start_audio
        pass


if __name__ == "__main__" and not any(a.split("=")[0] in NO_AUDIO_FLAGS for a in sys.argv[1:]):
    os.environ.setdefault("SOUNDDEVICE_BACKEND", "alsa")      # wie app.import_sounddevice
    threading.Thread(target=_preload_audio, name="audio-import", daemon=True).start()

import argparse
import logging
import wave
from pathlib import Path

import numpy as np

try:                                         # C-Kern frueh laden: ohne ihn klare Meldung statt Traceback
    from . import fast  # noqa: F401
except RuntimeError as e:                    # fast.KernelMissing
    sys.exit(f"pynth: {e}")
from . import app
from .app import ROOT
from .datadir import default_dir, prepare
from .encoders import parse_units
from .gpio import parse_pins
from .oled import parse_buses
from .engine import Engine
from .leds import StatusLed
from .params import ParamStore
log = logging.getLogger("pynth")


def uptime() -> float | None:
    """Sekunden seit dem Booten des Pi (fuer die Startzeit-Messung im Log)."""
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def log_startup(stage: str, t_import: float):
    up = uptime()
    log.info("Startzeit %s: %.1f s nach Prozessstart (Importe %.1f s)%s", stage,
             time.monotonic() - T_START, t_import,
             f", {up:.1f} s nach dem Booten" if up is not None else "")


def parse_args():
    ap = argparse.ArgumentParser(prog="pynth", description="Raspberry-Pi-Synth")
    ap.add_argument("--samplerate", type=int, default=44100)
    ap.add_argument("--blocksize", type=int, default=None,
                    help="Samples pro Audio-Block (kleiner = weniger Latenz, mehr Underrun-Risiko). "
                         "Standard je nach Karte: 512 ueberall")
    ap.add_argument("--latency", default=None,
                    help="ALSA-Puffer: 'low', 'high' oder Sekunden (z.B. 0.03). Mehr = sicherer, aber traeger. "
                         "Standard je nach Karte: 'low' extern, 'high' eingebaut")
    ap.add_argument("--rt-prio", type=int, default=70,
                    help="Echtzeit-Prioritaet des Audio-Threads (SCHED_FIFO 1-95, 0 = aus)")
    ap.add_argument("--device", default=None, help="Audio-Geraet (Name oder Index, siehe --list-devices)")
    ap.add_argument("--channels", type=int, default=1, help="1 = mono, 2 = gleiches Signal auf beide Kanaele")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                    help="weiterer Name fuer die Web-UI (z.B. mein-synth.lan), mehrfach moeglich")
    ap.add_argument("--data", type=Path, default=None,
                    help="Ordner fuer Nutzerdaten (Standard ~/pynth-data oder PYNTH_DATA): eigene Presets, "
                         "state.json, controller.json, midi_map.json, pin.json")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--no-midi", action="store_true")
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--bench", action="store_true")
    ap.add_argument("--midi-monitor", action="store_true", help="eingehende MIDI-Nachrichten anzeigen")
    ap.add_argument("--set-pin", action="store_true", help="PIN fuer 'Update' in der Web-UI setzen")
    ap.add_argument("--render", type=Path, default=None)
    ap.add_argument("--preset", default=None, help="Preset beim Start laden")
    ap.add_argument("--led", default=None,
                    help="Status-LED unter /sys/class/leds (Standard: ACT bzw. led0, 'off' = keine)")
    ap.add_argument("--encoders", type=parse_units, default=None, metavar="BUS:ADR",
                    help="M5Stack 8-Encoder: Encoder 1, 2 als Bus:Adresse, z.B. 3:0x41,4:0x41 (Standard: "
                         "Bus 3 bzw. 1 und Bus 4, wenn eingerichtet, je 0x41; 'off' = aus). Ohne Einheit laeuft pynth normal")
    ap.add_argument("--i2c-bus", type=int, default=None,
                    help="I2C-Bus fuer Encoder ohne Bus in --encoders (Standard: 3, wenn eingerichtet, sonst 1)")
    ap.add_argument("--page-switches", type=parse_pins, default=None, metavar="GPIO",
                    help="Kippschalter fuer die Seite von Encoder 1, 2 als GPIO-Nummern, z.B. 4,17 (Standard; "
                         "zu = gruen, offen = rot; 'x,17' bzw. 'off' = Schalter auf der Einheit)")
    ap.add_argument("--displays", type=parse_buses, default=None, metavar="BUS",
                    help="OLEDs (SH1106, 0x3C) ueber Encoder 1, 2 als I2C-Busse, z.B. 5,6 (Standard: 5 und 6, "
                         "wenn eingerichtet; 'off' = aus). Ohne Display laeuft pynth normal")
    ap.add_argument("--battery", choices=("auto", "off"), default="auto",
                    help="Akku PiSugar 3 an I2C-Bus 1: Ladestand anzeigen, bei leerem Akku herunterfahren "
                         "(Standard: auto, 'off' = aus)")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap.parse_args()


def midi_monitor():
    import mido
    names = [n for n in mido.get_input_names() if not n.startswith(("Midi Through", "RtMidi"))]
    if not names:
        print("Kein MIDI-Eingang gefunden.")
        return
    ports = [mido.open_input(n) for n in names]
    print("Lausche auf:", ", ".join(names), "- Strg+C beendet")
    try:
        for port, msg in mido.ports.multi_receive(ports, yield_ports=True):
            if msg.type != "clock":
                print(f"{port.name[:24]:24s}  Kanal {getattr(msg, 'channel', -1) + 1:2d}  {msg}")
    except KeyboardInterrupt:
        pass


def bench(args):
    params = ParamStore()
    params.set("fx.delay", 0.5)
    params.set("fx.reverb_mix", 0.3)
    params.set("lfo.depth", 0.5)
    params.set("lfo.target", "filter")
    params.set("filter.env_amount", 0.5)        # Filter-Huellkurve mitmessen
    params.set("env.release", 10.0)            # Stimmen bleiben die ganze Messung ueber aktiv
    eng = Engine(params, args.samplerate)
    print("8 Stimmen, LFO aufs Filter, Delay + Hall. Last = Rechenzeit / Blockdauer, "
          "Spitze = langsamster Block (der entscheidet ueber Knackser)")
    for bs in (256, 512, 1024, 2048):
        for v in eng.voices:
            v.active = False
        for n in (48, 52, 55, 59, 62, 64, 67, 71):
            eng.note_on(n, 100)
        eng.render(bs)
        budget = bs / args.samplerate
        runs = max(50, int(2.0 / budget))      # ~2 s Audio pro Blockgroesse
        times = []
        for _ in range(runs):
            t0 = time.perf_counter()
            eng.render(bs)
            times.append(time.perf_counter() - t0)
        times.sort()
        mean = sum(times) / runs
        print(f"  blocksize {bs:5d} ({budget * 1000:4.1f} ms): {mean / budget * 100:4.0f}% Last, "
              f"Spitze {times[-1] / budget * 100:4.0f}%, "
              f"99% der Bloecke unter {times[int(runs * 0.99) - 1] / budget * 100:4.0f}%")


def render_demo(args, params):
    eng = Engine(params, args.samplerate)
    n, sr = args.blocksize or 512, args.samplerate
    chunks = []
    script = [(0.0, "on", [57, 60, 64]), (1.5, "off", [57, 60, 64]),
              (2.0, "on", [53, 57, 60, 65]), (3.5, "off", [53, 57, 60, 65]),
              (4.0, "on", [45]), (4.4, "off", [45]), (4.5, "on", [57]), (4.9, "off", [57])]
    total, t = 7.0, 0.0
    while t < total:
        for at, kind, notes in script:
            if t <= at < t + n / sr:
                for x in notes:
                    eng.note_on(x, 100) if kind == "on" else eng.note_off(x)
        chunks.append(eng.render(n))
        t += n / sr
    audio = np.concatenate(chunks)
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(args.render), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    print(f"{args.render}: {len(audio) / sr:.1f}s, Peak {np.max(np.abs(audio)):.2f}")


def main():
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    if args.list_devices:
        print(app.import_sounddevice().query_devices())
        return
    if args.bench:
        return bench(args)
    if args.midi_monitor:
        return midi_monitor()
    if args.set_pin:
        from .update import set_pin
        sys.exit(set_pin(prepare(args.data or default_dir(), ROOT) / "pin.json"))

    if args.render:
        _, _, params = app.load_params(args)
        return render_demo(args, params)

    t_import = time.monotonic() - T_START
    led = StatusLed(args.led)
    led.starting()
    try:
        app.run(app.build(args), led, lambda stage: log_startup(stage, t_import))
    except BaseException:
        led.error()
        raise
    led.restore()


if __name__ == "__main__":
    main()
