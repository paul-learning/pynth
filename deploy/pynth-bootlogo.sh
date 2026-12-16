#!/bin/sh
# pynth-Logo auf den Displays, noch bevor systemd laeuft (~1 s nach dem Kernel statt ~9 s spaeter).
# Wird vom Kernel als erstes Programm gestartet (init= in cmdline.txt, eingerichtet von
# deploy/install-bootlogo.sh) und startet danach sofort das normale init (systemd). Das Zeichnen
# laeuft im Hintergrund und haelt den Start nicht auf. Danach uebernimmt das Startbild
# (pynth-splash.service) und dann pynth.
#
# WICHTIG: Dieses Skript muss immer bis "exec /sbin/init" kommen, sonst startet der Pi nicht.
# Darum kein "set -e", alles Unsichere in einer Unter-Shell im Hintergrund, Fehler egal.
# Rueckweg, falls doch: cmdline.txt auf der Boot-Partition am PC oeffnen und
# " init=/usr/local/lib/pynth/bootlogo.sh" loeschen (Sicherung: cmdline.txt.vor-bootlogo).
#
# PYNTH_* nur fuer Tests.
PATH=${PYNTH_PATH:-/usr/sbin:/usr/bin:/sbin:/bin}       # der Kernel setzt keinen PATH
LOGO=${PYNTH_BOOTLOGO:-/usr/local/lib/pynth/bootlogo.txt}
DEV=${PYNTH_DEV:-/dev}
INIT=${PYNTH_INIT:-/sbin/init}
KMSG=${PYNTH_KMSG:-/dev/kmsg}
# Meldungen ins Kernel-Log (mit Zeit seit dem Einschalten): dmesg | grep pynth-bootlogo
say() { echo "pynth-bootlogo: $*" >> "$KMSG" 2>/dev/null; }

# /dev: haengt der Kernel devtmpfs nicht selbst ein, gibt es dort vor systemd weder /dev/i2c-N noch
# /dev/kmsg. Dann hier einhaengen (systemd nimmt das vorhandene, wie bei CONFIG_DEVTMPFS_MOUNT).
# Im Vordergrund, damit es nicht mit systemd um /dev rennt; Fehler egal.
if [ -r "$LOGO" ] && [ -z "${PYNTH_DEV:-}" ] && ! mountpoint -q /dev 2>/dev/null; then
    mount -t devtmpfs devtmpfs /dev 2>/dev/null
fi

if [ -r "$LOGO" ]; then
    (
        # Bus-Treiber laden: i2c-gpio legt die Busse aus config.txt an, i2c-dev die /dev/i2c-N
        say "start"
        modprobe -q -a i2c-gpio i2c-dev || say "modprobe fehlgeschlagen"
        say "Treiber geladen"
        ready=""
        missing=""
        # Zeile: BUS ANZAHL BYTES... (pynth.splash --bootlogo)
        while read -r bus count bytes; do
            case " $missing " in *" $bus "*) continue ;; esac
            case " $ready " in
                *" $bus "*) ;;
                *)  n=0                                   # Bus kommt nach dem Laden der Treiber
                    while [ ! -e "$DEV/i2c-$bus" ] && [ $n -lt 40 ]; do sleep 0.05; n=$((n + 1)); done
                    if [ -e "$DEV/i2c-$bus" ]; then ready="$ready $bus"; say "Bus $bus da"
                    else missing="$missing $bus"; say "Bus $bus fehlt"; continue; fi ;;
            esac
            # shellcheck disable=SC2086  # bytes soll in einzelne Argumente zerfallen
            i2ctransfer -y "$bus" "w$count@0x3c" $bytes || { missing="$missing $bus"; say "Bus $bus: Schreiben fehlgeschlagen"; }
        done < "$LOGO"
        say "Logo fertig (Busse:$ready, fehlen:$missing)"
        # Rechte wie spaeter von udev (Gruppe i2c), damit das Startbild nicht auf udev warten muss
        for bus in $ready; do chgrp i2c "$DEV/i2c-$bus" && chmod g+rw "$DEV/i2c-$bus"; done
    ) </dev/null >/dev/null 2>&1 &
fi
exec "$INIT" "$@"
