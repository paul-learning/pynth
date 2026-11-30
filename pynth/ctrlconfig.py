"""controller.json: Aufbau, Standardwerte und Laden (ohne Zustand, ohne Lock).

Der Controller (controller.py) haelt die geladene Konfiguration und schreibt sie zurueck.
"""
from __future__ import annotations

import copy

from .params import RENAMED_CONTROLS as RENAMED

N_KNOBS = 8
N_PADS = 4
TAKEOVER_MODES = ("jump", "pickup")
TRANSPORT = ("record", "stop", "play", "bar_add", "bar_remove")    # Looper-Tasten (Takt +/-: Vor/Zurueck)
TRANSPORT_LABELS = ("Record", "Stop", "Play", "Takt +", "Takt −")

DEFAULT_CONFIG = {
    # Eingaenge: "cc:<kanal>:<nummer>", "note:<kanal>:<nummer>" oder "pc:<kanal>:<nummer>"
    # (Program Change), Kanal 1-16, None = nicht eingerichtet
    "knobs": [None] * N_KNOBS,
    "pads": [None] * N_PADS,
    "modwheel": {"input": "cc:*:1", "param": "lfo.depth"},     # * = jeder Kanal
    # Weiter-Taste: jeder Druck schaltet zur naechsten Bank (1 -> 2 -> 3 -> 4 -> 1).
    # Fuer Controller, deren Pads alle dasselbe senden (Graphite M25: Note 0 bzw. CC 0).
    "next_bank": ["note:*:0", "cc:*:0"],
    # Looper-Tasten Record, Stop, Play, Takt +, Takt - (anlernbar). MMC (Sysex) geht immer, ohne Anlernen.
    "transport": [None] * len(TRANSPORT),
    # "jump": Knob setzt sofort seinen Wert (voller Weg, kann nach Bankwechsel springen)
    # "pickup": Soft-Takeover, Knob greift erst, wenn er den aktuellen Wert ueberstreicht
    "takeover": "jump",
    # Jede Bank startet leer und wird selbst belegt: Pad waehlen, "L" am Regler, Knob drehen.
    "banks": [{"name": "", "params": [None] * N_KNOBS} for _ in range(N_PADS)],
}


def parse(data, known: set | dict) -> dict:
    """Gespeicherte controller.json -> vollstaendige Konfiguration. Fehlendes bekommt den
    Default, unbekannte oder alte Regler-IDs werden uebersetzt bzw. geleert (known = gueltige IDs)."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(data, dict):
        return cfg
    for key, n in (("knobs", N_KNOBS), ("pads", N_PADS), ("transport", len(TRANSPORT))):
        vals = list(data.get(key) or [])[:n]
        cfg[key] = vals + [None] * (n - len(vals))
    nb = data.get("next_bank")
    if isinstance(nb, list):
        cfg["next_bank"] = [x for x in nb if isinstance(x, str)]
    if data.get("takeover") in TAKEOVER_MODES:
        cfg["takeover"] = data["takeover"]
    if isinstance(data.get("modwheel"), dict):
        cfg["modwheel"].update(data["modwheel"])
    banks = data.get("banks")
    if isinstance(banks, list):
        for i, b in enumerate(banks[:N_PADS]):
            if not isinstance(b, dict):
                continue
            ps = list(b.get("params") or [])[:N_KNOBS]
            ps = [RENAMED.get(p, p) if isinstance(p, str) else p for p in ps]   # alte IDs
            ps = [p if p in known else None for p in ps]
            ps += [None] * (N_KNOBS - len(ps))
            cfg["banks"][i] = {"name": str(b.get("name") or ""), "params": ps}
    return cfg


def matches(spec: str | None, kind: str, channel: int, number: int) -> bool:
    """Passt ein MIDI-Ereignis auf den Eingang spec ("cc:<kanal>:<nummer>", Kanal * = jeder)?"""
    if not spec:
        return False
    try:
        k, ch, num = spec.split(":")
    except ValueError:
        return False
    return k == kind and (ch == "*" or int(ch) == channel) and int(num) == number
