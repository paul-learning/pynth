"""Zentrales Parametermodell.

Jeder Regler existiert genau einmal hier. Web-UI, MIDI-CC-Mapping, Presets und
Engine benutzen alle dieselbe ID (z.B. "filter.cutoff"). MIDI und Web-Slider
arbeiten mit normalisierten Werten 0..1; die Umrechnung in echte Werte
(Hz, Sekunden, ...) passiert nur hier.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict, replace

from . import events
from .events import EventBus

WAVES = ("sine", "saw", "square", "triangle")


@dataclass(frozen=True)
class Param:
    id: str
    label: str
    group: str
    min: float = 0.0
    max: float = 1.0
    default: float | str = 0.0
    curve: str = "lin"          # "lin" | "exp" (fuer Hz und Zeiten)
    step: float = 0.0           # >0 rastet ein (Oktaven, Halbtoene, ...)
    unit: str = ""
    choices: tuple = field(default_factory=tuple)
    preset: bool = True         # False = nicht Teil des Klangs (Preset laden laesst den Wert stehen)
    limits: tuple = ()          # (lo, hi): Bereich min..max ist in der Web-UI einstellbar, in diesen Grenzen
    labels: tuple = ()          # Anzeige je Auswahl (gleiche Reihenfolge wie choices); leer = Wert zeigen

    @property
    def is_choice(self) -> bool:
        return bool(self.choices)

    def clamp(self, value):
        if self.is_choice:
            if isinstance(value, (int, float)):
                return self.choices[max(0, min(int(value), len(self.choices) - 1))]
            if isinstance(value, str):
                value = RENAMED_VALUES.get(value, value)    # alte deutsche Werte (aus/an)
            return value if value in self.choices else self.default
        v = max(self.min, min(self.max, float(value)))
        if self.step:
            v = round(v / self.step) * self.step
        return v

    def from_norm(self, x: float):
        x = max(0.0, min(1.0, float(x)))
        if self.is_choice:
            return self.choices[min(int(x * len(self.choices)), len(self.choices) - 1)]
        if self.curve == "exp":
            v = self.min * (self.max / self.min) ** x
        else:
            v = self.min + x * (self.max - self.min)
        return self.clamp(v)

    def to_norm(self, value) -> float:
        if self.is_choice:
            i = self.choices.index(value) if value in self.choices else 0
            return (i + 0.5) / len(self.choices)
        v = float(value)
        if self.curve == "exp":
            return math.log(v / self.min) / math.log(self.max / self.min)
        return (v - self.min) / (self.max - self.min)


def _osc(n, wave, octave):
    g = f"osc{n}"
    return [
        Param(f"{g}.wave", "Wellenform", g, default=wave, choices=WAVES),
        Param(f"{g}.octave", "Oktave", g, -2, 2, octave, step=1),
    ]


# Reihenfolge hier = Reihenfolge der Bereiche in der Web-UI
PARAMS: list[Param] = [
    *_osc(1, "saw", 0),
    *_osc(2, "square", 0),
    Param("osc2.detune", "Verstimmung", "osc2", -50, 50, 7, unit="ct"),
    Param("bend.range", "Pitchbend", "osc2", 0, 12, 2, step=1, unit="HT"),
    Param("noise.type", "Farbe", "noise", default="white", choices=("white", "pink")),

    # Spielweise: poly (8 Stimmen) oder mono (eine Stimme, zuletzt gedrueckte Taste gewinnt,
    # Loslassen springt zur noch gehaltenen zurueck). Legato (nur mono): gebundene Noten schlagen
    # die Huellkurve nicht neu an. Glide: Tonhoehe gleitet von der letzten Note, 0 = aus.
    Param("voice.mode", "Modus", "voice", default="poly", choices=("poly", "mono")),
    Param("voice.legato", "Legato", "voice", default="on", choices=("off", "on"), labels=("aus", "an")),
    Param("glide.time", "Glide", "voice", 0, 1, 0.0, unit="s"),
    # Spielhilfen (nicht Teil des Klangs, z.B. Encoder-Ebene "global"): wie viele Stimmen poly
    # spielen (1-8), und alles um Halbtoene verschieben (wirkt auch auf klingende Noten)
    Param("voice.count", "Stimmen", "voice", 1, 8, 8, step=1, preset=False),
    Param("voice.transpose", "Transponieren", "voice", -12, 12, 0, step=1, unit="HT", preset=False),

    Param("mix.osc1", "Osc 1", "mix", 0, 1, 0.6),
    Param("mix.osc2", "Osc 2", "mix", 0, 1, 0.3),
    Param("mix.noise", "Noise", "mix", 0, 1, 0.0),
    # Master: Lautstaerke des Geraets, nicht Teil des Klangs (Preset-Wechsel aendert sie nicht)
    Param("master.volume", "Master", "mix", 0, 1, 0.7, preset=False),

    Param("env.attack", "Attack", "env", 0.002, 8, 0.01, curve="exp", unit="s"),
    Param("env.decay", "Decay", "env", 0.01, 8, 0.4, curve="exp", unit="s"),
    Param("env.sustain", "Sustain", "env", 0, 1, 0.7),
    Param("env.release", "Release", "env", 0.01, 10, 0.5, curve="exp", unit="s"),

    Param("filter.cutoff", "Cutoff", "filter", 40, 18000, 2500, curve="exp", unit="Hz"),
    Param("filter.resonance", "Resonanz", "filter", 0, 1, 0.2),
    Param("filter.drive", "Drive", "filter", 0, 1, 0.0),
    # Filter-Huellkurve: die Amp-ADSR (env.*) bewegt auch den Cutoff, -1..+1 = -4..+4 Oktaven
    Param("filter.env_amount", "Env Amount", "filter", -1, 1, 0.0),

    Param("lfo.wave", "Wellenform", "lfo", default="sine", choices=("sine", "triangle", "square", "saw")),
    Param("lfo.target", "Ziel", "lfo", default="filter", choices=("off", "filter", "pitch", "volume"),
          labels=("aus", "Filter", "Tonhöhe", "Lautstärke")),
    Param("lfo.rate", "Rate", "lfo", 0.05, 20, 2.0, curve="exp", unit="Hz"),
    Param("lfo.depth", "Tiefe", "lfo", 0, 1, 0.0),

    # Ein Regler fuer Mix und Feedback zusammen (siehe delay_mix_feedback)
    Param("fx.delay", "Delay", "fx", 0, 1, 0.0),
    Param("fx.delay_time", "Delay Zeit", "fx", 0.05, 1.5, 0.35, curve="exp", unit="s"),
    Param("fx.reverb_mix", "Hall Mix", "fx", 0, 1, 0.15),
    Param("fx.reverb_size", "Hall Größe", "fx", 0, 1, 0.6),
    # Analog-Charakter: Drift/Streuung, freie Oszillatoren, RC-Attack, Waerme. 0 = rein digital
    Param("fx.analog", "Analog", "fx", 0, 1, 0.5),

    # Arpeggiator (arp.py): Tempo = looper.bpm, laeuft der Looper, synchron zu dessen Raster.
    # Spielhilfe wie der Looper, nicht Teil des Klangs. an/aus per "L" auf eine Taste legbar.
    # Ein Regler fuer an/aus und Hold (ein Knob reicht): hold = Muster laeuft nach dem Loslassen
    # weiter, der naechste Akkord ersetzt den alten
    Param("arp.on", "Arp", "arp", default="off", choices=("off", "on", "hold"), labels=("aus", "an", "Hold"),
          preset=False),
    Param("arp.mode", "Muster", "arp", default="up", choices=("up", "down", "updown", "random"),
          labels=("hoch", "runter", "hoch-runter", "Zufall"), preset=False),
    Param("arp.rate", "Teilung", "arp", default="1/8", choices=("1/4", "1/8", "1/16", "1/8T"),
          labels=("1/4", "1/8", "1/16", "1/8 T"), preset=False),
    Param("arp.octaves", "Oktaven", "arp", 1, 3, 1, step=1, preset=False),

    # Looper (nicht Teil des Klangs: Preset laden laesst die Werte stehen)
    # BPM: Bereich in der Web-UI einstellbar (z.B. 60-180 fuer feine Schritte am Knob)
    Param("looper.bpm", "BPM", "looper", 60, 180, 120, step=1, unit="BPM", preset=False,
          limits=(30, 300)),
    Param("looper.bars", "Takte", "looper", 1, 32, 4, step=1, preset=False),
    # Stufenregler: links = aus, dann Viertel, Achtel, Sechzehntel
    Param("looper.quantize", "Quantisierung", "looper", default="off",
          choices=("off", "1/4", "1/8", "1/16"), labels=("aus", "1/4", "1/8", "1/16"), preset=False),
    Param("looper.click", "Click", "looper", default="off", choices=("off", "on"), labels=("aus", "an"),
          preset=False),
    Param("looper.click_level", "Click Lautst.", "looper", 0, 1, 0.5, preset=False),
    # Takt: intern (BPM-Regler), von einer MIDI-Clock (Drum-Machine, midiclock.py) oder
    # intern und als Master an die MIDI-Ausgaenge senden (clockout.py)
    Param("looper.sync", "Sync", "looper", default="off", choices=("off", "midi", "send"),
          labels=("intern", "MIDI-Clock", "Master"), preset=False),
    # Netzwerk-MIDI (rtpmidid, midiports.py): aus = pynth hoert nicht auf Netzwerk-Ports und sendet
    # keine Clock dorthin (andere im WLAN koennen dann nichts spielen)
    Param("looper.netmidi", "Netzwerk-MIDI", "looper", default="on", choices=("off", "on"),
          labels=("aus", "an"), preset=False),
]

# Umbenannte Parameter (alte ID -> neue ID). Gilt fuer Presets, state.json und midi_map.json.
RENAMED = {"osc1.level": "mix.osc1", "osc2.level": "mix.osc2", "noise.level": "mix.noise",
           "fx.delay_mix": "fx.delay"}
# Entfallene Parameter: werden beim Laden still ignoriert (fx.delay_feedback ist in fx.delay
# aufgegangen, looper.speed wurde looper.bpm, arp.hold ist ein Wert von arp.on)
DROPPED = {"fx.delay_feedback", "looper.speed", "arp.hold"}
# Umbenannte Auswahlwerte: gespeichert wird sprachneutral, die Anzeige kommt aus Param.labels (#75).
# Gilt ueberall, wo ein Wert gesetzt wird (Presets, state.json, Web-API).
RENAMED_VALUES = {"aus": "off", "an": "on"}
# Nur fuer Knob-/CC-Belegungen (controller.json, midi_map.json): der Tempo-Knob bleibt Tempo-Knob.
# Werte werden nicht uebernommen (x-fach ist etwas anderes als BPM).
RENAMED_CONTROLS = {**RENAMED, "looper.speed": "looper.bpm", "arp.hold": "arp.on"}

DELAY_MIX_MAX = 0.6                       # fx.delay 1 -> Mix 0.6
DELAY_FB_MIN, DELAY_FB_MAX = 0.15, 0.85   # bleibt unter der Selbstoszillation


def delay_mix_feedback(x: float) -> tuple[float, float]:
    """fx.delay 0..1 -> (Mix, Feedback). 0 = kein Echo, 1 = viel, langes Echo."""
    return DELAY_MIX_MAX * x, DELAY_FB_MIN + (DELAY_FB_MAX - DELAY_FB_MIN) * x


def delay_from_mix(mix: float) -> float:
    """Alter Wert fx.delay_mix -> fx.delay (gleich lautes Echo wie vorher)."""
    return max(0.0, min(1.0, float(mix) / DELAY_MIX_MAX))

GROUP_LABELS = {
    "osc1": "Oszillator 1", "osc2": "Oszillator 2", "noise": "Noise", "voice": "Stimmen",
    "mix": "Mix",
    "env": "Hüllkurve (ADSR)", "filter": "Ladder-Filter", "lfo": "LFO", "fx": "Effekte", "arp": "Arpeggiator",
    "looper": "Looper",
}


class ParamStore:
    """Haelt die aktuellen Werte und meldet Aenderungen ueber den Event-Bus (Web-UI)."""

    def __init__(self, bus: EventBus | None = None):
        self.bus = bus or EventBus()
        self.params = {p.id: p for p in PARAMS}
        self.values = {p.id: p.default for p in PARAMS}
        self.preset_name = "Init"
        self.dirty = False

    # --- Werte ---------------------------------------------------------
    def set(self, pid: str, value, source: str = "api") -> bool:
        p = self.params.get(pid)
        if p is None:
            return False
        v = p.clamp(value)
        if self.values[pid] == v:
            return True
        self.values[pid] = v      # einzelne dict-Zuweisung ist atomar (GIL)
        self.dirty = True
        self.bus.publish(events.PARAM, {"id": pid, "value": v, "source": source})
        return True

    def set_norm(self, pid: str, x: float, source: str = "midi") -> bool:
        p = self.params.get(pid)
        return p is not None and self.set(pid, p.from_norm(x), source)

    def load_flat(self, flat: dict, name: str | None = None):
        for pid, p in self.params.items():
            if not p.preset and pid not in flat:
                continue                    # z.B. Looper-BPM: Preset-Wechsel aendert es nicht
            self.values[pid] = p.clamp(flat.get(pid, p.default))
        if name:
            self.preset_name = name
        self.dirty = True
        self.bus.publish(events.VALUES, {"values": dict(self.values), "preset": self.preset_name})

    def schema(self) -> list[dict]:
        return [asdict(self.params[p.id]) for p in PARAMS]

    # --- einstellbarer Bereich (z.B. Looper-BPM) ----------------------
    def set_range(self, pid: str, lo: float, hi: float) -> bool:
        p = self.params.get(pid)
        if p is None or not p.limits:
            return False
        a, b = p.limits
        lo, hi = max(a, min(b, float(lo))), max(a, min(b, float(hi)))
        if hi <= lo * 1.01:                 # min muss deutlich unter max liegen
            return False
        np_ = replace(p, min=round(lo, 3), max=round(hi, 3))
        self.params[pid] = np_
        self.dirty = True
        self.bus.publish(events.SCHEMA, asdict(np_))
        self.set(pid, self.values[pid], source="range")    # aktuellen Wert in den Bereich holen
        return True

    def schema_of(self, pid: str) -> dict | None:
        p = self.params.get(pid)
        return asdict(p) if p else None

    def ranges(self) -> dict:
        """Geaenderte Bereiche fuer state.json: {pid: [min, max]}"""
        base = {p.id: p for p in PARAMS}
        return {pid: [p.min, p.max] for pid, p in self.params.items()
                if p.limits and (p.min, p.max) != (base[pid].min, base[pid].max)}
