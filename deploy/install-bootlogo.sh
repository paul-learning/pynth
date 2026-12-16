#!/bin/bash
# pynth-Logo auf den Displays schon ~1 s nach dem Kernel, noch vor systemd (freiwillig, einmal als pi):
#   sudo bash /home/pynth/pynth/deploy/install-bootlogo.sh          zeigt, was es tut, fragt nach
#   sudo bash /home/pynth/pynth/deploy/install-bootlogo.sh --yes    ohne Rueckfrage
#   sudo bash /home/pynth/pynth/deploy/install-bootlogo.sh --undo   alles zurueck
# Nach einem Update, das das Startbild aendert: nochmal ausfuehren (erzeugt das Logo neu).
#
# Was es tut:
# - /usr/local/lib/pynth/bootlogo.sh (deploy/pynth-bootlogo.sh, gehoert root) und bootlogo.txt (das
#   Bild als I2C-Bytes, von "python -m pynth.splash --bootlogo")
# - cmdline.txt: " init=/usr/local/lib/pynth/bootlogo.sh". Der Kernel startet dann zuerst dieses kleine
#   Skript; es zeichnet das Logo im Hintergrund und startet sofort systemd wie sonst.
# Braucht i2ctransfer (Paket i2c-tools) und das Startbild (deploy/install-system.sh).
# Startet der Pi danach nicht: cmdline.txt auf der Boot-Partition am PC oeffnen und
# " init=/usr/local/lib/pynth/bootlogo.sh" loeschen (Sicherung daneben: cmdline.txt.vor-bootlogo).
#
# BOOTLOGO_ROOT (nur fuer Tests): alle Pfade darunter, kein root noetig; PYNTH_PYTHON: Python.
set -eu
R=${BOOTLOGO_ROOT:-}
[ -n "$R" ] || [ "$(id -u)" = 0 ] || { echo "Bitte mit sudo starten"; exit 1; }
DIR=$(cd "$(dirname "$0")" && pwd)
LIB=/usr/local/lib/pynth                 # Pfad, wie ihn der Kernel sieht (ohne $R)
INITARG="init=$LIB/bootlogo.sh"
BOOT=$R/boot/firmware
[ -d "$BOOT" ] || BOOT=$R/boot
CMDLINE=$BOOT/cmdline.txt
PY=${PYNTH_PYTHON:-/home/pynth/pynth_venv/bin/python}

if [ "${1:-}" = --undo ]; then
    if [ -f "$CMDLINE" ] && grep -qF " $INITARG" "$CMDLINE"; then
        sed -i "1s# $INITARG##" "$CMDLINE"; echo "cmdline.txt: $INITARG entfernt"
    fi
    sync                                 # erst cmdline.txt sicher auf der Karte, dann das Skript weg
    rm -f "$R$LIB/bootlogo.sh" "$R$LIB/bootlogo.txt" "$CMDLINE.vor-bootlogo"
    echo "Zurueck. Neu starten, damit es greift: sudo reboot"
    exit 0
fi

[ -f "$CMDLINE" ] || { echo "$CMDLINE nicht gefunden"; exit 1; }
if grep -q "init=" "$CMDLINE" && ! grep -qF " $INITARG" "$CMDLINE"; then
    echo "cmdline.txt hat schon ein anderes init= (z.B. erster Start noch nicht fertig). Nichts geaendert."
    exit 1
fi
command -v i2ctransfer >/dev/null || { echo "i2ctransfer fehlt: sudo apt install i2c-tools"; exit 1; }

echo "Das wird eingerichtet:"
echo "  $LIB/bootlogo.sh und bootlogo.txt (Logo als I2C-Bytes)"
grep -qF " $INITARG" "$CMDLINE" || echo "  $CMDLINE: $INITARG (Sicherung: cmdline.txt.vor-bootlogo)"
echo "Rueckgaengig: sudo bash $0 --undo"
if [ "${1:-}" != --yes ]; then
    read -r -p "Weiter? [j/N] " a
    case "$a" in j|J|y|Y) ;; *) echo "Abgebrochen."; exit 1 ;; esac
fi

install -d -m 0755 "$R$LIB"
# Bild als Benutzer pynth erzeugen (Code aus dem Repo laeuft nie als root), root schreibt die Datei
if [ -n "$R" ]; then gen() { (cd "$DIR/.." && "$PY" -S -m pynth.splash --bootlogo); }
else gen() { sudo -u pynth -H sh -c "cd $DIR/.. && $PY -S -m pynth.splash --bootlogo"; }
fi
gen > "$R$LIB/bootlogo.txt.tmp"
[ -s "$R$LIB/bootlogo.txt.tmp" ] || { rm -f "$R$LIB/bootlogo.txt.tmp"; echo "Logo nicht erzeugt"; exit 1; }
mv "$R$LIB/bootlogo.txt.tmp" "$R$LIB/bootlogo.txt"
sh -n "$DIR/pynth-bootlogo.sh"           # nie ein kaputtes init einrichten
install -m 0755 "$DIR/pynth-bootlogo.sh" "$R$LIB/bootlogo.sh"
sync                                     # erst das Skript sicher auf der Karte, dann cmdline.txt
if ! grep -qF " $INITARG" "$CMDLINE"; then
    [ -e "$CMDLINE.vor-bootlogo" ] || cp "$CMDLINE" "$CMDLINE.vor-bootlogo"
    sed -i "1s#[[:space:]]*\$# $INITARG#" "$CMDLINE"
fi
sync
echo "Fertig. Neu starten: sudo reboot"
echo "  Danach: Logo nach etwa 8 s, ab ~15 s die Animation (journalctl -b -u pynth-splash)"
