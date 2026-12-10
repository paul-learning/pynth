"""deploy/rtpmidid_asset.py: passendes rtpmidid-Paket fuer den Pi (install-netmidi.sh)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "rtpmidid_asset", Path(__file__).parent.parent / "deploy" / "rtpmidid_asset.py")
asset = importlib.util.module_from_spec(spec)
spec.loader.exec_module(asset)

URL = "https://github.com/davidmoreno/rtpmidid/releases/download/"
# Echte Namen aus Release v26.01
V26 = [{"name": n, "browser_download_url": URL + "v26.01/" + n} for n in (
    "rtpmidid-debian-trixie-amd64-26.01.deb", "rtpmidid-debian-trixie-arm64-26.01.deb",
    "rtpmidid-debian-trixie-riscv64-26.01.deb", "rtpmidid-fedora-43-aarch64-26.01-1.fc43.rpm",
    "rtpmidid-ubuntu-24_04-amd64-26.01.deb", "rtpmidid-ubuntu-24_04-arm64-26.01.deb",
    "rtpmidid-ubuntu-25_10-arm64-26.01.deb")]
V23 = [{"name": n, "browser_download_url": URL + "v23.10/" + n} for n in (
    "rtpmidid_23.10_amd64.deb", "rtpmidid_23.10_armhf.deb", "librtpmidid0_23.10_armhf.deb",
    "librtpmidid0-dev_23.10_armhf.deb")]


def names(urls):
    return sorted(u.rsplit("/", 1)[1] for u in urls)


def test_pi_mit_trixie_arm64_bekommt_das_debian_paket():
    assert names(asset.pick(V26, "arm64", "trixie")) == ["rtpmidid-debian-trixie-arm64-26.01.deb"]


def test_andere_debian_version_nimmt_debian_vor_ubuntu():
    assert names(asset.pick(V26, "arm64", "forky")) == ["rtpmidid-debian-trixie-arm64-26.01.deb"]


def test_altes_namensschema_mit_bibliothek_ohne_dev():
    assert names(asset.pick(V23, "armhf", "bookworm")) == [
        "librtpmidid0_23.10_armhf.deb", "rtpmidid_23.10_armhf.deb"]


def test_keine_passende_architektur():
    assert asset.pick(V26, "armhf", "trixie") == []
    assert asset.pick(V26, "arm", "trixie") == []          # nicht "arm64" fuer "arm" halten
