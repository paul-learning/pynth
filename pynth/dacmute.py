"""DAC-HAT mit PCM512x-Chip (Raspberry Pi DAC Pro / IQaudio DAC+, HiFiBerry DAC+): Auto-Mute aus.

Der Chip schaltet sich nach ~21 ms digitaler Stille selbst stumm (im Treiber ab Werk an). Das
Umschalten knackt leise, und zwar jedes Mal kurz nachdem eine Note ganz ausgeklungen ist. pynth
liefert ohnehin durchgehend einen Strom, die Stummschaltung bringt also nichts.

Vor dem Oeffnen des Audio-Ausgangs (app.start_audio, Hauptschleife/HTTP, nie im Audio-Thread):
`amixer -c N sset 'Auto Mute' off`. Karten ohne diesen Regler (USB, Kopfhoerer-Buchse) melden
nur einen Fehler, der still bleibt. Nicht dauerhaft: alsactl stellt den Regler beim Booten
wieder her, darum bei jedem Oeffnen neu.
"""
from __future__ import annotations

import logging
import re
import subprocess

log = logging.getLogger("pynth.audio")

CONTROL = "Auto Mute"           # ALSA-Regler "Auto Mute Switch" des pcm512x-Treibers
_CARD = re.compile(r"\(hw:(\d+),\d+\)\s*$")


def card_of(name: str | None) -> int | None:
    """'Raspberry Pi DAC Pro: ... (hw:2,0)' -> 2; ohne hw-Nummer (Systemstandard) None."""
    m = _CARD.search(name or "")
    return int(m.group(1)) if m else None


def disable_auto_mute(name: str | None, run=subprocess.run) -> bool:
    """Auto-Mute der Karte ausschalten, falls sie den Regler hat. -> True, wenn ausgeschaltet."""
    card = card_of(name)
    if card is None:
        return False
    try:
        r = run(["amixer", "-q", "-c", str(card), "sset", CONTROL, "off"],
                capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError) as e:     # amixer fehlt oder haengt
        log.debug("amixer: %s", e)
        return False
    if r.returncode != 0:                                  # Karte ohne Auto-Mute: normal
        return False
    log.info("Auto-Mute des DAC aus (Karte %d): kein Knacksen nach dem Ausklingen", card)
    return True
