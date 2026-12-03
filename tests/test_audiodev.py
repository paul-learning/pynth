"""Audio-Ausgang waehlen (audiodev.py): per Name statt Kartennummer, USB bevorzugt, Kanal-Fallback."""
import json

from pynth.audiodev import AudioOut, base_name, channel_options, pick

ONBOARD = [
    {"name": "bcm2835 Headphones: - (hw:0,0)", "max_output_channels": 8},
    {"name": "vc4-hdmi: MAI PCM i2s-hifi-0 (hw:2,0)", "max_output_channels": 2},
    {"name": "sysdefault", "max_output_channels": 128},
    {"name": "default", "max_output_channels": 128},
]
SCARLETT = {"name": "Scarlett 4i4 USB: Audio (hw:3,0)", "max_output_channels": 4}


class FakeStream:
    latency = 0.02

    def __init__(self, device, ch):
        self.device, self.channels, self.closed = device, ch, False

    def stop(self):
        pass

    def close(self):
        self.closed = True


def make(tmp_path, devices, accept=lambda dev, ch: True, **kw):
    opened, scans = [], []

    def open_stream(dev, ch):
        if not accept(dev, ch):
            raise RuntimeError("Invalid number of channels")
        s = FakeStream(dev, ch)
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
    assert channel_options(1, 4) == [1, 2, 4]
    assert channel_options(2, 2) == [2]
    assert channel_options(1, 1) == [1]


def test_scarlett_nur_mit_allen_kanaelen(tmp_path):
    out, opened, _, info = make(tmp_path, ONBOARD + [SCARLETT], accept=lambda dev, ch: dev != 4 or ch == 4)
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
    assert json.loads((tmp_path / "audio.json").read_text()) == {"device": "bcm2835 Headphones: -"}
    again, opened2, _, _ = make(tmp_path, ONBOARD + [SCARLETT])     # nach dem Neustart
    again.start()
    assert opened2[-1].device == 0


def test_karte_geht_nicht_dann_systemstandard_mit_meldung(tmp_path):
    out, opened, _, info = make(tmp_path, ONBOARD + [SCARLETT], accept=lambda dev, ch: dev is None)
    out.start()
    assert opened[-1].device is None
    assert "Scarlett" in str(out.info()["error"])


def test_nichts_geht_select_meldet_statt_zu_werfen(tmp_path):
    out, _, _, info = make(tmp_path, ONBOARD, accept=lambda dev, ch: False)
    res = out.select("auto")
    assert info["audio"] == "aus" and str(res["error"]) == "Kein Audio-Ausgang geht"
