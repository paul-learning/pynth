#!/bin/bash
# Pi schneller hochfahren: schaltet ab, was ein Synth nicht braucht. Freiwillig, einmal als pi:
#   sudo bash /home/pynth/pynth/deploy/install-fastboot.sh          zeigt, was es tut, fragt nach
#   sudo bash /home/pynth/pynth/deploy/install-fastboot.sh --yes    ohne Rueckfrage
#   sudo bash /home/pynth/pynth/deploy/install-fastboot.sh --undo   alles zurueck
# Danach neu starten und vergleichen:  systemd-analyze; journalctl -u pynth -b | grep Startzeit
#
# Was es tut (nur, was da ist, und nur einmal):
# - cloud-init aus (/etc/cloud/cloud-init.disabled). Liegt beim Booten vor pynth (sysinit.target)
#   und richtet nur beim allerersten Start Benutzer und WLAN ein; danach braucht es keiner. Das WLAN
#   bleibt: NetworkManager/netplan haben die Einstellungen schon.
# - Dienste aus: NetworkManager-wait-online (pynth wartet nicht aufs Netz), ModemManager, cups,
#   triggerhappy, und die Timer apt-daily, apt-daily-upgrade, man-db (die laufen sonst mitten im
#   Spielen und machen Last, Updates holt man von Hand: sudo apt update && sudo apt full-upgrade).
# - config.txt: disable_splash=1, boot_delay=0 (eigener [all]-Block, --undo entfernt genau den).
# - cmdline.txt: quiet (weniger Kernel-Ausgaben auf der Konsole).
# Bleibt, wie es ist: NetworkManager/WLAN/Hotspot, avahi (pynth.local), Bluetooth (BLE-MIDI),
# rtpmidid, ssh, I2C, DAC.
#
# FASTBOOT_ROOT (nur fuer Tests): alle Pfade darunter, kein root noetig.
set -eu
R=${FASTBOOT_ROOT:-}
[ -n "$R" ] || [ "$(id -u)" = 0 ] || { echo "Bitte mit sudo starten"; exit 1; }

STATE=$R/var/lib/pynth-fastboot          # merkt sich, was dieses Skript geaendert hat (fuer --undo)
CLOUD=$R/etc/cloud
BOOT=$R/boot/firmware
[ -d "$BOOT" ] || BOOT=$R/boot           # aeltere Pi-OS-Versionen
CONFIG=$BOOT/config.txt
CMDLINE=$BOOT/cmdline.txt
BEGIN="# pynth-fastboot: Anfang (deploy/install-fastboot.sh --undo entfernt diesen Block)"
END="# pynth-fastboot: Ende"
UNITS="NetworkManager-wait-online.service ModemManager.service cups.service cups-browsed.service
triggerhappy.service triggerhappy.socket apt-daily.timer apt-daily-upgrade.timer man-db.timer"

enabled() { systemctl is-enabled "$1" 2>/dev/null | grep -qx enabled; }

# Sicherung neben der Datei auf der Boot-Partition (FAT): liest jeder PC mit SD-Kartenleser, falls
# der Pi nicht mehr startet. Nur die erste Sicherung zaehlt (Stand vor diesem Skript).
backup() { [ -e "$1.vor-fastboot" ] || cp "$1" "$1.vor-fastboot"; }

# Nur ein vollstaendiger Block (Anfang, danach Ende) wird entfernt, samt der Leerzeile davor.
# Fehlt das Ende (von Hand geaendert), bleibt die Datei, wie sie ist: sonst ginge alles bis zum
# Dateiende mit (z.B. spaeter angehaengte dtoverlay-Zeilen fuer DAC oder I2C).
has_block() {
    awk -v b="$BEGIN" -v e="$END" '$0 == b { s = 1 } $0 == e && s { ok = 1 } END { exit !ok }' "$1"
}
strip_block() {
    awk -v b="$BEGIN" -v e="$END" '
        inb { if ($0 == e) inb = 0; next }
        $0 == b { inb = 1; blank = 0; next }
        { if (blank) print ""; blank = 0 }
        $0 == "" { blank = 1; next }
        { print }
        END { if (blank) print "" }' "$1" > "$1.tmp" && mv "$1.tmp" "$1"
}

if [ "${1:-}" = --undo ]; then
    if [ -f "$STATE/cloud-init" ]; then
        rm -f "$CLOUD/cloud-init.disabled"; echo "cloud-init wieder an"
    fi
    if [ -f "$STATE/units" ]; then
        while read -r u; do
            [ -n "$u" ] && systemctl enable "$u" >/dev/null 2>&1 && echo "$u wieder an"
        done < "$STATE/units"
    fi
    if [ -f "$CONFIG" ] && grep -qxF "$BEGIN" "$CONFIG"; then
        if has_block "$CONFIG"; then
            strip_block "$CONFIG"; echo "config.txt: Block entfernt"
        else
            echo "config.txt: pynth-fastboot-Block unvollstaendig, bitte von Hand entfernen (Datei bleibt)"
        fi
    fi
    if [ -f "$STATE/quiet" ] && [ -f "$CMDLINE" ]; then
        sed -i '1s/ quiet\([[:space:]]*\)$/\1/' "$CMDLINE"; echo "cmdline.txt: quiet entfernt"
    fi
    sync
    grep -qxF "$BEGIN" "$CONFIG" 2>/dev/null || rm -f "$CONFIG.vor-fastboot"
    rm -f "$CMDLINE.vor-fastboot"
    rm -rf "$STATE"
    echo "Zurueck. Neu starten, damit es greift: sudo reboot"
    exit 0
fi

# ---- Plan: nur, was da ist und noch nicht gemacht ----
plan_cloud=0; plan_units=""; plan_config=0; plan_quiet=0
if [ -d "$CLOUD" ] && [ ! -e "$CLOUD/cloud-init.disabled" ]; then
    if [ -e "$R/var/lib/cloud/instance/boot-finished" ]; then
        plan_cloud=1
    else
        echo "cloud-init: erster Start noch nicht fertig, bleibt an (spaeter nochmal ausfuehren)"
    fi
fi
for u in $UNITS; do
    if enabled "$u"; then plan_units="$plan_units $u"; fi
done
if [ -f "$CONFIG" ] && ! grep -qxF "$BEGIN" "$CONFIG"; then
    plan_config=1
fi
if [ -f "$CMDLINE" ] && ! grep -qw quiet "$CMDLINE"; then
    plan_quiet=1
fi

if [ $plan_cloud = 0 ] && [ -z "$plan_units" ] && [ $plan_config = 0 ] && [ $plan_quiet = 0 ]; then
    echo "Nichts zu tun, alles schon so."
    exit 0
fi
echo "Das wird geaendert:"
[ $plan_cloud = 1 ] && echo "  cloud-init aus (beim Booten vor pynth, ca. 9 s)"
for u in $plan_units; do echo "  $u aus"; done
[ $plan_config = 1 ] && echo "  $CONFIG: disable_splash=1, boot_delay=0"
[ $plan_quiet = 1 ] && echo "  $CMDLINE: quiet"
echo "Rueckgaengig: sudo bash $0 --undo"
if [ $plan_config = 1 ] || [ $plan_quiet = 1 ]; then
    echo "Sicherung: $BOOT/*.vor-fastboot (am PC lesbar, falls der Pi nicht startet)"
fi
if [ "${1:-}" != --yes ]; then
    read -r -p "Weiter? [j/N] " a
    case "$a" in j|J|y|Y) ;; *) echo "Abgebrochen."; exit 1 ;; esac
fi

# ---- Ausfuehren ----
mkdir -p "$STATE"
if [ $plan_cloud = 1 ]; then
    touch "$CLOUD/cloud-init.disabled" "$STATE/cloud-init"
fi
for u in $plan_units; do
    systemctl disable "$u" >/dev/null 2>&1 && echo "$u" >> "$STATE/units"
done
if [ $plan_config = 1 ]; then
    backup "$CONFIG"
    printf '\n%s\n[all]\ndisable_splash=1\nboot_delay=0\n%s\n' "$BEGIN" "$END" >> "$CONFIG"
fi
if [ $plan_quiet = 1 ]; then
    backup "$CMDLINE"
    sed -i '1s/[[:space:]]*$/ quiet/' "$CMDLINE"
    touch "$STATE/quiet"
fi
sync                                     # Boot-Partition (FAT) sicher auf die Karte, vor dem reboot
echo "Fertig. Neu starten, dann vergleichen: sudo reboot"
echo "  systemd-analyze; journalctl -u pynth -b | grep Startzeit"
