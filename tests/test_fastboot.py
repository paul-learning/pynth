"""deploy/install-fastboot.sh: aendert nur, was da ist, und --undo stellt genau das wieder her."""
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "install-fastboot.sh"
CONFIG = "dtparam=audio=off\n[cm4]\notg_mode=1\n"
CMDLINE = "console=tty1 root=PARTUUID=53009145-02 rootfstype=ext4 fsck.repair=yes rootwait\n"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="braucht bash")


def make_root(tmp_path, enabled=("NetworkManager-wait-online.service", "man-db.timer", "bluetooth.service")):
    root = tmp_path / "root"
    (root / "boot/firmware").mkdir(parents=True)
    (root / "boot/firmware/config.txt").write_text(CONFIG)
    (root / "boot/firmware/cmdline.txt").write_text(CMDLINE)
    (root / "etc/cloud").mkdir(parents=True)
    (root / "var/lib/cloud/instance").mkdir(parents=True)
    (root / "var/lib/cloud/instance/boot-finished").touch()
    # Fake systemctl: Zustand je Dienst als Datei, Aufrufe ins Log
    units = tmp_path / "units"
    units.mkdir()
    for u in enabled:
        (units / u).touch()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "systemctl").write_text(f"""#!/bin/sh
echo "$@" >> {tmp_path}/systemctl.log
case "$1" in
  is-enabled) [ -e {units}/$2 ] && echo enabled || echo disabled ;;
  disable) rm -f {units}/$2 ;;
  enable) touch {units}/$2 ;;
esac
""")
    (bin_ / "systemctl").chmod(0o755)
    return root, units, bin_


def run(root, bin_, *args):
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "FASTBOOT_ROOT": str(root)}
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30)


def test_fastboot_aendert_und_undo_stellt_wieder_her(tmp_path):
    root, units, bin_ = make_root(tmp_path)
    r = run(root, bin_, "--yes")
    assert r.returncode == 0, r.stderr
    assert (root / "etc/cloud/cloud-init.disabled").exists()
    assert sorted(p.name for p in units.iterdir()) == ["bluetooth.service"]    # Bluetooth bleibt (BLE-MIDI)
    cfg = (root / "boot/firmware/config.txt").read_text()
    assert cfg.startswith(CONFIG) and "[all]\ndisable_splash=1\nboot_delay=0\n" in cfg
    assert (root / "boot/firmware/cmdline.txt").read_text() == CMDLINE.rstrip("\n") + " quiet\n"

    assert "Nichts zu tun" in run(root, bin_, "--yes").stdout    # zweimal: aendert nichts mehr

    r = run(root, bin_, "--undo")
    assert r.returncode == 0, r.stderr
    assert not (root / "etc/cloud/cloud-init.disabled").exists()
    assert sorted(p.name for p in units.iterdir()) == [
        "NetworkManager-wait-online.service", "bluetooth.service", "man-db.timer"]
    assert (root / "boot/firmware/config.txt").read_text() == CONFIG
    assert (root / "boot/firmware/cmdline.txt").read_text() == CMDLINE
    assert not (root / "var/lib/pynth-fastboot").exists()


def test_fastboot_laesst_cloud_init_vor_dem_ersten_start_und_fremdes_in_ruhe(tmp_path):
    root, units, bin_ = make_root(tmp_path)
    (root / "var/lib/cloud/instance/boot-finished").unlink()
    (root / "boot/firmware/cmdline.txt").write_text("console=tty1 quiet splash\n")
    r = run(root, bin_, "--yes")
    assert r.returncode == 0, r.stderr
    assert not (root / "etc/cloud/cloud-init.disabled").exists()
    run(root, bin_, "--undo")
    assert (root / "boot/firmware/cmdline.txt").read_text() == "console=tty1 quiet splash\n"   # war schon da


def test_fastboot_ohne_ja_bricht_ab(tmp_path):
    root, units, bin_ = make_root(tmp_path)
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "FASTBOOT_ROOT": str(root)}
    r = subprocess.run(["bash", str(SCRIPT)], env=env, input="n\n", capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and "Abgebrochen" in r.stdout
    assert (root / "boot/firmware/config.txt").read_text() == CONFIG


def test_fastboot_undo_laesst_spaetere_zeilen_und_kaputten_block_in_ruhe(tmp_path):
    root, units, bin_ = make_root(tmp_path)
    cfg = root / "boot/firmware/config.txt"
    run(root, bin_, "--yes")
    assert (root / "boot/firmware/config.txt.vor-fastboot").read_text() == CONFIG     # Sicherung auf FAT
    assert (root / "boot/firmware/cmdline.txt.vor-fastboot").read_text() == CMDLINE
    cfg.write_text(cfg.read_text() + "dtoverlay=i2c-gpio,bus=3\n")    # spaeter von Hand angehaengt
    run(root, bin_, "--undo")
    assert cfg.read_text() == CONFIG + "dtoverlay=i2c-gpio,bus=3\n"
    assert not (root / "boot/firmware/config.txt.vor-fastboot").exists()

    run(root, bin_, "--yes")
    text = cfg.read_text().replace("# pynth-fastboot: Ende\n", "") + "dtoverlay=hifiberry-dacplus\n"
    cfg.write_text(text)                                               # Ende-Zeile von Hand geloescht
    r = run(root, bin_, "--undo")
    assert "unvollstaendig" in r.stdout
    assert cfg.read_text() == text                                     # nichts bis zum Dateiende geloescht
    assert (root / "boot/firmware/config.txt.vor-fastboot").exists()
