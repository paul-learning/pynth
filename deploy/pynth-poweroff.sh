#!/bin/sh
# Schaltet den PiSugar 3 (Akku-Platine) nach dem Herunterfahren aus, sonst liefert er weiter Strom
# und der Akku leert sich. Installiert von deploy/install-system.sh als
#   /usr/lib/systemd/system-shutdown/pynth-poweroff
# systemd ruft es als root ganz am Ende auf: alle Dienste sind beendet, die Dateisysteme
# ausgehaengt bzw. nur noch lesbar. $1 = poweroff, halt, reboot oder kexec.
#
# Der PiSugar zaehlt DELAY Sekunden herunter und schaltet erst dann die 5 V ab (Register 0x09 und
# Bit 5 von 0x02, laut Datenblatt "Output switch with delay"). Bis dahin ist der Pi laengst aus.
# Ohne PiSugar oder ohne i2c-tools passiert nichts. Fehler halten das Ausschalten nie auf.
#
# PYNTH_PATH (nur fuer Tests): Suchpfad fuer i2cget/i2cset.
[ "${1:-}" = poweroff ] || exit 0
export PATH="${PYNTH_PATH:-/usr/sbin:/usr/bin:/sbin:/bin}"   # beim Herunterfahren ist evtl. keiner gesetzt
BUS=1 ADDR=0x57 DELAY=10

say() { echo "pynth-poweroff: $*" > /dev/kmsg; } 2>/dev/null
get() { timeout 2 i2cget -y "$BUS" "$ADDR" "$1" b 2>/dev/null; }
set_() { timeout 2 i2cset -y "$BUS" "$ADDR" "$1" "$2" b 2>/dev/null; }

# Ist das wirklich ein PiSugar? (An 0x57 kann auch ein EEPROM haengen, da darf nichts hin.)
is_pisugar() {
    pct=$(get 0x2a) && high=$(get 0x22) || return 1
    [ $((pct)) -le 100 ] && [ $((high)) -ge 9 ] && [ $((high)) -le 17 ]   # High-Byte: 2,3 bis 4,6 V
}

cut_power() {
    set_ 0x0b 0x29 || return 1                 # Schreibschutz auf
    set_ 0x09 "$DELAY" || return 1             # erst die Wartezeit, dann der Schalter
    [ "$(($(get 0x09 || echo 0)))" -eq "$DELAY" ] || return 1   # nie ohne Wartezeit abschalten
    ctr=$(get 0x02) || return 1
    set_ 0x02 $((ctr & 0xDF)) || return 1      # nur Bit 5 loeschen: Countdown laeuft
    set_ 0x0b 0x00
    return 0
}

command -v i2cget >/dev/null && command -v i2cset >/dev/null || exit 0
for _ in 1 2 3; do
    if is_pisugar && cut_power; then
        say "PiSugar schaltet in $DELAY s ab"
        exit 0
    fi
    sleep 0.2
done
say "PiSugar nicht abgeschaltet (keiner da oder keine Antwort)"
exit 0
