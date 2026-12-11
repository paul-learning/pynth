"""Audio-Ausgang waehlen: Soundkarten auflisten, per Name merken, im Betrieb umschalten.

Gemerkt wird der Name ohne Kartennummer ("Scarlett 4i4 USB: Audio"), denn die Nummer
(hw:3,0) wechselt je nach Steckreihenfolge. Die Wahl steht in audio.json im Nutzerdaten-Ordner.

"auto" (Standard): die erste externe Karte (USB, DAC-HAT), sonst der Systemstandard wie bisher.
Eingebaut sind bcm2835 (Kopfhoerer-Buchse) und HDMI, die zaehlen nicht als extern.

Kanaele: manche Karten nehmen nur ihre volle Kanalzahl an (die Scarlett 4i4 hat 4 Ausgaenge,
ein DAC-HAT nur Stereo). Darum der Reihe nach: --channels (mono zuerst als Stereo, das geht fast
ueberall), dann 2, dann alle Ausgaenge der Karte; das Signal liegt auf allen Kanaelen.

Puffer (Latenz): externe Karten (DAC-HAT ueber I2S, USB-Interface) laufen mit FAST (512 Samples,
ALSA-Puffer "low"), eingebaute Ausgaenge und der Systemstandard mit SAFE (512, "high") wie bisher.
256 Samples (5,8 ms) waren zu knapp: haelt ein anderer Thread den GIL ein paar ms, reisst der Block
(Underruns auf dem Pi mit DAC Pro). Kommen trotzdem Underruns (UNDERRUN_LIMIT in UNDERRUN_WINDOW s),
schaltet check_underruns() die Karte bis zum naechsten Start auf SAFE (kurz still). In den ersten
STARTUP_GRACE s nach dem Start zaehlen Underruns nicht: der Pi bootet da oft noch (WLAN, Dienste),
und ein paar Knackser beim Hochfahren sollen nicht bis zum Neustart die Latenz verdoppeln.
--blocksize/--latency auf der Kommandozeile gelten fuer alle und schalten nichts um.

Mithoeren: Eingaenge der gewaehlten Karte (z.B. Drum Machine an der Scarlett) mischt pynth in den
Ausgang, pro Eingang ein Haekchen (gemerkt in audio.json). Dafuer laeuft der Stream dann als
Duplex (Ein- und Ausgang). Die Haekchen aendern nur Monitor.gains, das der Callback pro Block
einmal liest (kein Lock im Audio-Thread). Latenz: etwa ein Block mehr als der Synth selbst.

Aufnahme (recorder.py): open_inputs() schaltet auf Duplex, auch ohne Haekchen (gains alle 0).

Threads: select/rescan/set_monitor kommen aus HTTP-Threads, start/close aus der Hauptschleife -> _lock.
Der Audio-Callback selbst bleibt davon unberuehrt (#65).
"""
from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

import numpy as np

from .i18n import Msg
from .storage import load_json, save_json

log = logging.getLogger("pynth.audio")

AUTO = "auto"
BUILTIN = ("bcm2835", "hdmi")          # eingebaute Ausgaenge: nur, wenn nichts anderes da ist
SAFE = (512, "high")                   # eingebaut (Kopfhoerer-Buchse, HDMI) und Systemstandard
FAST = (512, "low")                    # externe Karte: DAC-HAT, USB-Interface
UNDERRUN_LIMIT = 5                     # so viele Underruns ...
UNDERRUN_WINDOW = 60.0                 # ... in so vielen Sekunden: auf SAFE umschalten
STARTUP_GRACE = 60.0                   # so lange nach dem Start zaehlen Underruns nicht (Pi bootet noch)
_HW = re.compile(r"\s*\(hw:\d+,\d+\)\s*$")


def base_name(name: str) -> str:
    """'Scarlett 4i4 USB: Audio (hw:3,0)' -> 'Scarlett 4i4 USB: Audio' (ohne Kartennummer)."""
    return _HW.sub("", name).strip()


def outputs(devices) -> list[tuple[int, dict]]:
    """Echte Ausgaenge (ALSA hw-Geraete) aus sd.query_devices(): [(index, geraet)]."""
    return [(i, d) for i, d in enumerate(devices)
            if d.get("max_output_channels", 0) > 0 and _HW.search(d.get("name", ""))]


def is_builtin(name: str) -> bool:
    return any(b in name.lower() for b in BUILTIN)


def pick(devices, choice: str | None) -> int | None:
    """Index des Geraets fuer die Wahl; None = Systemstandard.
    Wahl: genauer Name, sonst Teil des Namens (z.B. 'Scarlett'); fehlt das Geraet: wie auto."""
    outs = outputs(devices)
    if choice and choice != AUTO:
        c = choice.strip().lower()
        if c.isdigit() and any(i == int(c) for i, _ in outs):     # alter Stil: --device 1
            return int(c)
        for exact in (True, False):
            for i, d in outs:
                n = base_name(d["name"]).lower()
                if (n == c) if exact else (c in n):
                    return i
    for i, d in outs:
        if not is_builtin(d["name"]):
            return i
    return None


def buffer_for(name: str | None, blocksize: int | None = None, latency=None, safe: bool = False) -> tuple:
    """(blocksize, latency) fuer ein Geraet (None = Systemstandard). Vorgaben aus der Kommandozeile
    gehen vor, sonst FAST fuer externe Karten und SAFE fuer eingebaute (oder nach Underruns: safe)."""
    auto = FAST if name is not None and not is_builtin(name) and not safe else SAFE
    return (blocksize or auto[0], latency if latency is not None else auto[1])


def channel_options(requested: int, max_out: int) -> list[int]:
    """Kanalzahlen zum Ausprobieren, z.B. (1, 4) -> [2, 1, 4]. Mono zuerst als Stereo, weil viele
    Karten (DAC-HAT) nur Stereo annehmen; das Signal liegt ohnehin auf allen Kanaelen."""
    res = []
    first = (2, 1) if requested == 1 and max_out >= 2 else (requested,)
    for c in (*first, 2, max_out):
        if 1 <= c <= max(max_out, 1) and c not in res:
            res.append(c)
    return res


class Monitor:
    """Mithoeren: gains[i] = Anteil von Eingang i im Ausgang. Der Audio-Callback liest nur gains."""

    def __init__(self, inputs: int, enabled=()):
        self.inputs = inputs
        self.gains = np.zeros(inputs, dtype=np.float32)
        self.set(enabled)

    def set(self, enabled):
        g = np.zeros(self.inputs, dtype=np.float32)
        for i in enabled:
            if 0 <= i < self.inputs:
                g[i] = 1.0
        self.gains = g                      # ein Tausch, der Callback sieht alt oder neu


class AudioOut:
    """Haelt den sounddevice-Stream und oeffnet ihn bei einer neuen Wahl neu.

    open_stream(device, channels, monitor, blocksize, latency) -> Stream (gestartet), wirft bei Fehler.
    monitor: None (nur Ausgang) oder Monitor (Duplex mit monitor.inputs Eingaengen).
    query() -> Geraeteliste wie sd.query_devices(); rescan() liest die Karten neu (nur ohne offenen Stream)."""

    def __init__(self, file: Path, open_stream, query, rescan, audio_info: dict, channels: int = 1,
                 device_arg: str | None = None, blocksize: int | None = None, latency=None):
        self.file = Path(file)
        self._open_stream, self._query, self._rescan = open_stream, query, rescan
        self.audio_info = audio_info
        self.channels = channels
        self.blocksize, self.latency = blocksize, latency      # None: je nach Karte (buffer_for)
        self.safe = False                   # nach zu vielen Underruns: SAFE bis zum Neustart
        self.buffer: tuple | None = None    # (blocksize, latency) des laufenden Streams
        self._underruns: list = []          # [(Zeit, Zaehlerstand)] im Fenster UNDERRUN_WINDOW
        self._first_check: float | None = None    # erster check_underruns (Start), fuer STARTUP_GRACE
        st = load_json(self.file)
        saved = st.get("device") if isinstance(st, dict) else None
        self.choice = str(saved) if saved else (device_arg or AUTO)
        mon = st.get("monitor") if isinstance(st, dict) else None
        self.monitored = sorted({int(i) for i in mon if isinstance(i, int)}) if isinstance(mon, list) else []
        self.want_inputs = False            # Aufnahme braucht die Eingaenge: Duplex auch ohne Mithoeren
        self.monitor: Monitor | None = None
        self.inputs = 0                     # Eingaenge der laufenden Karte
        self.stream = None
        self.devices: list = []
        self.error: Msg | None = None
        self._lock = threading.Lock()

    # --- Ablauf ---
    def start(self):
        with self._lock:
            if not self._reopen(rescan=False):
                raise RuntimeError("Audio konnte nicht starten")

    def close(self):
        with self._lock:
            self._close()

    def select(self, choice: str) -> dict:
        choice = str(choice or AUTO).strip() or AUTO
        with self._lock:
            self.choice = choice
            self.safe = False                  # andere Karte: wieder mit FAST versuchen
            self._save()
            self._reopen(rescan=True)
            return self._info()

    def rescan(self) -> dict:
        """Karten neu suchen (z.B. Scarlett erst nach dem Start eingesteckt). Kurz still."""
        with self._lock:
            self._reopen(rescan=True)
            return self._info()

    def set_monitor(self, inputs) -> dict:
        """Mithoeren: Liste der Eingaenge (0 = Eingang 1). Ein/Aus oeffnet den Stream neu (kurz still)."""
        enabled = sorted({int(i) for i in inputs if 0 <= int(i) < 64})
        with self._lock:
            self.monitored = enabled
            self._save()
            want = self.inputs > 0 and (self.want_inputs or any(i < self.inputs for i in enabled))
            if want and self.monitor is not None:
                self.monitor.set(enabled)          # laeuft schon als Duplex: nur Haekchen
            elif want or self.monitor is not None:
                self._reopen(rescan=False)
            return self._info()

    def open_inputs(self) -> int:
        """Aufnahme (recorder.py): Eingaenge der Karte liefern. Laeuft der Stream noch ohne Eingang,
        einmal als Duplex neu oeffnen (kurz still); danach bleibt er so. -> Zahl der Eingaenge im Stream."""
        with self._lock:
            if not self.want_inputs:
                self.want_inputs = True
                if self.monitor is None and self.inputs > 0:
                    self._reopen(rescan=False)
            return self.monitor.inputs if self.monitor is not None else 0

    def info(self) -> dict:
        with self._lock:
            return self._info()

    def check_underruns(self, count: int, now: float) -> bool:
        """Aus der Hauptschleife (alle paar s): count = Underruns seit Start (engine.stats).
        Zu viele im Fenster und der Stream laeuft mit FAST: auf SAFE umschalten. -> True, wenn umgeschaltet."""
        with self._lock:
            hist = self._underruns
            if self._first_check is None:
                self._first_check = now
            if now - self._first_check < STARTUP_GRACE:     # Pi bootet noch: nicht zaehlen
                hist[:] = [(now, count)]
                return False
            hist.append((now, count))
            while hist and hist[0][0] < now - UNDERRUN_WINDOW:
                hist.pop(0)
            fixed = self.blocksize is not None or self.latency is not None     # Kommandozeile
            if fixed or self.buffer != FAST or self.stream is None or count - hist[0][1] < UNDERRUN_LIMIT:
                return False
            log.warning("%d Underruns in %.0f s mit %d Samples/%s: schalte auf %d/%s",
                        count - hist[0][1], now - hist[0][0], *FAST, *SAFE)
            self.safe = True
            self._reopen(rescan=False)
            return True

    # --- intern, nur mit _lock ---
    def _save(self):
        save_json(self.file, {"device": self.choice, "monitor": self.monitored})

    def _close(self):
        if self.stream is not None:
            s, self.stream = self.stream, None
            try:
                s.stop()
                s.close()
            except Exception:              # noqa: BLE001 - z.B. Karte schon abgezogen
                log.exception("Audio-Stream schliessen")

    def _reopen(self, rescan: bool) -> bool:
        self._close()
        if rescan:
            try:
                self._rescan()
            except Exception:              # noqa: BLE001 - dann eben die alte Liste
                log.exception("Soundkarten neu suchen")
        self.devices = list(self._query())
        idx = pick(self.devices, self.choice)
        self.error = None
        tries = [idx] if idx is None else [idx, None]       # Fallback: Systemstandard
        self.monitor, self.inputs = None, 0
        for dev in tries:
            maxc = self.devices[dev]["max_output_channels"] if dev is not None else 2
            bs, lat_arg = buffer_for(self.devices[dev]["name"] if dev is not None else None,
                                     self.blocksize, self.latency, self.safe)
            n_in = int(self.devices[dev].get("max_input_channels", 0)) if dev is not None else 0
            want = n_in > 0 and (self.want_inputs or any(i < n_in for i in self.monitored))
            monitors = [Monitor(n_in, self.monitored), None] if want else [None]
            for mon, ch in [(m, c) for m in monitors for c in channel_options(self.channels, maxc)]:
                try:
                    self.stream = self._open_stream(dev, ch, mon, bs, lat_arg)
                except Exception as e:     # noqa: BLE001 - naechste Kanalzahl / ohne Eingang / Systemstandard
                    log.warning("Audio-Geraet %s mit %d Kanaelen%s geht nicht: %s",
                                dev if dev is None else self.devices[dev]["name"], ch,
                                f" und {mon.inputs} Eingaengen" if mon else "", e)
                    continue
                self.monitor, self.inputs = mon, n_in
                self.buffer = (bs, lat_arg)
                self._underruns.clear()                 # neuer Stream: neu zaehlen
                real = dev if dev is not None else getattr(self.stream, "device", None)
                name = (self.devices[real]["name"] if isinstance(real, int) and 0 <= real < len(self.devices)
                        else "Systemstandard")
                self.audio_info["audio"] = name
                self.audio_info["channels"] = ch
                self.audio_info["blocksize"] = bs
                lat = self.stream.latency       # Duplex-Stream: (Eingang, Ausgang)
                lat = float(lat[-1] if isinstance(lat, (tuple, list)) else lat)
                self.audio_info["latency_ms"] = round(lat * 1000)
                if dev != idx:
                    self.error = Msg("{name} geht nicht, spiele über den Systemstandard",
                                     name=base_name(self.devices[idx]["name"]))
                elif want and mon is None and self.monitored:
                    self.error = Msg("Mithören geht mit dieser Karte nicht")
                log.info("Audio laeuft: %s, %d Kanaele, Block %d, Ausgabe-Latenz %.0f ms",
                         name, ch, bs, lat * 1000)
                return True
        self.audio_info["audio"] = "aus"
        self.error = Msg("Kein Audio-Ausgang geht")
        return False

    def _info(self) -> dict:
        auto = pick(self.devices, AUTO)
        return {
            "choice": self.choice,
            "current": base_name(str(self.audio_info.get("audio") or "")) or None,
            "channels": self.audio_info.get("channels"),
            "inputs": self.inputs,                       # Eingaenge der laufenden Karte (0 = keine)
            "monitor": [i for i in self.monitored if i < self.inputs] if self.monitor else [],
            "auto": base_name(self.devices[auto]["name"]) if auto is not None else None,
            "devices": [{"name": base_name(d["name"]), "builtin": is_builtin(d["name"]),
                         "channels": d["max_output_channels"]} for _, d in outputs(self.devices)],
            "error": self.error,
        }
