"""Bluetooth-MIDI (btmidi.py, deploy/btconf.py): Geraete aus BlueZ lesen, koppeln, main.conf."""
import importlib.util
import json
import time
from pathlib import Path

import pytest

from pynth import btmidi, midiports

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("btconf", ROOT / "deploy" / "btconf.py")
btconf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(btconf)

LPK = "LPK25 Wireless:LPK25 Wireless Bluetooth 129:0"
LPK_PATH = "/org/bluez/hci0/dev_D4_F5_13_00_11_22"


def _v(t, d):
    return {"type": t, "data": d}


def objects(lpk=None, powered=True):
    """So sieht `busctl --json=short call org.bluez / ...GetManagedObjects` aus."""
    dev = {"Address": _v("s", "D4:F5:13:00:11:22"), "Name": _v("s", "LPK25 Wireless"),
           "Alias": _v("s", "LPK25 Wireless"), "Paired": _v("b", False), "Trusted": _v("b", False),
           "Connected": _v("b", False), "RSSI": _v("n", -60),
           "UUIDs": _v("as", ["00001800-0000-1000-8000-00805f9b34fb", btmidi.MIDI_UUID.upper()])}
    dev.update({k: _v("b", v) for k, v in (lpk or {}).items()})
    return json.dumps({"type": "a{oa{sa{sv}}}", "data": [{
        "/org/bluez": {"org.bluez.AgentManager1": {}},
        "/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": _v("b", powered), "Discovering": _v("b", False)}},
        LPK_PATH: {"org.bluez.Device1": dev},
        "/org/bluez/hci0/dev_AA_AA_AA_AA_AA_AA": {"org.bluez.Device1": {   # Kopfhoerer, kein MIDI
            "Address": _v("s", "AA:AA:AA:AA:AA:AA"), "Name": _v("s", "Kopfhoerer"),
            "UUIDs": _v("as", ["0000110b-0000-1000-8000-00805f9b34fb"]), "RSSI": _v("n", -40)}},
        "/org/bluez/hci0/dev_CC_CC_CC_CC_CC_CC": {"org.bluez.Device1": {   # namenloser Funk-Baken
            "Address": _v("s", "CC:CC:CC:CC:CC:CC"), "RSSI": _v("n", -30)}},
        "/org/bluez/hci0/dev_BB_BB_BB_BB_BB_BB": {"org.bluez.Device1": {
            "Address": _v("s", "BB:BB:BB:BB:BB:BB"), "Paired": _v("b", True), "Connected": _v("b", True),
            "UUIDs": _v("as", [btmidi.MIDI_UUID])}},
    }]})


def test_geraete_mit_namen_midi_und_verbundene_zuerst():
    adapter, devs = btmidi.parse_objects(objects())
    assert adapter == {"path": "/org/bluez/hci0", "powered": True, "discovering": False}
    # ohne Name: Adresse; Kopfhoerer (kein MIDI) hinten, namenlose Baken gar nicht
    assert [d["name"] for d in devs] == ["BB:BB:BB:BB:BB:BB", "LPK25 Wireless", "Kopfhoerer"]
    assert [d["midi"] for d in devs] == [True, True, False]
    lpk = devs[1]
    assert lpk["path"] == LPK_PATH and lpk["rssi"] == -60 and not lpk["paired"]
    assert btmidi.parse_objects("") == (None, [])
    assert btmidi.parse_objects('{"type": "a{oa{sa{sv}}}", "data": [{}]}') == (None, [])


def test_port_anzeige_bluetooth():
    assert midiports.is_bluetooth(LPK) and midiports.usable(LPK)
    assert str(midiports.label(LPK)) == "LPK25 Wireless (Bluetooth)"
    assert not midiports.is_bluetooth("Keystep 37:Keystep 37 MIDI 1 24:0")
    assert not midiports.is_bluetooth("Bluetooth 20:0")


class _Res:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


class FakeBluez:
    """Ersetzt subprocess fuer Bluetooth: merkt sich Aufrufe, Zustand wie bluetoothd."""

    def __init__(self, pair_ok=True, connect_ok=True, powered=True):
        self.calls, self.state, self.powered = [], {}, powered
        self.pair_ok, self.connect_ok = pair_ok, connect_ok

    def __call__(self, args, timeout=0):
        self.calls.append(args)
        if "GetManagedObjects" in args:
            return _Res(0, objects(self.state, self.powered))
        if args[:2] == ["busctl", "set-property"]:
            if args[-3] == "Powered":
                self.powered = True
            else:
                self.state[args[-3]] = True
            return _Res()
        if args[0] == "bluetoothctl" and "pair" in args:
            if self.pair_ok:
                self.state["Paired"] = True
                return _Res(0, "Pairing successful\n")
            return _Res(1, "Failed to pair: org.bluez.Error.AuthenticationFailed\n")
        if args[-1] == "Connect":
            if self.connect_ok:
                self.state["Connected"] = True
                return _Res()
            return _Res(1, err="Call failed: Device not available\n")
        return _Res()


def _wait(b):
    for _ in range(200):
        if b.busy is None and b.last and getattr(b, "seen", [{}])[-1].get("busy", 1) is None:
            return b.last
        time.sleep(0.01)
    raise AssertionError("Bluetooth-Aktion endet nicht")


@pytest.fixture
def bt(monkeypatch, tmp_path):
    seen = []
    b = btmidi.Bluetooth(on_change=seen.append, conf=str(tmp_path / "main.conf"))
    monkeypatch.setattr(btmidi.shutil, "which", lambda n: "/usr/bin/" + n)
    b.seen = seen
    return b


def test_verbinden_koppelt_vertraut_verbindet(bt, monkeypatch):
    fake = FakeBluez(powered=False)
    monkeypatch.setattr(bt, "_run", fake)
    assert bt.connect("d4:f5:13:00:11:22") is True
    assert str(_wait(bt)["msg"]) == "Verbunden mit LPK25 Wireless" and bt.last["ok"]
    assert fake.powered and fake.state == {"Paired": True, "Trusted": True, "Connected": True}
    assert any(a[0] == "bluetoothctl" and "pair" in a and "NoInputNoOutput" in a for a in fake.calls)
    assert bt.seen[0]["busy"] and bt.seen[-1]["busy"] is None          # Web-UI sieht Anfang und Ende
    st = bt.status()
    assert st["available"] and st["powered"] and not st["setup"]
    assert st["devices"][1]["connected"] and "path" not in st["devices"][0]


def test_koppeln_geht_nicht_verbindet_trotzdem(bt, monkeypatch):
    """Manche BLE-MIDI-Geraete koppeln nicht (kein Bonding): verbinden und vertrauen reicht."""
    fake = FakeBluez(pair_ok=False)
    monkeypatch.setattr(bt, "_run", fake)
    bt.connect("D4:F5:13:00:11:22")
    assert _wait(bt)["ok"] and fake.state == {"Trusted": True, "Connected": True}


def test_verbinden_fehlgeschlagen_meldet_grund(bt, monkeypatch):
    monkeypatch.setattr(bt, "_run", FakeBluez(connect_ok=False))
    bt.connect("D4:F5:13:00:11:22")
    last = _wait(bt)
    assert not last["ok"] and str(last["msg"]).endswith("Call failed: Device not available")


def test_unbekannt_und_ungueltig(bt, monkeypatch):
    monkeypatch.setattr(bt, "_run", FakeBluez())
    with pytest.raises(ValueError):
        bt.connect("D4:F5:13:00:11")
    with pytest.raises(ValueError):
        bt.forget("D4:F5:13:00:11:22; rm -rf /")
    bt.connect("11:22:33:44:55:66")                                      # nicht (mehr) in Reichweite
    assert _wait(bt) == {"ok": False, "msg": btmidi.MSG_NOT_FOUND}


def test_lpk25_ohne_midi_dienst_beim_suchen_wird_gelistet():
    """Das LPK25 Wireless zeigt den MIDI-Dienst erst nach dem Verbinden: trotzdem in der Liste."""
    text = objects().replace(btmidi.MIDI_UUID.upper(), "0000180a-0000-1000-8000-00805f9b34fb")
    _, devs = btmidi.parse_objects(text)
    assert "LPK25 Wireless" in [d["name"] for d in devs]


def test_unerwarteter_fehler_gibt_knopf_wieder_frei(bt, monkeypatch):
    def kaputt(args, timeout=0):
        if "GetManagedObjects" in args:
            return _Res(0, objects())
        raise RuntimeError("kaputt")
    monkeypatch.setattr(bt, "_run", kaputt)
    assert bt.scan() is True
    assert _wait(bt)["ok"] is False and bt.busy is None


def test_nur_eine_aktion_gleichzeitig(bt, monkeypatch):
    monkeypatch.setattr(bt, "_run", FakeBluez())
    bt.busy = "laeuft"
    assert bt.scan() is False


def test_vergessen_ruft_remove_device(bt, monkeypatch):
    fake = FakeBluez()
    monkeypatch.setattr(bt, "_run", fake)
    bt.forget("D4:F5:13:00:11:22")
    assert _wait(bt)["ok"]
    assert ["RemoveDevice", "o", LPK_PATH] == fake.calls[-2][-3:]       # danach: Status fuer die UI


def test_ohne_bluetooth(bt, monkeypatch):
    monkeypatch.setattr(bt, "_run", lambda args, timeout=0: _Res(1, err="Failed to connect to bus"))
    st = bt.status()
    assert st["available"] is False and st["devices"] == []
    with pytest.raises(ValueError):
        bt.connect("D4:F5:13:00:11:22")


NEW = """[General]
#Name = BlueZ

[LE]
# LE default connection parameters.
#MinConnectionInterval=
#MaxConnectionInterval=
#ConnectionLatency=
#ConnectionSupervisionTimeout=

[Policy]
# AutoEnable defines option to enable all controllers when they are found.
#AutoEnable=false
"""


def test_main_conf_neues_bluez(tmp_path):
    out = btconf.apply(NEW)
    assert "MinConnectionInterval=6\n" in out and "MaxConnectionInterval=12\n" in out
    assert "ConnectionLatency=0\n" in out and "AutoEnable=true\n" in out
    assert "#ConnectionSupervisionTimeout=" in out and "# AutoEnable defines" in out
    assert btconf.apply(out) == out                                      # zweimal = einmal
    f = tmp_path / "main.conf"
    f.write_text(out)
    assert btmidi.conf_ready(str(f)) and not btmidi.conf_ready(str(tmp_path / "fehlt"))


def test_main_conf_altes_bluez_und_fehlende_abschnitte():
    old = "[Controller]\n#LEMinConnectionInterval=\n#LEMaxConnectionInterval=\n"
    out = btconf.apply(old)
    assert "LEMinConnectionInterval=6\n" in out and "LEConnectionLatency=0\n" in out
    assert "[Policy]\n" in out and out.count("AutoEnable=true") == 1 and "[LE]" not in out
    out = btconf.apply("[LE]\nMinConnectionInterval=24\nMinConnectionInterval=30\n")
    assert out.count("\nMinConnectionInterval=6") == 1 and "#MinConnectionInterval=30" in out
    empty = btconf.apply("")
    assert "[LE]\n" in empty and "[Policy]\n" in empty and btconf.apply(empty) == empty
