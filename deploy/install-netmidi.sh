#!/bin/bash
# Netzwerk-MIDI (RTP-MIDI / Apple "Network MIDI") ueber rtpmidid. Einmal ausfuehren:
#   sudo bash /home/pynth/pynth/deploy/install-netmidi.sh
# Installiert rtpmidid (apt, sonst das .deb aus github.com/davidmoreno/rtpmidid/releases),
# legt deploy/rtpmidid.ini als /etc/rtpmidid/default.ini ab und startet den Dienst.
# Danach heisst der Pi im Netz wie sein Hostname (meist "pynth"), pynth sieht verbundene
# Geraete als MIDI-Ports (Eingang und Ausgang), ohne Neustart.
# Rueckgaengig:  sudo bash /home/pynth/pynth/deploy/install-netmidi.sh --uninstall
set -eu
[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo starten"; exit 1; }
DIR=$(cd "$(dirname "$0")" && pwd)

if [ "${1:-}" = --uninstall ]; then
    systemctl disable --now rtpmidid.service 2>/dev/null || true
    if [ -f /etc/rtpmidid/default.ini.vor-pynth ]; then
        mv /etc/rtpmidid/default.ini.vor-pynth /etc/rtpmidid/default.ini
    fi
    echo "rtpmidid gestoppt und abgeschaltet (Paket bleibt: sudo apt remove rtpmidid)."
    exit 0
fi

echo "== avahi (Anmeldung im Netz per mDNS)"
apt-get install -y avahi-daemon >/dev/null
systemctl enable --now avahi-daemon >/dev/null 2>&1 || true

echo "== rtpmidid"
if dpkg -s rtpmidid >/dev/null 2>&1; then
    echo "schon installiert: $(dpkg-query -W -f='${Version}' rtpmidid)"
elif apt-cache show rtpmidid >/dev/null 2>&1; then
    apt-get install -y rtpmidid >/dev/null
else
    ARCH=$(dpkg --print-architecture)
    # shellcheck source=/dev/null
    . /etc/os-release
    TMP=$(mktemp -d)
    trap 'rm -rf "$TMP"' EXIT
    echo "nicht in apt, hole das .deb von GitHub ($ARCH, ${VERSION_CODENAME:-?})"
    curl -fsSL https://api.github.com/repos/davidmoreno/rtpmidid/releases/latest -o "$TMP/release.json"
    # Pakete rtpmidid (+ librtpmidid0, falls getrennt) fuer diese Architektur, passende
    # Debian-Version bevorzugt
    URLS=$(python3 - "$TMP/release.json" "$ARCH" "${VERSION_CODENAME:-}" <<'PY'
import json, sys
rel, arch, codename = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3]
debs = [a for a in rel.get("assets", []) if a["name"].endswith(f"_{arch}.deb")
        and a["name"].split("_")[0] in ("rtpmidid", "librtpmidid0")]
pick = {}
for a in sorted(debs, key=lambda a: not (codename and codename in a["name"])):
    pick.setdefault(a["name"].split("_")[0], a)       # ein Paket je Name
print("\n".join(a["browser_download_url"] for a in pick.values()))
PY
)
    [ -n "$URLS" ] || { echo "Kein rtpmidid-Paket fuer $ARCH gefunden, Abbruch."; exit 1; }
    for u in $URLS; do
        echo "   $(basename "$u")"
        curl -fsSL "$u" -o "$TMP/$(basename "$u")"
    done
    apt-get install -y "$TMP"/*.deb >/dev/null
fi

echo "== Einstellungen"
install -d -m 0755 /etc/rtpmidid
if [ -f /etc/rtpmidid/default.ini ] && [ ! -f /etc/rtpmidid/default.ini.vor-pynth ] \
   && ! cmp -s "$DIR/rtpmidid.ini" /etc/rtpmidid/default.ini; then
    cp /etc/rtpmidid/default.ini /etc/rtpmidid/default.ini.vor-pynth
fi
install -o root -g root -m 0644 "$DIR/rtpmidid.ini" /etc/rtpmidid/default.ini

echo "== Dienst"
systemctl enable rtpmidid.service >/dev/null 2>&1
systemctl restart rtpmidid.service
sleep 1
if systemctl is-active --quiet rtpmidid.service; then
    echo
    echo "Fertig. Der Pi heisst im Netz \"$(hostname)\" (UDP 5004/5005)."
    echo "Mac: Audio-MIDI-Setup > Fenster > MIDI-Studio > Netzwerk: \"$(hostname)\" im Verzeichnis"
    echo "waehlen, Verbinden. Windows: rtpMIDI (Tobias Erichsen), genauso."
else
    echo "rtpmidid laeuft nicht:  journalctl -u rtpmidid -e"; exit 1
fi
