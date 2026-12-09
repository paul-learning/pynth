"""Pi als MIDI-Clock-Master (clockout.py, Looper.starts/since, Engine.transport)."""
import json

import pytest

from pynth import engine as engine_mod
from pynth.clockout import ALL, TICKS, ClockOut
from pynth.engine import Engine
from pynth.params import ParamStore

SR = 48000
BLOCK = 512
LAT = 0.02


class Rig:
    """Engine + ClockOut mit falscher Uhr: Audio-Bloecke im Takt der Soundkarte (drift = wie viel
    schneller die Systemuhr laeuft), der Clock-Thread fragt jede Millisekunde."""

    def __init__(self, tmp_path, monkeypatch, bpm=120, drift=1.0):
        self.t = 0.0
        monkeypatch.setattr(engine_mod.time, "monotonic", lambda: self.t)
        self.params = ParamStore()
        self.params.set("looper.bpm", bpm)
        self.params.set("looper.sync", "send")
        self.engine = Engine(self.params, SR)
        self.co = ClockOut(self.params, self.engine, tmp_path / "midi_out.json", latency=lambda: LAT)
        self.drift = drift
        self.next_block = 0.0
        self.sent: list[tuple[float, str]] = []
        self.run(0.05)                  # Clock laeuft schon (wie nach dem Start von pynth)
        self.sent.clear()

    def run(self, secs: float):
        end = self.t + secs
        while self.t < end:
            if self.t >= self.next_block:
                self.engine.render(BLOCK)
                self.next_block += BLOCK / SR * self.drift
            for k in self.co.step(self.t):
                self.sent.append((self.t, k))
            self.t += 0.001

    def ticks(self, since=0.0):
        return [t for t, k in self.sent if k == "clock" and t >= since]

    def kinds(self):
        return [k for _, k in self.sent if k != "clock"]


def test_clock_laeuft_im_tempo_auch_wenn_der_looper_steht(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch, bpm=120)
    r.run(2.0)
    ticks = r.ticks()
    assert r.kinds() == []                                  # kein Start ohne Looper
    assert len(ticks) == pytest.approx(2.0 * 2 * TICKS, abs=2)     # 120 BPM = 2 Schlaege/s


def test_play_sendet_start_und_tick_null_liegt_auf_der_eins(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch, bpm=100)
    r.run(0.3)
    r.engine.looper_cmd("play")
    t_play = r.t
    r.run(0.5)
    i = next(i for i, (_, k) in enumerate(r.sent) if k == "start")
    t_start, nxt = r.sent[i][0], r.sent[i + 1]
    assert nxt[1] == "clock" and nxt[0] == t_start          # direkt nach Start: Tick 0
    # Die Eins klingt im naechsten Block, plus Latenz der Soundkarte
    assert t_play + LAT <= t_start <= t_play + LAT + BLOCK / SR + 0.002
    r.engine.looper_cmd("stop")
    r.run(0.2)
    assert r.kinds() == ["start", "stop"]
    assert r.ticks(since=r.t - 0.1)                         # Clock laeuft weiter


def test_ticks_bleiben_am_looper_trotz_uhren_drift(tmp_path, monkeypatch):
    """Soundkarte 0,5 % langsamer als die Systemuhr: nach 20 s waeren das 0,2 Schlaege. Die Ticks
    folgen dem Looper, Tick n liegt bei Schlag n/24 (hoechstens ein paar ms daneben)."""
    r = Rig(tmp_path, monkeypatch, bpm=120, drift=1.005)
    r.engine.looper_cmd("play")
    r.run(20.0)
    lp = r.engine.looper
    ticks = r.ticks(since=next(t for t, k in r.sent if k == "start"))
    # Looper-Schlag beim letzten Tick, aus dem letzten Schnappschuss (wie der Clock-Thread)
    t, since, bpm, _, _ = r.engine.transport
    beat = since + (ticks[-1] - t - LAT) / (60.0 / bpm)
    assert lp.since > 39                                    # ~40 Schlaege, ueber das Schleifenende
    assert (len(ticks) - 1) / TICKS == pytest.approx(beat, abs=0.02)    # 0,02 Schlag = 10 ms


def test_play_waehrend_wiedergabe_startet_neu(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.engine.looper_cmd("play")
    r.run(0.5)
    r.engine.looper_cmd("play")                             # von vorn
    r.run(0.5)
    assert r.kinds() == ["start", "start"]


def test_erster_ton_nach_record_startet(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.engine.looper_cmd("record")
    r.run(0.2)
    assert r.kinds() == []                                  # wartet auf den ersten Ton
    r.engine.note_on(60, 100)
    r.run(0.2)
    assert r.kinds() == ["start"]
    r.engine.note_off(60)


def test_sync_aus_sendet_stop_und_dann_nichts(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.engine.looper_cmd("play")
    r.run(0.3)
    r.params.set("looper.sync", "off")
    r.run(0.3)
    n = len(r.sent)
    r.run(0.5)
    assert r.kinds() == ["start", "stop"] and len(r.sent) == n


def test_sync_midi_sendet_nichts(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.params.set("looper.sync", "midi")                     # Pi ist dann selbst Empfaenger
    r.engine.looper_cmd("play")
    r.run(0.5)
    assert r.sent == []


class FakePort:
    def __init__(self, name):
        self.name, self.got, self.closed = name, [], False

    def send(self, m):
        self.got.append(m)

    def close(self):
        self.closed = True


class FakeMido:
    def __init__(self, names):
        self.names, self.opened = names, {}

    def get_output_names(self):
        return list(self.names)

    def open_output(self, name):
        self.opened[name] = FakePort(name)
        return self.opened[name]


def test_ports_auswahl_gemerkt_und_nur_dorthin(tmp_path):
    params = ParamStore()
    params.set("looper.sync", "send")
    seen = []
    co = ClockOut(params, None, tmp_path / "midi_out.json", publish=seen.append)
    mido = FakeMido(["Midi Through:0", "TR-8S", "Keystep"])
    co.scan(mido)
    assert co.info()["ports"] == ["Keystep", "TR-8S"]       # nie an uns selbst / Midi Through
    co._msgs = {"clock": "c"}
    co._send(["clock"])
    assert mido.opened["TR-8S"].got == ["c"] and mido.opened["Keystep"].got == ["c"]
    co.select("TR-8S")
    co._send(["clock"])
    assert mido.opened["TR-8S"].got == ["c", "c"] and mido.opened["Keystep"].got == ["c"]
    assert json.loads((tmp_path / "midi_out.json").read_text()) == {"port": "TR-8S"}
    assert ClockOut(params, None, tmp_path / "midi_out.json").choice == "TR-8S"
    params.set("looper.sync", "off")                        # aus: Ausgaenge wieder zu
    co.scan(mido)
    assert co.ports == {} and mido.opened["TR-8S"].closed
    assert seen[-1]["ports"] == []


def test_ohne_datei_alle_ausgaenge(tmp_path):
    assert ClockOut(ParamStore(), None, tmp_path / "x.json").choice == ALL
