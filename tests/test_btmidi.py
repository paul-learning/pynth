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
LPK_PATH = "/org/bluez/hci0/dev_E4_E1_12_CC_9A_D3"


def objects(lpk=None, powered=True):
    """Was bluetoothd anbietet: Pfad -> (Interface, Eigenschaften)."""
    dev = {"Address": "E4:E1:12:CC:9A:D3", "Alias": "Akai LPK25 Wireless", "Paired": False,
           "Trusted": False, "Connected": False,
           "UUIDs": ["00001800-0000-1000-8000-00805f9b34fb", btmidi.MIDI_UUID.upper()]}
    dev.update(lpk or {})
    return {
        "/org/bluez/hci0": ("org.bluez.Adapter1", {"Powered": powered, "Discovering": False}),
        LPK_PATH: ("org.bluez.Device1", dev),
        LPK_PATH + "/service0010": ("org.bluez.GattService1", {}),          # Unterobjekt: kein Geraet
        "/org/bluez/hci0/dev_AA_AA_AA_AA_AA_AA": ("org.bluez.Device1", {   # Kopfhoerer, kein MIDI
            "Address": "AA:AA:AA:AA:AA:AA", "Alias": "Kopfhoerer", "Paired": False, "Trusted": False,
            "Connected": False, "UUIDs": ["0000110b-0000-1000-8000-00805f9b34fb"]}),
        "/org/bluez/hci0/dev_CC_CC_CC_CC_CC_CC": ("org.bluez.Device1", {   # namenloser Funk-Baken
            "Address": "CC:CC:CC:CC:CC:CC", "Alias": "CC-CC-CC-CC-CC-CC", "Paired": False,
            "Trusted": False, "Connected": False, "UUIDs": []}),
        "/org/bluez/hci0/dev_BB_BB_BB_BB_BB_BB": ("org.bluez.Device1", {   # ohne Name, aber MIDI
            "Address": "BB:BB:BB:BB:BB:BB", "Alias": "BB-BB-BB-BB-BB-BB", "Paired": True,
            "Trusted": False, "Connected": True, "UUIDs": [btmidi.MIDI_UUID]}),
    }


TYPES = {bool: "b", str: "s", list: "as"}


def busctl(objs, args):
    """Antwort wie `busctl --list tree` bzw. `busctl --json=short get-property` (eine Zeile je Wert)."""
    if args[:3] == ["busctl", "--list", "tree"]:
        return _Res(0, "/\n/org\n/org/bluez\n" + "".join(p + "\n" for p in objs))
    path, iface, names = args[4], args[5], args[6:]
    if path not in objs or objs[path][0] != iface:
        return _Res(1, err="Failed to get property: Unknown object")
    props, out = objs[path][1], ""
    for n in names:
        if n not in props:
            return _Res(1, out, f"Failed to get property {n}")
        out += json.dumps({"type": TYPES[type(props[n])], "data": props[n]}) + "\n"
    return _Res(0, out)


def parse(objs):
    b = btmidi.Bluetooth()
    b._run = lambda args, timeout=0: busctl(objs, args)
    return b._objects()


def test_geraete_mit_namen_midi_und_verbundene_zuerst(monkeypatch):
    monkeypatch.setattr(btmidi.shutil, "which", lambda n: "/usr/bin/" + n)
    adapter, devs = parse(objects())
    assert adapter == {"path": "/org/bluez/hci0", "powered": True, "discovering": False}
    # ohne Name: Adresse; Kopfhoerer (kein MIDI) hinten, namenlose Baken gar nicht
    assert [d["name"] for d in devs] == ["BB:BB:BB:BB:BB:BB", "Akai LPK25 Wireless", "Kopfhoerer"]
    assert [d["midi"] for d in devs] == [True, True, False]
    lpk = devs[1]
    assert lpk["path"] == LPK_PATH and not lpk["paired"]
    assert btmidi.parse_props("", ["A"]) is None and btmidi.parse_props("kaputt\n", ["A"]) is None


def test_lpk25_ohne_midi_dienst_beim_suchen_wird_gelistet(monkeypatch):
    """Das LPK25 Wireless zeigt den MIDI-Dienst erst nach dem Verbinden: trotzdem in der Liste."""
    monkeypatch.setattr(btmidi.shutil, "which", lambda n: "/usr/bin/" + n)
    _, devs = parse(objects({"UUIDs": []}))
    assert "Akai LPK25 Wireless" in [d["name"] for d in devs]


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

    def __init__(self, pair_ok=True, connect_ok=True, powered=True, fails=0):
        self.calls, self.state, self.powered = [], {}, powered
        self.pair_ok, self.connect_ok, self.fails = pair_ok, connect_ok, fails

    def __call__(self, args, timeout=0):
        self.calls.append(args)
        if args[:3] == ["busctl", "--list", "tree"] or "get-property" in args:
            return busctl(objects(self.state, self.powered), args)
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
            if self.fails:                  # Geraet noch nicht gefunden: die ersten Versuche scheitern
                self.fails -= 1
                return _Res(1, err="Call failed: Connection timed out\n")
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
    b.seen, b.scans, b.now = seen, [], [0.0]

    class Scan:
        def __init__(self, args):
            self.args, self.stopped = args, False
            b.scans.append(self)

        def terminate(self):
            self.stopped = True
    monkeypatch.setattr(b, "_start", Scan)
    monkeypatch.setattr(b, "_clock", lambda: b.now[0])
    monkeypatch.setattr(b, "_sleep", lambda s: b.now.__setitem__(0, b.now[0] + s))
    return b


def test_verbinden_vertraut_und_verbindet_ohne_koppeln(bt, monkeypatch):
    """Das LPK25 kann nicht koppeln, und der Versuch kostete am Pi so lange, dass es nicht mehr sendete."""
    fake = FakeBluez(powered=False)
    monkeypatch.setattr(bt, "_run", fake)
    assert bt.connect("e4:e1:12:cc:9a:d3") is True
    assert str(_wait(bt)["msg"]) == "Verbunden mit Akai LPK25 Wireless" and bt.last["ok"]
    assert fake.powered and fake.state == {"Trusted": True, "Connected": True}
    assert not any("pair" in a for a in fake.calls)
    assert bt.scans[0].args[-2:] == ["scan", "on"] and bt.scans[0].stopped      # Suche lief mit
    assert bt.seen[0]["busy"] and bt.seen[-1]["busy"] is None          # Web-UI sieht Anfang und Ende
    st = bt.status()
    assert st["available"] and st["powered"] and not st["setup"]
    assert st["devices"][1]["connected"] and "path" not in st["devices"][0]


def test_verbinden_versucht_es_weiter_bis_das_geraet_auftaucht(bt, monkeypatch):
    fake = FakeBluez(fails=3)
    monkeypatch.setattr(bt, "_run", fake)
    bt.connect("E4:E1:12:CC:9A:D3")
    assert _wait(bt)["ok"] and fake.state == {"Trusted": True, "Connected": True}
    assert sum(a[-1] == "Connect" for a in fake.calls) == 4


def test_verbinden_fehlgeschlagen_meldet_grund(bt, monkeypatch):
    fake = FakeBluez(connect_ok=False)
    monkeypatch.setattr(bt, "_run", fake)
    bt.connect("E4:E1:12:CC:9A:D3")
    last = _wait(bt)
    assert not last["ok"] and str(last["msg"]).endswith("Call failed: Device not available")
    assert bt.now[0] >= btmidi.CONNECT_SECONDS and bt.scans[0].stopped     # gibt nach der Frist auf


def test_unbekannt_und_ungueltig(bt, monkeypatch):
    monkeypatch.setattr(bt, "_run", FakeBluez())
    with pytest.raises(ValueError):
        bt.connect("E4:E1:12:CC:9A")
    with pytest.raises(ValueError):
        bt.forget("E4:E1:12:CC:9A:D3; rm -rf /")
    bt.connect("11:22:33:44:55:66")                                      # nicht (mehr) in Reichweite
    assert _wait(bt) == {"ok": False, "msg": btmidi.MSG_NOT_FOUND}


def test_unerwarteter_fehler_gibt_knopf_wieder_frei(bt, monkeypatch):
    def kaputt(args, timeout=0):
        if args[:3] == ["busctl", "--list", "tree"] or "get-property" in args:
            return busctl(objects(), args)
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
    bt.forget("E4:E1:12:CC:9A:D3")
    assert _wait(bt)["ok"]
    assert any(c[-3:] == ["RemoveDevice", "o", LPK_PATH] for c in fake.calls)


def test_ohne_bluetooth(bt, monkeypatch):
    monkeypatch.setattr(bt, "_run", lambda args, timeout=0: _Res(1, err="Failed to connect to bus"))
    st = bt.status()
    assert st["available"] is False and st["devices"] == []
    with pytest.raises(ValueError):
        bt.connect("E4:E1:12:CC:9A:D3")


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
