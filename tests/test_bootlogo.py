"""Logo vor systemd (deploy/pynth-bootlogo.sh als init=, deploy/install-bootlogo.sh): das Skript
kommt immer bis zum echten init, schreibt das Logo, und --undo stellt cmdline.txt wieder her."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pynth import oled, splash

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
CMDLINE = "console=tty1 root=PARTUUID=53009145-02 rootfstype=ext4 fsck.repair=yes rootwait quiet\n"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="braucht bash")


def fake_bin(tmp_path, i2c_ok=True):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "calls.log"
    for name, body in (("modprobe", f'echo "modprobe $*" >> {log}'),
                       ("i2ctransfer", f'echo "i2ctransfer $1 $2 $3 $#" >> {log}; exit {0 if i2c_ok else 1}'),
                       ("init", f'echo "init $*" >> {log}')):
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_ / name).chmod(0o755)
    return bin_, log


def test_bootlogo_text_passt_zu_den_displays():
    lines = splash.bootlogo_lines().splitlines()
    assert len(lines) == 2 * (1 + 2 * oled.PAGES)
    for ln in lines:
        bus, count, *data = ln.split()
        assert int(bus) in oled.BUSES and int(count) == len(data) and data[0] in ("0x00", "0x40")
    assert splash.bootlogo_lines((5,)).splitlines()[1].split()[3] == "0xb0"     # Seite 0 setzen


def test_init_skript_zeichnet_und_startet_immer_init(tmp_path):
    bin_, log = fake_bin(tmp_path)
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "i2c-5").touch()                          # Bus 6 fehlt: wird nach kurzem Warten uebersprungen
    logo = tmp_path / "bootlogo.txt"
    logo.write_text(splash.bootlogo_lines())
    kmsg = tmp_path / "kmsg"
    env = {"PYNTH_PATH": f"{bin_}:/usr/bin:/bin", "PYNTH_BOOTLOGO": str(logo), "PYNTH_DEV": str(dev),
           "PYNTH_INIT": str(bin_ / "init"), "PYNTH_KMSG": str(kmsg)}
    r = subprocess.run(["sh", str(DEPLOY / "pynth-bootlogo.sh"), "splash", "quiet"], env=env, timeout=20)
    assert r.returncode == 0
    for _ in range(100):                             # Zeichnen laeuft im Hintergrund weiter
        calls = log.read_text().splitlines() if log.exists() else []
        if sum(c.startswith("i2ctransfer") for c in calls) >= 17:
            break
        subprocess.run(["sleep", "0.05"])
    assert "init splash quiet" in calls             # Argumente des Kernels gehen an init
    sent = [c.split() for c in calls if c.startswith("i2ctransfer")]
    assert len(sent) == 1 + 2 * oled.PAGES and all(c[2] == "5" for c in sent), calls
    assert [c[3] for c in sent[:3]] == ["w24@0x3c", "w4@0x3c", "w129@0x3c"]
    for _ in range(100):                             # Bus 6 fehlt: nach 2 s im Kernel-Log gemeldet
        if kmsg.exists() and "Logo fertig" in kmsg.read_text():
            break
        subprocess.run(["sleep", "0.05"])
    text = kmsg.read_text()
    assert "pynth-bootlogo: start" in text and "Bus 5 da" in text and "Bus 6 fehlt" in text


def test_init_skript_ohne_logo_startet_nur_init(tmp_path):
    bin_, log = fake_bin(tmp_path)
    env = {"PYNTH_PATH": f"{bin_}:/usr/bin:/bin", "PYNTH_BOOTLOGO": str(tmp_path / "fehlt"),
           "PYNTH_INIT": str(bin_ / "init")}
    subprocess.run(["sh", str(DEPLOY / "pynth-bootlogo.sh")], env=env, timeout=10, check=True)
    assert log.read_text().splitlines() == ["init "]


def install(root, bin_, *args):
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "BOOTLOGO_ROOT": str(root), "PYNTH_PYTHON": sys.executable}
    return subprocess.run(["bash", str(DEPLOY / "install-bootlogo.sh"), *args], env=env,
                          capture_output=True, text=True, timeout=30)


def test_install_und_undo(tmp_path):
    bin_, _ = fake_bin(tmp_path)
    root = tmp_path / "root"
    (root / "boot/firmware").mkdir(parents=True)
    cmd = root / "boot/firmware/cmdline.txt"
    cmd.write_text(CMDLINE)
    r = install(root, bin_, "--yes")
    assert r.returncode == 0, r.stdout + r.stderr
    assert cmd.read_text() == CMDLINE.rstrip("\n") + " init=/usr/local/lib/pynth/bootlogo.sh\n"
    lib = root / "usr/local/lib/pynth"
    assert (lib / "bootlogo.txt").read_text() == splash.bootlogo_lines()
    assert (lib / "bootlogo.sh").stat().st_mode & 0o111
    assert install(root, bin_, "--yes").returncode == 0       # zweimal: init= nur einmal
    assert cmd.read_text().count("init=") == 1
    r = install(root, bin_, "--undo")
    assert r.returncode == 0, r.stderr
    assert cmd.read_text() == CMDLINE
    assert not (lib / "bootlogo.sh").exists() and not (lib / "bootlogo.txt").exists()


def test_install_laesst_fremdes_init_in_ruhe(tmp_path):
    bin_, _ = fake_bin(tmp_path)
    root = tmp_path / "root"
    (root / "boot/firmware").mkdir(parents=True)
    cmd = root / "boot/firmware/cmdline.txt"
    cmd.write_text("console=tty1 init=/usr/lib/raspberrypi-sys-mods/firstboot\n")
    r = install(root, bin_, "--yes")
    assert r.returncode == 1 and "anderes init=" in r.stdout
    assert cmd.read_text() == "console=tty1 init=/usr/lib/raspberrypi-sys-mods/firstboot\n"
