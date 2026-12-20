#!/bin/bash
# Bluetooth-MIDI (BLE, z.B. Akai LPK25 Wireless) fuer pynth einrichten. Einmal ausfuehren:
#   sudo bash /home/pynth/pynth/deploy/install-bluetooth.sh
# - Bluetooth an (rfkill, Dienst, nach dem Booten an)
# - kurzes Verbindungsintervall (7,5-15 ms statt 30-50 ms) in /etc/bluetooth/main.conf (btconf.py)
# Koppeln danach in der Web-UI, Karte "Bluetooth-MIDI". pynth muss nicht neu starten.
# Rueckgaengig:  sudo bash /home/pynth/pynth/deploy/install-bluetooth.sh --undo
set -eu
[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo starten"; exit 1; }
DIR=$(cd "$(dirname "$0")" && pwd)
CONF=/etc/bluetooth/main.conf

if [ "${1:-}" = --undo ]; then
    if [ -f "$CONF.vor-pynth" ]; then
        mv "$CONF.vor-pynth" "$CONF"
        systemctl restart bluetooth.service || true
        echo "main.conf zurueck, Bluetooth neu gestartet (gekoppelte Geraete bleiben)."
    else
        echo "Keine Sicherung $CONF.vor-pynth gefunden, nichts zu tun."
    fi
    exit 0
fi

echo "== BlueZ"
if ! command -v bluetoothctl >/dev/null; then
    apt-get install -y bluez >/dev/null
fi
echo "   $(bluetoothctl --version 2>/dev/null || echo '?')"
BTD=$(command -v bluetoothd || echo /usr/libexec/bluetooth/bluetoothd)
[ -x "$BTD" ] || BTD=/usr/libexec/bluetooth/bluetoothd
if [ -f "$BTD" ] && ! grep -qa "MIDI GATT" "$BTD"; then
    echo "   WARNUNG: bluetoothd scheint ohne MIDI gebaut (--enable-midi). Geraete verbinden sich dann,"
    echo "   erscheinen aber nicht als MIDI-Port. Raspberry Pi OS hat MIDI dabei."
fi

echo "== Funk an"
if command -v rfkill >/dev/null; then
    rfkill unblock bluetooth || true
fi
if grep -qs "^[[:space:]]*dtoverlay=disable-bt" /boot/firmware/config.txt /boot/config.txt; then
    echo "   WARNUNG: config.txt hat dtoverlay=disable-bt, Bluetooth ist damit ganz aus."
    echo "   Zeile entfernen und neu starten, dann dieses Skript nochmal."
fi

echo "== Einstellungen ($CONF)"
install -d -m 0755 /etc/bluetooth
if [ -f "$CONF" ] && [ ! -f "$CONF.vor-pynth" ]; then
    cp -p "$CONF" "$CONF.vor-pynth"
fi
python3 -I "$DIR/btconf.py" "$CONF"
chmod 0644 "$CONF"                  # pynth liest, ob eingerichtet (btmidi.py)

echo "== Dienst"
systemctl enable bluetooth.service >/dev/null 2>&1 || true
systemctl restart bluetooth.service
# Der Funkchip (am Pi ueber UART) meldet sich nach dem Neustart erst nach ein paar Sekunden
for _ in $(seq 15); do
    sleep 1
    bluetoothctl show 2>/dev/null | grep -q "Powered: yes" && break
    bluetoothctl power on >/dev/null 2>&1 || true
done
if bluetoothctl show 2>/dev/null | grep -q "Powered: yes"; then
    echo
    echo "Fertig. Web-UI > Bluetooth-MIDI: am Keyboard Pairing starten (LPK25: PAIR), dann"
    echo "\"Geraete suchen\" und \"Verbinden\"."
else
    echo "Bluetooth ist nicht an. Adapter: $(bluetoothctl list 2>/dev/null | head -1 || true)"
    echo "Pruefen:  bluetoothctl show,  rfkill list,  systemctl status bluetooth hciuart,  journalctl -u bluetooth -e"
    exit 1
fi
