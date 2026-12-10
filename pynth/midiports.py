"""MIDI-Portnamen: welche Ports pynth oeffnet, wie sie heissen, Netzwerk-MIDI (rtpmidid).

Netzwerk-MIDI (RTP-MIDI, Apples "Network MIDI") macht der Dienst rtpmidid
(deploy/install-netmidi.sh). Er meldet den Pi im Netz als "<Hostname>" an (Port 5004). Verbindet
sich ein Mac, PC oder Tablet damit, legt rtpmidid fuer diese Gegenstelle einen ALSA-Port an,
z.B. "rtpmidid:MacBook 128:1". pynth sieht ihn wie ein USB-Keyboard: als Eingang (midi.py:
Noten, CC, Clock) und als Ausgang (clockout.py: MIDI-Clock, Start, Stop). Feste Gegenstellen
(`[connect_to]` in /etc/rtpmidid/default.ini) verbinden sich, sobald pynth ihren Port oeffnet.

Namen wie von rtmidi unter Linux: "<ALSA-Client>:<Port> <Client-Nr>:<Port-Nr>".
"""
from __future__ import annotations

import re
import socket

from .i18n import Msg

IGNORE_PORTS = ("Midi Through", "RtMidi")      # ALSA-Durchreiche und pynth selbst
NET_CLIENT = "rtpmidid"
# Steuer-Ports von rtpmidid, keine Gegenstellen: ein Abo darauf wuerde pynth selbst im Netz
# anmelden ("Network"/"Network Export", Standard-Einstellung von rtpmidid).
NET_CONTROL = ("Network", "Network Export")
SEQ_CLIENTS = "/proc/asound/seq/clients"
_NUM = re.compile(r"\s+\d+:\d+$")


def split(name: str) -> tuple[str, str]:
    """("ALSA-Client", "Port") ohne die Nummern am Ende; ohne ":" ist alles der Port."""
    base = _NUM.sub("", name)
    client, sep, port = base.partition(":")
    return (client, port) if sep else ("", base)


def is_network(name: str) -> bool:
    return split(name)[0] == NET_CLIENT


def usable(name: str) -> bool:
    """Port, den pynth oeffnet (Eingang wie Ausgang)."""
    if any(name.startswith(i) for i in IGNORE_PORTS):
        return False
    client, port = split(name)
    return not (client == NET_CLIENT and port in NET_CONTROL)


def label(name: str):
    """Anzeige in der Web-UI: Netzwerk-Ports als "<Gegenstelle> (Netzwerk)", sonst der Name."""
    if is_network(name):
        return Msg("{name} (Netzwerk)", name=split(name)[1])
    return name


def labels(names) -> dict:
    return {n: label(n) for n in names}


def net_status(path: str = SEQ_CLIENTS) -> dict:
    """Laeuft rtpmidid (ALSA-Client vorhanden)? name = so heisst der Pi im Netz."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            on = f'"{NET_CLIENT}"' in f.read()
    except OSError:
        on = False
    return {"on": on, "name": socket.gethostname() if on else ""}
