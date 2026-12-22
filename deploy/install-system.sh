#!/bin/bash
# Einmal als pi ausfuehren (und nach Updates, die deploy/pynth.service oder
# deploy/pynth-system.sudoers, deploy/update_guard.py oder deploy/pynth-poweroff.sh aendern):
#   sudo bash /home/pynth/pynth/deploy/install-system.sh
# Richtet ein: Dienst-Dateien (Autostart, Status-LED, Startbild auf den Displays), Rueckweg nach Updates, sudo-Regel fuer Ausschalten/Neustart
# aus der Web-UI, PIN fuer das Update aus der Web-UI.
# Neue PIN:  sudo bash /home/pynth/pynth/deploy/install-system.sh --pin
# Rueckgaengig (nur sudo-Regel und Akku-Abschaltung):  sudo bash /home/pynth/pynth/deploy/install-system.sh --uninstall
set -eu
[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo starten"; exit 1; }
DIR=$(cd "$(dirname "$0")" && pwd)

if [ "${1:-}" = --uninstall ]; then
    rm -f /etc/sudoers.d/pynth-system /usr/lib/systemd/system-shutdown/pynth-poweroff
    echo "sudo-Regel entfernt. Ausschalten/Update aus der Web-UI gehen nicht mehr."
    exit 0
fi

echo "== Rueckweg nach Updates (ausserhalb des Repos)"
install -d -o root -g root -m 0755 /usr/local/lib/pynth
install -o root -g root -m 0644 "$DIR/update_guard.py" /usr/local/lib/pynth/update_guard.py

echo "== Dienst-Datei"
install -o root -g root -m 0644 "$DIR/pynth.service" /etc/systemd/system/pynth.service
install -o root -g root -m 0644 "$DIR/pynth-splash.service" /etc/systemd/system/pynth-splash.service
systemctl daemon-reload
systemctl enable pynth.service >/dev/null 2>&1
systemctl enable pynth-splash.service >/dev/null 2>&1     # Startbild auf den Displays (pynth/splash.py)

echo "== Akku (PiSugar 3) nach dem Herunterfahren abschalten"
install -d -m 0755 /usr/lib/systemd/system-shutdown
install -o root -g root -m 0755 "$DIR/pynth-poweroff.sh" /usr/lib/systemd/system-shutdown/pynth-poweroff
command -v i2cset >/dev/null || echo "i2c-tools fehlt (nur mit PiSugar noetig): sudo apt install i2c-tools"

PYNTH_HOME=/home/pynth
setpin() {
    sudo -u pynth -H sh -c "cd $PYNTH_HOME/pynth && $PYNTH_HOME/pynth_venv/bin/python -m pynth --set-pin"
}
if [ "${1:-}" = --pin ]; then
    setpin; exit $?
fi

echo "== sudo-Regel (nur Ausschalten/Neustart)"
install -o root -g root -m 0440 "$DIR/pynth-system.sudoers" /etc/sudoers.d/pynth-system.new
if visudo -cqf /etc/sudoers.d/pynth-system.new; then
    mv /etc/sudoers.d/pynth-system.new /etc/sudoers.d/pynth-system
else
    rm -f /etc/sudoers.d/pynth-system.new; echo "sudo-Regel fehlerhaft, Abbruch."; exit 1
fi

echo "== PIN fuer 'Update' in der Web-UI"
if [ -f "$PYNTH_HOME/pynth-data/pin.json" ] || [ -f "$PYNTH_HOME/pynth/pin.json" ]; then
    echo "PIN ist schon gesetzt (neue PIN: dieses Skript mit --pin)"
else
    setpin || echo "Keine PIN gesetzt: Update aus der Web-UI geht erst mit PIN (Skript mit --pin)"
fi

echo
echo "Fertig. Neu starten, damit alles greift:  sudo systemctl restart pynth"
