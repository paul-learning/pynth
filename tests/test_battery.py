"""Akku (battery.py): Ladestand, Warnung, Herunterfahren nur bei wirklich leerem Akku; Akku-Symbol auf dem
Display (oled.py) und der Shutdown-Hook, der den PiSugar abschaltet (deploy/pynth-poweroff.sh)."""
import ctypes
import shutil
import subprocess
from pathlib import Path

import pytest

from pynth import battery, oled, system
from pynth.battery import EMPTY_COUNT, INTERVAL, SMOOTH, BatteryMonitor
from pynth.i18n import Msg

HOOK = Path(__file__).resolve().parent.parent / "deploy" / "pynth-poweroff.sh"


class FakeSugar:
    def __init__(self, percent=80, mv=3900, ctrl=0x70):
        self.set(percent, mv, ctrl)
        self.fail = False

    def set(self, percent, mv, ctrl=0x70):               # 0x70: Ausgang an, Laden erlaubt, kein Netzteil
        self.regs = {0x2A: percent, 0x22: mv >> 8, 0x23: mv & 0xFF, 0x02: ctrl}

    def register(self, reg):
        if self.fail:
            raise OSError(121, "Remote I/O error")
        return self.regs[reg]

    def close(self):
        pass


@pytest.fixture
def rig():
    class Rig:
        dev, now, sent, off = FakeSugar(), 0.0, [], []

        def run(self, n=1):
            for _ in range(n):
                self.now += self.mon.tick()
    r = Rig()
    r.sent, r.off = [], []
    r.mon = BatteryMonitor(r.sent.append, lambda: r.off.append(1) or {"ok": True}, lambda: r.dev, lambda: r.now)
    return r


def test_ladestand_und_nur_aenderungen_melden(rig):
    rig.run(3)
    assert rig.sent == [{"percent": 80, "volts": 3.9, "plugged": False, "charging": False,
                         "low": False, "empty": False}]
    rig.dev.set(80, 3900, 0xF0)
    rig.run()
    assert rig.mon.info()["plugged"] and rig.mon.info()["charging"]
    rig.dev.set(100, 4180, 0xF0)
    rig.run(SMOOTH)
    assert rig.mon.info()["percent"] == 100 and not rig.mon.info()["charging"]


def test_leer_faehrt_nach_30_s_einmal_herunter(rig):
    rig.dev.set(4, 3300)
    rig.run(EMPTY_COUNT - 1)
    assert not rig.off and rig.mon.info()["empty"]
    rig.run()
    assert rig.off == [1]
    rig.run(3)
    assert rig.off == [1]                                # laeuft schon, nicht sofort nochmal


@pytest.mark.parametrize("percent, mv, ctrl", [(4, 3300, 0xF0), (0, 3900, 0x70), (6, 3300, 0x70)],
                         ids=["Netzteil steckt", "Spannung passt nicht", "noch nicht leer"])
def test_kein_herunterfahren(rig, percent, mv, ctrl):
    rig.dev.set(percent, mv, ctrl)
    rig.run(EMPTY_COUNT * 3)
    assert not rig.off


def test_einstecken_bricht_ab(rig):
    rig.dev.set(4, 3300)
    rig.run(EMPTY_COUNT - 1)
    rig.dev.set(4, 3400, 0xF0)
    rig.run()
    rig.dev.set(4, 3300)
    rig.run(EMPTY_COUNT - 1)
    assert not rig.off


def test_ausreisser_und_aussetzer(rig):
    rig.run(SMOOTH)
    rig.dev.set(3, 3300)
    rig.run()
    assert rig.mon.info()["percent"] == 80               # Median
    rig.dev.fail = True
    rig.run(2)
    assert rig.mon.info() is not None                    # kurzer Aussetzer: Anzeige bleibt
    rig.run()
    assert rig.mon.info() is None and rig.sent[-1] is None
    assert rig.mon.tick() > INTERVAL                     # immer laenger warten


def test_fremdes_geraet_ist_kein_akku(rig):
    rig.dev.set(0xFF, 0xFFFF, 0xFF)                      # z.B. leeres EEPROM an 0x57
    rig.run(4)
    assert rig.mon.info() is None and not rig.sent


def test_warnung_einmal(rig):
    rig.run(SMOOTH)
    assert not rig.mon.warning()
    rig.dev.set(15, 3450)
    rig.run(SMOOTH)
    assert rig.mon.info()["low"] and not rig.off
    rig.now = rig.mon._warned_at + battery.WARN_SHOW - 1
    assert rig.mon.warning()
    rig.now += 2
    rig.run()
    assert not rig.mon.warning()


def test_smbus_struktur_wie_im_kernel():
    """i2c_smbus_ioctl_data (linux/i2c-dev.h): u8, u8, u32, Zeiger; Daten 34 Byte."""
    a = battery._SmbusArgs
    assert (a.read_write.offset, a.command.offset, a.size.offset, a.data.offset) == (0, 1, 4, 8)
    assert ctypes.sizeof(battery._SmbusData) == 34


def test_meldung_beim_herunterfahren(monkeypatch):
    monkeypatch.setattr(system, "allowed", lambda cmd: True)
    monkeypatch.setattr(system, "_sudo", lambda args, timeout=10: subprocess.CompletedProcess(args, 0, "", ""))
    sent = []
    s = system.System(lambda e, d: sent.append(d), cuts_power=lambda: True)
    assert s.power("poweroff", battery.EMPTY_MSG)["ok"]
    assert str(sent[0]["msg"]).split("\n") == [str(battery.EMPTY_MSG), system.CUTOFF_MSG]
    assert isinstance(sent[0]["msg"]["vars"]["l1"], Msg)       # der Browser uebersetzt beide Zeilen
    s.busy.release()
    assert s.power("reboot")["msg"] == system.MESSAGES["reboot"]


# ------------------------------ Display ------------------------------------
KNOBS = ("knobs", "E2 Arp Preset", "Hold", tuple(("CUT", (0, 5), False) for _ in range(8)))


def test_symbol_passt_neben_den_laengsten_titel():
    title_end = 2 + oled.text_width(KNOBS[1])
    tag_start = oled.W - oled.BATTERY_W - 3 - oled.text_width(KNOBS[2])
    assert title_end < tag_start
    assert max(oled.text_width(t, small=True) for t in ("100", "99+")) <= oled.BATTERY_W - 4
    assert oled.battery_text({"percent": 42, "charging": True}) == "42+" and oled.battery_text(None) is None
    a, b = oled.render(KNOBS), oled.render(KNOBS, "42+")
    assert a.page(0) != b.page(0) and [a.page(p) for p in range(2, 8)] == [b.page(p) for p in range(2, 8)]


class FakeDev:
    def __init__(self, bus):
        self.pages, self.cmds = 0, []

    def init(self):
        pass

    def command(self, *cmd):
        self.cmds.append(cmd)

    def page(self, p, data, x0=0):
        self.pages += 1

    def close(self):
        pass


def test_ladestand_weckt_das_display_nicht():
    s = oled.Screen(0, 5, FakeDev)
    s.show(KNOBS, 0.0, "50+")
    n = s.dev.pages
    s.show(KNOBS, 100.0, "51+")
    assert n < s.dev.pages <= n + 2                      # nur die Kopfzeile
    s.show(KNOBS, oled.SLEEP_AFTER + 1, "51+")           # zaehlt nicht als Aenderung: schlaeft trotzdem
    assert s.asleep
    n = s.dev.pages
    s.show(KNOBS, oled.SLEEP_AFTER + 2, "52+")
    assert s.asleep and s.dev.pages == n
    s.show(("msg", "a", "b"), oled.SLEEP_AFTER + 3, "52+")
    assert not s.asleep


def test_akku_nur_rechts_und_leer_als_grosse_meldung(rig):
    d = oled.Displays((5, 6), lambda: None, None, factory=FakeDev, clock=lambda: rig.now, battery=rig.mon)
    rig.run()
    d.tick()
    assert [s.battery for s in d.screens] == [None, "80"]
    rig.dev.set(4, 3300)
    rig.run(SMOOTH)
    d.tick()
    assert d.screens[1].scene[1] == "Battery empty 4 %" and d.screens[0].scene[1] == "Encoder 1"
    for t in d.screens[1].scene[1:]:
        assert oled.text_width(t) <= oled.W


# ------------------------------ Shutdown-Hook ------------------------------
def run_hook(tmp_path, arg, regs):
    """Hook mit nachgemachtem i2cget/i2cset: Register sind Dateien. -> geschriebene (Register, Wert)."""
    bin_, reg = tmp_path / "bin", tmp_path / "reg"
    bin_.mkdir()
    reg.mkdir()
    for k, v in regs.items():
        (reg / k).write_text(v)
    log = tmp_path / "log"
    log.touch()
    (bin_ / "i2cget").write_text(f'#!/bin/sh\n[ "$1 $2 $3" = "-y 1 0x57" ] && cat {reg}/$4\n')
    (bin_ / "i2cset").write_text(f'#!/bin/sh\necho "$4 $(($5))" >> {log}\n[ -e {reg}/$4 ] || exit 1\n'
                                 f'[ -e {reg}/readonly ] || printf "0x%02x" "$5" > {reg}/$4\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    r = subprocess.run(["sh", str(HOOK), *arg], env={"PYNTH_PATH": f"{bin_}:/usr/bin:/bin"}, timeout=20,
                       capture_output=True)
    assert r.returncode == 0
    return [tuple(ln.split()) for ln in log.read_text().splitlines()]


SUGAR = {"0x2a": "0x50", "0x22": "0x0f", "0x02": "0xf4", "0x09": "0x00", "0x0b": "0x00"}
needs_timeout = pytest.mark.skipif(shutil.which("timeout") is None, reason="braucht timeout (coreutils)")


@needs_timeout
def test_hook_schaltet_mit_wartezeit_ab(tmp_path):
    assert run_hook(tmp_path, ["poweroff"], SUGAR) == [
        ("0x0b", "41"), ("0x09", "10"), ("0x02", str(0xD4)), ("0x0b", "0")]   # nur Bit 5 geloescht


@needs_timeout
@pytest.mark.parametrize("arg, regs", [(["reboot"], SUGAR), ([], SUGAR), (["poweroff"], {}),
                                       (["poweroff"], {**SUGAR, "0x2a": "0xff", "0x22": "0xff"})],
                         ids=["Neustart", "ohne Argument", "kein PiSugar", "EEPROM"])
def test_hook_schreibt_sonst_nichts(tmp_path, arg, regs):
    assert run_hook(tmp_path, arg, regs) == []


@needs_timeout
def test_hook_nie_ohne_wartezeit(tmp_path):
    calls = run_hook(tmp_path, ["poweroff"], {**SUGAR, "readonly": ""})
    assert calls and all(reg != "0x02" for reg, _ in calls)
