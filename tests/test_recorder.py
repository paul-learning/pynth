"""Mehrspur-Aufnahme (recorder.py): Ring im Audio-Thread, WAV pro Spur, Download, Loeschen."""
import io
import wave
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest
from test_audiodev import ONBOARD, SCARLETT, make

from pynth import recorder as rec_mod
from pynth.app import AudioReport, make_callback
from pynth.audiodev import AudioOut
from pynth.recorder import Recorder, Ring, to_int24


def _read(path):
    with wave.open(str(path)) as w:
        assert (w.getsampwidth(), w.getnchannels()) == (3, 1)
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.uint8).reshape(-1, 3)
        return w.getframerate(), raw


def _int24(raw):
    x = raw[:, 0].astype(np.int32) | (raw[:, 1].astype(np.int32) << 8) | (raw[:, 2].astype(np.int32) << 16)
    return np.where(x >= 1 << 23, x - (1 << 24), x)


def test_int24_vorzeichen_und_grenzen():
    x = np.array([0.0, 0.5, -0.5, 1.5, -1.5], dtype=np.float32)
    got = _int24(np.frombuffer(to_int24(x), dtype=np.uint8).reshape(-1, 3))
    assert list(got) == [0, 4194303, -4194303, 8388607, -8388607]


def test_ring_umlauf_fehlender_eingang_und_ueberlauf():
    r = Ring(10, 3)
    inp = np.ones((4, 2), dtype=np.float32) * 0.5
    for i in range(2):
        r.push(np.full(4, i, dtype=np.float32), inp)
    a = r.pull()
    assert a.shape == (8, 3) and list(a[:, 0]) == [0] * 4 + [1] * 4 and np.all(a[:, 1:] == 0.5)
    r.push(np.full(4, 2, dtype=np.float32), None)            # Stream gerade ohne Eingang: Stille
    r.push(np.full(4, 3, dtype=np.float32), inp[:, :1])       # nur ein Eingang
    b = r.pull()                                             # ueber das Ende des Rings
    assert list(b[:, 0]) == [2] * 4 + [3] * 4
    assert np.all(b[:4, 1:] == 0) and np.all(b[4:, 1] == 0.5) and np.all(b[4:, 2] == 0)
    for _ in range(3):
        r.push(np.zeros(4, dtype=np.float32), inp)           # dritter Block passt nicht mehr
    assert r.lost == 4 and len(r.pull()) == 8


def _session(tmp_path, inputs=2, blocks=20, n=256):
    rec = Recorder(tmp_path / "rec", 48000, inputs=lambda: inputs)
    info = rec.start()
    assert info["on"] and rec.ring is not None
    sig = np.sin(np.arange(blocks * n) / 10.0).astype(np.float32) * 0.8
    inp = np.stack([sig * 0.5, -sig], axis=1)
    for b in range(blocks):                                  # wie der Audio-Callback
        rec.push(sig[b * n:(b + 1) * n], inp[b * n:(b + 1) * n])
    info = rec.stop()
    return rec, info, sig


def test_aufnahme_eine_wav_pro_spur(tmp_path):
    rec, info, sig = _session(tmp_path)
    assert not info["on"] and len(info["sessions"]) == 1
    s = info["sessions"][0]
    assert [f["name"].split("_")[-1] for f in s["files"]] == ["input-1.wav", "input-2.wav", "synth.wav"]
    assert s["seconds"] == round(len(sig) / 48000, 1)
    folder = tmp_path / "rec" / s["name"]
    for name, want in (("synth", sig), ("input-1", sig * 0.5), ("input-2", -sig)):
        sr, raw = _read(folder / f"{s['name']}_{name}.wav")
        assert sr == 48000
        assert np.allclose(_int24(raw) / 8388607.0, want, atol=1e-6)
    assert rec.push(sig[:10]) is None and rec.ring is None    # nach Stopp: nichts mehr im Ring


def test_kopf_wird_waehrend_der_aufnahme_nachgetragen(tmp_path, monkeypatch):
    """Strom weg mitten in der Aufnahme: die WAV ist bis kurz davor lesbar."""
    monkeypatch.setattr(rec_mod, "HEADER_INTERVAL", 0.0)
    rec = Recorder(tmp_path / "rec", 44100)
    rec.start()
    rec.push(np.zeros(4410, dtype=np.float32))
    import time
    deadline = time.monotonic() + 5
    f = next((tmp_path / "rec").glob("*/*_synth.wav"))
    while time.monotonic() < deadline:
        try:
            with wave.open(str(f)) as w:
                if w.getnframes() == 4410:
                    break
        except (EOFError, wave.Error):
            pass
        time.sleep(0.05)
    else:
        pytest.fail("Kopf nicht nachgetragen")
    rec.stop()


def test_download_zip_und_einzeln_loeschen(tmp_path):
    rec, info, _ = _session(tmp_path, inputs=1)
    name = info["sessions"][0]["name"]
    buf = io.BytesIO()
    rec.download(f"/rec/{name}.zip").write(buf)
    with zipfile.ZipFile(buf) as z:
        assert sorted(z.namelist()) == [f"{name}/{name}_input-1.wav", f"{name}/{name}_synth.wav"]
        assert z.read(f"{name}/{name}_synth.wav") == (tmp_path / "rec" / name / f"{name}_synth.wav").read_bytes()
    one = rec.download(f"/rec/{name}/{name}_synth.wav")
    assert one.size == (tmp_path / "rec" / name / f"{name}_synth.wav").stat().st_size
    for bad in ("/rec/../x.zip", f"/rec/{name}/../../etc.wav", "/rec/gibtsnicht.zip", f"/rec/{name}/x.txt"):
        assert rec.download(bad) is None
    with pytest.raises(KeyError):
        rec.delete("../rec")
    assert rec.delete(name)["sessions"] == []
    assert not (tmp_path / "rec" / name).exists()


def test_laufende_aufnahme_nicht_loeschen_oder_laden(tmp_path):
    rec = Recorder(tmp_path / "rec", 48000)
    name = rec.start()["session"]
    assert rec.download(f"/rec/{name}.zip") is None
    with pytest.raises(ValueError):
        rec.delete(name)
    assert rec.info()["sessions"][0]["running"]
    rec.stop()


def test_callback_fehler_in_aufnahme_stoppt_nur_die_aufnahme(tmp_path):
    """Spielen geht vor: ein Fehler beim Ablegen darf den Ton nicht stumm schalten."""
    class Eng:
        def render(self, n):
            return np.full(n, 0.25, dtype=np.float32)

    rec = Recorder(tmp_path / "rec", 48000)
    rec.start()
    rec.ring.push = lambda *a: (_ for _ in ()).throw(RuntimeError("kaputt"))
    cb = make_callback(Eng(), 1, AudioReport(), None, rec)
    out = np.zeros((8, 1), dtype=np.float32)
    cb(out, 8, None, SimpleNamespace(output_underflow=False))
    assert np.allclose(out, 0.25) and rec.ring is None and rec.failed is not None
    rec.stop()


def test_duplex_callback_nimmt_synth_ohne_mithoeren_auf(tmp_path):
    from pynth.audiodev import Monitor

    class Eng:
        def render(self, n):
            return np.full(n, 0.25, dtype=np.float32)
    rec = Recorder(tmp_path / "rec", 48000, inputs=lambda: 4)
    rec.start()
    cb = make_callback(Eng(), 2, AudioReport(), Monitor(4, [0]), rec)
    indata = np.full((8, 4), 0.5, dtype=np.float32)
    out = np.zeros((8, 2), dtype=np.float32)
    cb(indata, out, 8, None, SimpleNamespace(output_underflow=False))
    x = rec.ring.pull()
    assert np.allclose(x[:, 0], 0.25) and np.allclose(x[:, 1:], 0.5)    # Synth-Spur ohne Mithoeren
    assert np.allclose(out, 0.75)
    rec.stop()


def test_audio_oeffnet_eingaenge_fuer_die_aufnahme_einmal(tmp_path):
    out, opened, _, _ = make(tmp_path, ONBOARD + [SCARLETT])
    out.start()
    assert opened[-1].monitor is None
    assert out.open_inputs() == 4
    mon = opened[-1].monitor
    assert opened[-2].closed and mon is not None and not mon.gains.any()    # Duplex, nichts mitgehoert
    n = len(opened)
    assert out.open_inputs() == 4 and len(opened) == n                     # zweite Aufnahme: kein Umschalten
    out.set_monitor([])                                                     # Haekchen weg: bleibt Duplex
    assert len(opened) == n and opened[-1].monitor is mon


def test_audio_ohne_eingaenge_nur_synth(tmp_path):
    out, opened, _, _ = make(tmp_path, ONBOARD)
    out.start()
    assert out.open_inputs() == 0 and opened[-1].monitor is None and len(opened) == 1
    assert isinstance(out, AudioOut)


def test_web_routen_aufnahme_und_download(tmp_path):
    import json
    import urllib.request

    from pynth.app import build_web
    from pynth.engine import Engine
    from pynth.params import ParamStore
    from pynth.presets import PresetStore
    from pynth.web import serve

    params = ParamStore()
    rec = Recorder(tmp_path / "rec", 48000)
    app = build_web(params.bus, params, Engine(params, 48000), PresetStore(tmp_path / "presets"), None, None,
                    {"audio": "aus"}, tmp_path / "pin.json", web_dir=tmp_path, recorder=rec)
    httpd = serve(app, "127.0.0.1", 0)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(path, data=None):
        req = urllib.request.Request(base + path, data=json.dumps(data or {}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    try:
        name = post("/api/rec/start")["session"]
        rec.push(np.zeros(4800, dtype=np.float32))
        assert post("/api/rec/stop")["sessions"][0]["seconds"] == 0.1
        with urllib.request.urlopen(f"{base}/rec/{name}.zip", timeout=5) as r:
            assert r.headers["Content-Disposition"] == f'attachment; filename="{name}.zip"'
            assert zipfile.ZipFile(io.BytesIO(r.read())).namelist() == [f"{name}/{name}_synth.wav"]
        with urllib.request.urlopen(f"{base}/rec/{name}/{name}_synth.wav", timeout=5) as r:
            assert r.headers["Content-Type"] == "audio/wav" and len(r.read()) == 44 + 4800 * 3
        with urllib.request.urlopen(base + "/api/rec", timeout=5) as r:
            assert json.loads(r.read())["free"] > 0
        assert post("/api/rec/delete", {"name": name})["sessions"] == []
    finally:
        httpd.shutdown()
