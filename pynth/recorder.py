"""Mehrspur-Aufnahme: pro Spur eine WAV (Synth, jeder Eingang der Karte), 24 Bit, Rate des Streams.

Spielen geht vor Aufnehmen. Darum:
- Audio-Thread: Recorder.push(synth, indata) kopiert den Block nur in einen vorab angelegten
  Ringpuffer (numpy, RING_SECONDS lang). Kein Lock, kein I/O, keine Logs (#65). Ist der Ring voll
  (Karte haengt laenger als RING_SECONDS), faellt der Block aus der Aufnahme und wird gezaehlt;
  gespielt wird trotzdem.
- Ein eigener Thread (rec-writer) holt alle WRITE_INTERVAL s ab, wandelt in 24 Bit und schreibt
  die Dateien. Der WAV-Kopf wird alle HEADER_INTERVAL s nachgetragen: faellt der Strom aus, ist die
  Aufnahme bis kurz davor lesbar.
- start/stop/delete kommen aus HTTP-Threads -> _lock (nie im Audio-Thread).

Ablage: <daten>/recordings/<sitzung>/<sitzung>_synth.wav, ..._input-1.wav usw. (der Sitzungsname
steht in jedem Dateinamen, damit nichts kollidiert, wenn man mehrere in Ableton zieht).
WAV statt JSON: storage.save_json ist hier nicht passend, die Dateien sind reine Audio-Daten.

Eingaenge: nur mit Duplex-Stream (audiodev). Laeuft er noch ohne Eingang, oeffnet inputs() ihn beim
Start der Aufnahme einmal neu (kurz still), danach bleibt er so.
"""
from __future__ import annotations

import logging
import re
import shutil
import struct
import threading
import time
import wave
import zipfile
from pathlib import Path

import numpy as np

from .i18n import Msg

log = logging.getLogger("pynth.rec")

RING_SECONDS = 30.0          # so lange darf die SD-Karte haengen, ohne dass etwas fehlt
WRITE_INTERVAL = 0.1
HEADER_INTERVAL = 2.0
STATUS_INTERVAL = 1.0        # Laufzeit an die Web-UI
MIN_FREE = 512 * 1024 ** 2   # darunter stoppt die Aufnahme (System braucht auch Platz)
MAX_DATA = 0xFFFFFFFF - 64   # WAV-Grenze (4 GB): 24 Bit mono 48 kHz = ca. 8 Stunden
BYTES = 3                    # 24 Bit
NAME = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
FILE = re.compile(r"^[0-9A-Za-z_.-]{1,96}\.wav$")
CHUNK = 1024 * 1024


def wav_header(sr: int, frames: int) -> bytes:
    data = frames * BYTES
    return (b"RIFF" + struct.pack("<I", 36 + data) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, sr, sr * BYTES, BYTES, 24)
            + b"data" + struct.pack("<I", data))


def to_int24(x: np.ndarray) -> bytes:
    """float -1..1 -> 24 Bit little-endian (3 Byte pro Sample)."""
    i = (np.clip(x, -1.0, 1.0) * 8388607.0).astype("<i4")
    return i.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()


class Ring:
    """Ein Erzeuger (Audio-Thread), ein Verbraucher (rec-writer). w/r zaehlen Frames insgesamt;
    jeder Thread schreibt nur seinen Zaehler, also kein Lock noetig."""

    def __init__(self, frames: int, channels: int):
        self.buf = np.zeros((frames, channels), dtype=np.float32)
        self.size, self.channels = frames, channels
        self.w = 0
        self.r = 0
        self.lost = 0                # Frames, die nicht mehr in den Ring passten

    def push(self, synth: np.ndarray, inp) -> None:
        n = len(synth)
        if self.w - self.r + n > self.size:
            self.lost += n
            return
        buf, i = self.buf, self.w % self.size
        k = 0 if inp is None else min(self.channels - 1, inp.shape[1])
        a = min(n, self.size - i)
        for lo, hi, src in ((i, i + a, 0), (0, n - a, a)):     # zweites Stueck nur beim Umlauf
            if hi <= lo:
                continue
            m = hi - lo
            buf[lo:hi, 0] = synth[src:src + m]
            if k:
                buf[lo:hi, 1:1 + k] = inp[src:src + m, :k]
            if 1 + k < self.channels:
                buf[lo:hi, 1 + k:] = 0.0                       # Eingang fehlt gerade: Stille
        self.w += n

    def pull(self) -> np.ndarray | None:
        """Alles Neue als Kopie (rec-writer)."""
        w = self.w
        n = w - self.r
        if n <= 0:
            return None
        i = self.r % self.size
        a = min(n, self.size - i)
        out = self.buf[i:i + a].copy() if a == n else np.concatenate((self.buf[i:], self.buf[:n - a]))
        self.r = w
        return out


class Track:
    def __init__(self, path: Path, sr: int):
        self.path, self.sr, self.frames = path, sr, 0
        self.f = open(path, "wb")          # noqa: SIM115 - bleibt offen bis close()
        self.f.write(wav_header(sr, 0))
        self.f.flush()

    def write(self, x: np.ndarray):
        self.f.write(to_int24(x))
        self.frames += len(x)

    def header(self):
        pos = self.f.tell()
        self.f.seek(0)
        self.f.write(wav_header(self.sr, self.frames))
        self.f.seek(pos)
        self.f.flush()

    def close(self):
        self.header()
        self.f.close()


class Session:
    """Eine laufende Aufnahme: Ring, Dateien, Schreib-Thread."""

    def __init__(self, folder: Path, sr: int, inputs: int, on_end):
        self.folder, self.sr, self.inputs = folder, sr, inputs
        self.name = folder.name
        folder.mkdir(parents=True)
        names = ["synth"] + [f"input-{i + 1}" for i in range(inputs)]
        self.tracks = [Track(folder / f"{self.name}_{n}.wav", sr) for n in names]
        self.ring = Ring(int(RING_SECONDS * sr), len(self.tracks))
        self.started = time.time()
        self.error: Msg | None = None
        self._stop = threading.Event()
        self._on_end = on_end
        self.thread = threading.Thread(target=self._run, name="rec-writer", daemon=True)

    @property
    def seconds(self) -> float:
        return self.tracks[0].frames / self.sr

    def _drain(self):
        x = self.ring.pull()
        if x is None:
            return
        for c, t in enumerate(self.tracks):
            t.write(x[:, c])

    def _run(self):
        last_head = last_disk = time.monotonic()
        try:
            while not self._stop.wait(WRITE_INTERVAL):
                self._drain()
                now = time.monotonic()
                if now - last_head >= HEADER_INTERVAL:
                    last_head = now
                    for t in self.tracks:
                        t.header()
                if now - last_disk >= 5.0:
                    last_disk = now
                    if shutil.disk_usage(self.folder).free < MIN_FREE:
                        self.error = Msg("Karte fast voll, Aufnahme gestoppt")
                        break
                if self.tracks[0].frames * BYTES > MAX_DATA - CHUNK:
                    self.error = Msg("Aufnahme erreicht 4 GB pro Spur, gestoppt")
                    break
            time.sleep(WRITE_INTERVAL)       # letzter Block, den der Audio-Thread noch abgelegt hat
            self._drain()
        except OSError as e:
            log.exception("Aufnahme schreiben")
            self.error = Msg("Aufnahme abgebrochen: {err}", err=str(e))
        finally:
            for t in self.tracks:
                try:
                    t.close()
                except OSError:
                    log.exception("Aufnahme schliessen")
            if self.ring.lost:
                log.warning("Aufnahme %s: %.1f s fehlen (Karte zu langsam)", self.name, self.ring.lost / self.sr)
            log.info("Aufnahme %s fertig: %.1f s, %d Spuren", self.name, self.seconds, len(self.tracks))
            self._on_end(self)


class Download:
    def __init__(self, filename: str, size: int | None, write):
        self.filename, self.size, self.write = filename, size, write


class Recorder:
    """publish(info): Zustand an die Web-UI (aus normalen Threads). inputs(): wie viele Eingaenge
    der Stream gerade liefert (oeffnet bei Bedarf Duplex, siehe audiodev.AudioOut.open_inputs)."""

    def __init__(self, root: Path, samplerate: int, publish=lambda info: None, inputs=lambda: 0):
        self.root = Path(root)
        self.sr = int(samplerate)
        self.publish = publish
        self.inputs = inputs
        self.ring: Ring | None = None        # der Audio-Thread liest nur diesen Verweis
        self.session: Session | None = None
        self.error: Msg | None = None
        self.failed: BaseException | None = None
        self._lock = threading.Lock()
        self._stop_status = threading.Event()

    # --- Audio-Thread ---
    def push(self, synth, inp=None):
        ring = self.ring
        if ring is not None:
            ring.push(synth, inp)

    def fail(self, e: BaseException):
        """Fehler in push (Audio-Thread): Aufnahme aus, Spielen geht weiter. Gemeldet vom rec-writer."""
        self.ring = None
        self.failed = e

    # --- HTTP-Threads ---
    def start(self) -> dict:
        with self._lock:
            if self.session is None:
                n = 0
                try:
                    n = max(0, int(self.inputs() or 0))
                except Exception:
                    log.exception("Eingaenge fuer die Aufnahme")
                if shutil.disk_usage(self._root()).free < MIN_FREE:
                    self.error = Msg("Karte fast voll, Aufnahme gestoppt")
                else:
                    name = time.strftime("%Y-%m-%d_%H-%M-%S")
                    folder = self.root / name
                    i = 2
                    while folder.exists():
                        folder, i = self.root / f"{name}-{i}", i + 1
                    s = Session(folder, self.sr, n, self._ended)
                    self.session, self.error, self.failed = s, None, None
                    s.thread.start()
                    self.ring = s.ring
                    self._stop_status = threading.Event()
                    threading.Thread(target=self._status_loop, args=(s, self._stop_status),
                                     name="rec-status", daemon=True).start()
                    log.info("Aufnahme %s: Synth + %d Eingaenge, %d Hz", s.name, n, self.sr)
            info = self._info()
        self.publish(info)
        return info

    def stop(self) -> dict:
        with self._lock:
            s = self.session
            self.ring = None
        if s is not None:
            s._stop.set()
            s.thread.join(timeout=10)
        info = self.info()
        self.publish(info)
        return info

    def delete(self, name: str) -> dict:
        folder = self._folder(name)
        with self._lock:
            if self.session is not None and self.session.name == name:
                raise ValueError("Laufende Aufnahme erst stoppen")
            shutil.rmtree(folder)
            info = self._info()
        self.publish(info)
        return info

    def info(self) -> dict:
        with self._lock:
            return self._info()

    def download(self, path: str) -> Download | None:
        """/rec/<sitzung>.zip oder /rec/<sitzung>/<datei>.wav -> Download; sonst None (404)."""
        parts = path.removeprefix("/rec/").split("/")
        try:
            if len(parts) == 1 and parts[0].endswith(".zip"):
                folder = self._folder(parts[0][:-4], done=True)
                files = sorted(folder.glob("*.wav"))
                return Download(folder.name + ".zip", None, lambda out: _write_zip(out, folder.name, files))
            if len(parts) == 2 and FILE.match(parts[1]):
                f = self._folder(parts[0], done=True) / parts[1]
                if f.is_file():
                    return Download(f.name, f.stat().st_size, lambda out: _copy(f, out))
        except (KeyError, ValueError):
            pass
        return None

    # --- intern ---
    def _root(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    def _folder(self, name: str, done: bool = False) -> Path:
        name = str(name or "")
        folder = self.root / name
        if not NAME.match(name) or not folder.is_dir():
            raise KeyError(name)
        s = self.session
        if done and s is not None and s.name == name:
            raise ValueError("laeuft noch")
        return folder

    def _ended(self, s: Session):
        with self._lock:
            if self.session is s:
                self.session = None
                self.ring = None
                if s.error:
                    self.error = s.error
                elif self.failed is not None:
                    log.error("Fehler beim Ablegen der Aufnahme im Audio-Thread", exc_info=self.failed)
                    self.error = Msg("Aufnahme abgebrochen: {err}", err=str(self.failed))
                elif s.ring.lost:
                    self.error = Msg("{s} s fehlen in der Aufnahme (Karte zu langsam)",
                                     s=round(s.ring.lost / s.sr, 1))
            self._stop_status.set()
            info = self._info()
        self.publish(info)

    def _status_loop(self, s: Session, stop: threading.Event):
        while not stop.wait(STATUS_INTERVAL):
            if self.failed is not None and self.session is s:
                s._stop.set()                        # Fehler im Audio-Thread: rec-writer beendet
            self.publish(self.live())

    def live(self) -> dict:
        """Nur der laufende Teil (jede Sekunde), ohne die Liste von der Karte zu lesen."""
        s = self.session
        return {"live": True, "on": s is not None, "session": s.name if s else None,
                "seconds": round(s.seconds, 1) if s else 0, "tracks": len(s.tracks) if s else 0,
                "lost": round(s.ring.lost / s.sr, 1) if s else 0}

    def _info(self) -> dict:
        usage = shutil.disk_usage(self._root())
        s = self.session
        bps = self.sr * BYTES * (len(s.tracks) if s else 1 + max(0, self._guess_inputs()))
        return {**self.live(), "live": False, "error": self.error, "free": usage.free, "total": usage.total,
                "free_minutes": int(max(0, usage.free - MIN_FREE) / bps / 60),
                "sessions": self._list()}

    def _guess_inputs(self) -> int:
        """Fuer die Restzeit: so viele Spuren wie die letzte Aufnahme (ohne den Stream anzufassen)."""
        for d in sorted(self.root.iterdir(), reverse=True) if self.root.is_dir() else ():
            n = len(list(d.glob("*.wav"))) if d.is_dir() else 0
            if n:
                return n - 1
        return 0

    def _list(self) -> list[dict]:
        out = []
        for d in sorted((d for d in self.root.iterdir() if d.is_dir() and NAME.match(d.name)), reverse=True):
            files, secs, size = [], 0.0, 0
            for f in sorted(d.glob("*.wav")):
                st = f.stat().st_size
                size += st
                files.append({"name": f.name, "size": st})
                try:
                    with wave.open(str(f)) as w:
                        secs = max(secs, w.getnframes() / w.getframerate())
                except (OSError, EOFError, wave.Error):
                    pass
            out.append({"name": d.name, "files": files, "size": size, "seconds": round(secs, 1),
                        "running": self.session is not None and self.session.name == d.name})
        return out


def _copy(f: Path, out):
    with open(f, "rb") as src:
        while chunk := src.read(CHUNK):
            out.write(chunk)


def _write_zip(out, name: str, files: list[Path]):
    """Ohne Kompression (WAV wird kaum kleiner, und der Pi soll nicht rechnen), gestreamt."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for f in files:
            with open(f, "rb") as src, z.open(f"{name}/{f.name}", "w", force_zip64=True) as dst:
                while chunk := src.read(CHUNK):
                    dst.write(chunk)
