"""Welches .deb aus einem rtpmidid-Release passt zu diesem Pi? (install-netmidi.sh)

Aufruf: python3 rtpmidid_asset.py release.json <dpkg-Architektur> <Debian-Codename>
Gibt die Download-URLs aus, eine pro Zeile (rtpmidid, dazu librtpmidid0, falls getrennt).

Namen der Pakete (github.com/davidmoreno/rtpmidid/releases):
  ab 26.01: rtpmidid-debian-trixie-arm64-26.01.deb, rtpmidid-ubuntu-24_04-arm64-26.01.deb
  bis 23.x: rtpmidid_23.10_armhf.deb (ohne Distribution)
Bevorzugt: passende Debian-Version, dann ohne Distribution, dann andere Debian, zuletzt Ubuntu.
"""
import json
import re
import sys


def pick(assets: list, arch: str, codename: str) -> list[str]:
    best: dict[str, tuple[int, str]] = {}
    for a in assets:
        name = a.get("name", "")
        if not name.endswith(".deb") or "-dev" in name or "dbgsym" in name:
            continue
        if not re.search(rf"[-_]{re.escape(arch)}([-_.]|$)", name):
            continue
        pkg = "librtpmidid0" if name.startswith("librtpmidid") else "rtpmidid" if name.startswith("rtpmidid") else ""
        if not pkg:
            continue
        if codename and f"debian-{codename}" in name:
            score = 4
        elif "debian-" not in name and "ubuntu-" not in name:
            score = 3
        elif "debian-" in name:
            score = 2
        else:
            score = 1
        if score > best.get(pkg, (0, ""))[0]:
            best[pkg] = (score, a["browser_download_url"])
    if "rtpmidid" not in best:
        return []
    return [url for _, url in best.values()]


if __name__ == "__main__":
    rel = json.load(open(sys.argv[1]))
    print("\n".join(pick(rel.get("assets", []), sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")))
