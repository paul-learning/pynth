"""Audio-Ausgang waehlen (audiodev.py): per Name statt Kartennummer, USB bevorzugt, Kanal-Fallback."""
import json

from pynth.audiodev import FAST, SAFE, STARTUP_GRACE, UNDERRUN_LIMIT, UNDERRUN_WINDOW, AudioOut, base_name, buffer_for, channel_options, pick

ONBOARD = [
    {"name": "bcm2835 Headphones: - (hw:0,0)", "max_output_channels": 8},
    {"name": "vc4-hdmi: MAI PCM i2s-hifi-0 (hw:2,0)", "max_output_channels": 2},
    {"name": "sysdefault", "max_output_channels": 128},
    {"name": "default", "max_output_channels": 128},
]
SCARLETT = {"name": "Scarlett 4i4 USB: Audio (hw:3,0)", "max_output_channels": 4, "max_input_channels": 4}


class FakeStream:
    latency = 0.02

    def __init__(self, device, ch, monitor=None, blocksize=None, latency=None):
        self.device, self.channels, self.monitor, self.closed = device, ch, monitor, False
        self.blocksize, self.latency_arg = blocksize, latency
        if monitor is not None:                 # wie sounddevice: Duplex-Stream meldet (Eingang, Ausgang)
            self.latency = (0.03, 0.02)

    def stop(self):
        pass

    def close(self):
        self.closed = True


def make(tmp_path, devices, accept=lambda dev, ch, mon: True, **kw):
    opened, scans = [], []

    def open_stream(dev, ch, monitor, blocksize, latency):
        if not accept(dev, ch, monitor):
            raise RuntimeError("Invalid number of channels")
        s = FakeStream(dev, ch, monitor, blocksize, latency)
        opened.append(s)
        return s
    info = {"audio": "aus"}
    out = AudioOut(tmp_path / "audio.json", open_stream, lambda: devices, lambda: scans.append(1), info, **kw)
    return out, opened, scans, info


def test_base_name_ohne_kartennummer():
    assert base_name(SCARLETT["name"]) == "Scarlett 4i4 USB: Audio"
    assert base_name("default") == "default"


def test_auto_bevorzugt_externe_karte_sonst_systemstandard():
    assert pick(ONBOARD, "auto") is None                       # wie bisher: Systemstandard
    assert pick(ONBOARD + [SCARLETT], "auto") == 4
    assert pick([SCARLETT] + ONBOARD, "auto") == 0              # Kartennummer egal


def test_wahl_per_name_oder_teilname_fehlt_dann_auto():
    devs = ONBOARD + [SCARLETT]
    assert pick(devs, "bcm2835 Headphones: -") == 0
    assert pick(devs, "scarlett") == 4
    assert pick(devs, "4") == 4                                 # --device 4 wie bisher
    assert pick(ONBOARD, "Scarlett 4i4 USB: Audio") is None     # abgezogen: Systemstandard


def test_channel_options():
    assert channel_options(1, 4) == [2, 1, 4]                   # mono zuerst als Stereo (DAC-HAT)
    assert channel_options(1, 2) == [2, 1]
    assert channel_options(2, 2) == [2]
    assert channel_options(1, 1) == [1]


def test_scarlett_nur_mit_allen_kanaelen(tmp_path):
    out, opened, _, info = make(tmp_path, ONBOARD + [SCARLETT], accept=lambda dev, ch, mon: dev != 4 or ch == 4)
    out.start()
    assert (opened[-1].device, opened[-1].channels) == (4, 4)
    assert info["audio"] == SCARLETT["name"] and info["channels"] == 4
    assert out.info()["error"] is None


def test_wahl_wird_gemerkt_und_umgeschaltet(tmp_path):
    out, opened, scans, info = make(tmp_path, ONBOARD + [SCARLETT])
    out.start()
    assert opened[-1].device == 4
    res = out.select("bcm2835 Headphones: -")
    assert opened[0].closed and opened[-1].device == 0 and scans == [1]
    assert res["choice"] == "bcm2835 Headphones: -" and res["auto"] == "Scarlett 4i4 USB: Audio"
    assert [d["name"] for d in res["devices"]] == ["bcm2835 Headphones: -", "vc4-hdmi: MAI PCM i2s-hifi-0",
                                                   "Scarlett 4i4 USB: Audio"]
    assert json.loads((tmp_path / "audio.json").read_text()) == {"device": "bcm2835 Headphones: -", "monitor": []}
    again, opened2, _, _ = make(tmp_path, ONBOARD + [SCARLETT])     # nach dem Neustart
    again.start()
    assert opened2[-1].device == 0


def test_karte_geht_nicht_dann_systemstandard_mit_meldung(tmp_path):
    out, opened, _, info = make(tmp_path, ONBOARD + [SCARLETT], accept=lambda dev, ch, mon: dev is None)
    out.start()
    assert opened[-1].device is None
    assert "Scarlett" in str(out.info()["error"])


def test_nichts_geht_select_meldet_statt_zu_werfen(tmp_path):
    out, _, _, info = make(tmp_path, ONBOARD, accept=lambda dev, ch, mon: False)
    res = out.select("auto")
    assert info["audio"] == "aus" and str(res["error"]) == "Kein Audio-Ausgang geht"


def test_mithoeren_je_eingang_gemerkt(tmp_path):
    out, opened, _, _ = make(tmp_path, ONBOARD + [SCARLETT])
    out.start()
    assert opened[-1].monitor is None and out.info()["inputs"] == 4
    res = out.set_monitor([2, 3])                               # Drum Machine an Eingang 3+4
    mon = opened[-1].monitor
    assert opened[-2].closed and mon.inputs == 4 and list(mon.gains) == [0, 0, 1, 1]
    assert res["monitor"] == [2, 3]
    n = len(opened)
    out.set_monitor([3])                                        # laeuft schon als Duplex: nicht neu oeffnen
    assert len(opened) == n and list(mon.gains) == [0, 0, 0, 1]
    out.set_monitor([])
    assert opened[-1].monitor is None and out.info()["monitor"] == []
    out.set_monitor([0])
    again, opened2, _, _ = make(tmp_path, ONBOARD + [SCARLETT])  # nach dem Neustart
    again.start()
    assert list(opened2[-1].monitor.gains) == [1, 0, 0, 0]


def test_mithoeren_geht_nicht_dann_nur_ausgang(tmp_path):
    out, opened, _, _ = make(tmp_path, ONBOARD + [SCARLETT], accept=lambda dev, ch, mon: mon is None)
    out.start()
    res = out.set_monitor([0])
    assert opened[-1].device == 4 and opened[-1].monitor is None
    assert str(res["error"]) == "Mithören geht mit dieser Karte nicht"


def test_karte_ohne_eingaenge_kein_mithoeren(tmp_path):
    out, opened, _, _ = make(tmp_path, ONBOARD)
    out.start()
    res = out.set_monitor([0, 1])
    assert opened[-1].monitor is None and res["inputs"] == 0 and res["monitor"] == []


def test_duplex_callback_mischt_angehakte_eingaenge():
    import numpy as np
    from types import SimpleNamespace
    from pynth.app import AudioReport, make_callback
    from pynth.audiodev import Monitor

    class Eng:
        def render(self, n):
            return np.full(n, 0.25, dtype=np.float32)
    mon = Monitor(4, [2])
    cb = make_callback(Eng(), 2, AudioReport(), mon)
    indata = np.zeros((8, 4), dtype=np.float32)
    indata[:, 2], indata[:, 0] = 0.5, 0.9                       # nur Eingang 3 ist angehakt
    out = np.zeros((8, 2), dtype=np.float32)
    cb(indata, out, 8, None, SimpleNamespace(output_underflow=False))
    assert np.allclose(out, 0.75)
    mon.set([0, 2])
    cb(indata, out, 8, None, SimpleNamespace(output_underflow=False))
    assert np.allclose(out, 1.0)                                # begrenzt statt uebersteuert


def test_duplex_latenz_ist_ein_paar(tmp_path):
    """sd.Stream (Duplex) meldet latency als (Eingang, Ausgang): Start darf daran nicht scheitern."""
    (tmp_path / "audio.json").write_text('{"device": "auto", "monitor": [0]}')
    out, opened, _, info = make(tmp_path, ONBOARD + [SCARLETT])
    out.start()
    assert opened[-1].monitor is not None and info["latency_ms"] == 20


DAC = {"name": "RPi DAC Pro: Pcm512x HiFi pcm512x-hifi-0 (hw:0,0)", "max_output_channels": 2}


def test_puffer_je_nach_karte():
    assert buffer_for(DAC["name"]) == FAST
    assert buffer_for(SCARLETT["name"]) == FAST
    assert buffer_for(ONBOARD[0]["name"]) == SAFE                # Kopfhoerer-Buchse wie bisher
    assert buffer_for(None) == SAFE                              # Systemstandard
    assert buffer_for(DAC["name"], 1024, "high") == (1024, "high")   # Kommandozeile geht vor
    assert buffer_for(DAC["name"], None, 0.05) == (FAST[0], 0.05)
    assert buffer_for(DAC["name"], safe=True) == SAFE            # nach Underruns


def test_dac_hat_startet_mit_kleinem_puffer_in_stereo(tmp_path):
    out, opened, _, info = make(tmp_path, [DAC] + ONBOARD, accept=lambda dev, ch, mon: ch == 2)
    out.start()
    s = opened[-1]
    assert (s.device, s.channels, s.blocksize, s.latency_arg) == (0, 2, *FAST)
    assert len(opened) == 1                                      # kein Fehlversuch mit mono
    assert info["blocksize"] == FAST[0]
    out.select("bcm2835 Headphones: -")                          # umschalten: wieder sicher
    assert (opened[-1].blocksize, opened[-1].latency_arg) == SAFE and info["blocksize"] == SAFE[0]


def test_puffer_von_der_kommandozeile_fuer_alle_karten(tmp_path):
    out, opened, _, _ = make(tmp_path, [DAC] + ONBOARD, blocksize=512, latency="high")
    out.start()
    assert (opened[-1].blocksize, opened[-1].latency_arg) == (512, "high")


def test_zu_viele_underruns_schalten_auf_sicheren_puffer(tmp_path):
    out, opened, _, _ = make(tmp_path, [DAC] + ONBOARD)
    out.start()
    t = STARTUP_GRACE
    assert not out.check_underruns(0, 0.0)
    assert not out.check_underruns(0, t)
    assert not out.check_underruns(UNDERRUN_LIMIT - 1, t + 30.0)     # noch unter der Grenze
    assert out.check_underruns(UNDERRUN_LIMIT, t + 40.0)
    assert (opened[-1].blocksize, opened[-1].latency_arg) == SAFE
    n = len(opened)
    assert not out.check_underruns(10 * UNDERRUN_LIMIT, t + 45.0)    # schon sicher: nicht nochmal
    assert len(opened) == n
    out.select("RPi DAC Pro")                                    # neue Wahl: wieder schnell
    assert (opened[-1].blocksize, opened[-1].latency_arg) == FAST


def test_vereinzelte_underruns_schalten_nicht(tmp_path):
    out, opened, _, _ = make(tmp_path, [DAC] + ONBOARD)
    out.start()
    for i in range(10):                                          # einer pro Fenster: bleibt schnell
        assert not out.check_underruns(i, i * (UNDERRUN_WINDOW + 1))
    assert len(opened) == 1


def test_underruns_beim_hochfahren_zaehlen_nicht(tmp_path):
    out, opened, _, _ = make(tmp_path, [DAC] + ONBOARD)
    out.start()
    out.check_underruns(0, 0.0)
    assert not out.check_underruns(5 * UNDERRUN_LIMIT, 15.0)          # Pi bootet noch: bleibt schnell
    assert not out.check_underruns(5 * UNDERRUN_LIMIT, STARTUP_GRACE)  # danach zaehlt nur Neues
    assert not out.check_underruns(5 * UNDERRUN_LIMIT + 1, STARTUP_GRACE + 5.0)
    assert len(opened) == 1 and opened[-1].latency_arg == FAST[1]
    assert out.check_underruns(6 * UNDERRUN_LIMIT, STARTUP_GRACE + 10.0)


def test_underruns_mit_puffer_von_der_kommandozeile_schalten_nicht(tmp_path):
    out, opened, _, _ = make(tmp_path, [DAC] + ONBOARD, latency="low")
    out.start()
    out.check_underruns(0, 0.0)
    assert not out.check_underruns(100, STARTUP_GRACE + 1.0)
