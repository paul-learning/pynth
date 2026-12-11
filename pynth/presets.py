"""Presets als JSON-Dateien.

Format (verschachtelt nach Gruppe, Schluessel = Teil nach dem Punkt):
{
  "name": "Warm Pad",
  "osc1":   {"wave": "saw", "octave": 0},
  "osc2":   {"wave": "sine", "octave": 0, "detune": 5},
  "noise":  {"type": "white"},
  "mix":    {"osc1": 0.5, "osc2": 0.3, "noise": 0.0},
  "env":    {"attack": 0.5, "decay": 1.0, "sustain": 0.7, "release": 2.0},
  "filter": {"cutoff": 1000, "resonance": 0.5, "drive": 0.0, "env_amount": 0.3},
  "lfo":    {"wave": "sine", "target": "filter", "rate": 0.3, "depth": 0.2},
  "fx":     {"delay": 0.2, "delay_time": 0.35, "reverb_mix": 0.3, "reverb_size": 0.7}
}
Fehlende Werte bekommen den Default, unbekannte werden ignoriert. Werte, die nicht zum Klang
gehoeren (Param.preset=False, z.B. Master-Lautstaerke, Looper-BPM), stehen nicht im Preset und
werden beim Laden ignoriert, auch wenn eine aeltere Datei sie noch enthaelt. Aeltere Formate
werden beim Laden uebersetzt: das Mistral-Format ("type", "volume", "envelope",
"effects"), Pynth 0.1 ("osc1.level" usw. -> "mix.osc1") und das alte Delay
("delay_mix" + "delay_feedback" -> ein Regler "delay").
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import events
from .params import DROPPED, PARAMS, RENAMED, delay_from_mix
from .storage import load_json, save_json

HIDDEN = "hidden_presets.json"

_ALIASES = {"envelope": "env", "effects": "fx"}
_KEY_ALIASES = {"type": "wave", "volume": "level", "reverb": "reverb_mix"}
# Nicht Teil des Klangs: ein Preset setzt diese Werte nie (Master, Looper, Arp, Stimmenzahl ...)
NOT_PRESET = frozenset(p.id for p in PARAMS if not p.preset)


def nest(flat: dict, name: str, preset: bool = False) -> dict:
    """preset=True: nur Klang-Parameter (ohne z.B. Looper-Tempo)."""
    out: dict = {"name": name}
    for p in PARAMS:
        if preset and not p.preset:
            continue
        g, k = p.id.split(".", 1)
        v = flat.get(p.id, p.default)
        if isinstance(v, float) and v.is_integer() and p.step:
            v = int(v)
        out.setdefault(g, {})[k] = v
    return out


def flatten(data: dict) -> dict:
    flat = {}
    for g0, section in data.items():
        if not isinstance(section, dict):
            continue
        g = _ALIASES.get(g0, g0)
        for k, v in section.items():
            if g0 == "effects" and k == "delay":
                k = "delay_mix"                     # Mistral-Format: "delay" war der Mix
            if g == "master" and k == "volume":
                flat["master.volume"] = v
                continue
            if g == "noise" and k == "type" and v not in ("white", "pink"):
                continue
            pid = f"{g}.{_KEY_ALIASES.get(k, k) if g != 'noise' else k}"
            if pid in DROPPED:
                continue
            if pid == "fx.delay_mix" and isinstance(v, (int, float)):
                v = delay_from_mix(v)               # altes Delay: Mix -> ein Regler
            flat[RENAMED.get(pid, pid)] = v
    return flat


def _slug(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_").lower()
    return s or "preset"


def _clean(name) -> str:
    return str(name or "").strip()[:60]


def _name_of(f: Path) -> str | None:
    try:
        return json.loads(f.read_text()).get("name", f.stem)
    except (OSError, ValueError, AttributeError):
        return None


class PresetStore:
    """Start-Presets (lesend, im Repo) und eigene Presets (im Datenordner).

    Ein eigenes Preset mit demselben Namen verdeckt das Start-Preset. Loeschen eines
    eigenen Presets bringt ein verdecktes Start-Preset wieder zum Vorschein; Loeschen eines
    Start-Presets blendet es nur aus (hidden_presets.json), die Datei im Repo bleibt.
    """

    def __init__(self, folder: Path, builtin: Path | None = None):
        self.folder = Path(folder)                       # eigene Presets (schreibbar)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.builtin = Path(builtin) if builtin and Path(builtin) != self.folder else None
        self.hidden_file = self.folder.parent / HIDDEN

    def _hidden(self) -> set[str]:
        h = load_json(self.hidden_file, []) if self.hidden_file.exists() else []
        return {x for x in h if isinstance(x, str)} if isinstance(h, list) else set()

    def _set_hidden(self, names: set[str]):
        save_json(self.hidden_file, sorted(names), backup=False)

    def _scan(self, folder: Path | None) -> dict[str, Path]:
        out: dict[str, Path] = {}
        if folder and folder.is_dir():
            for f in sorted(folder.glob("*.json")):
                n = _name_of(f)
                if n is not None and n not in out:
                    out[n] = f
        return out

    def _all(self) -> dict[str, Path]:
        """Name -> Datei, eigene vor Start-Presets, ausgeblendete fehlen."""
        own = self._scan(self.folder)
        hidden = self._hidden()
        merged = {n: f for n, f in self._scan(self.builtin).items() if n not in hidden}
        merged.update(own)
        return merged

    def list(self) -> list[str]:
        return sorted(self._all(), key=lambda n: (n != "Init", n.lower()))

    def _find(self, name: str) -> Path | None:
        return self._all().get(name)

    def load(self, name: str) -> dict:
        f = self._find(name)
        if f is None:
            raise KeyError(name)
        flat = flatten(json.loads(f.read_text()))
        return {k: v for k, v in flat.items() if k not in NOT_PRESET}

    def save(self, name: str, flat: dict) -> Path:
        f = self._scan(self.folder).get(name)
        if f is None:                                   # neuer Dateiname, ohne andere zu ueberschreiben
            base = _slug(name)
            f, i = self.folder / f"{base}.json", 2
            while f.exists():
                f, i = self.folder / f"{base}_{i}.json", i + 1
        save_json(f, nest(flat, name, preset=True), backup=False)
        hidden = self._hidden()
        if name in hidden:
            self._set_hidden(hidden - {name})
        return f

    def save_current(self, params, name, overwrite: bool = False) -> dict:
        """Aktuelle Werte als Preset sichern und zum aktiven machen.

        Gibt es den Namen schon (und ist es nicht das gerade geladene Preset), wird nur mit
        overwrite=True ueberschrieben, sonst {"ok": False, "exists": name} (Browser fragt nach, #31).
        """
        name = _clean(name) or "Unbenannt"
        if not overwrite and name != params.preset_name and name in self._all():
            return {"ok": False, "exists": name}
        self.save(name, params.values)
        params.preset_name = name
        self._publish(params)
        return {"ok": True, "name": name}

    def rename(self, params, old: str, new: str, overwrite: bool = False) -> dict:
        """Preset umbenennen (#31). Ein Start-Preset wird als eigenes unter neuem Namen gesichert
        und unter dem alten ausgeblendet. Gibt es den neuen Namen schon: wie save_current."""
        new = _clean(new)
        if not new:
            raise ValueError("Name fehlt")
        f = self._find(old)
        if f is None:
            raise KeyError(old)
        if new == old:
            return {"ok": True, "name": new}
        if not overwrite and new in self._all():
            return {"ok": False, "exists": new}
        self.save(new, flatten(json.loads(f.read_text())))     # erst neu schreiben, dann alt weg
        self._drop(old)
        if params.preset_name == old:
            params.preset_name = new
        self._publish(params)
        return {"ok": True, "name": new}

    def _publish(self, params):
        params.bus.publish(events.PRESETS, {"presets": self.list(), "preset": params.preset_name})

    def remove(self, params, name: str) -> bool:
        """Preset loeschen (Start-Presets nur ausblenden) und die Liste neu melden."""
        ok = self.delete(name)
        self._publish(params)
        return ok

    def delete(self, name: str) -> bool:
        f = self._scan(self.folder).get(name)
        if f is not None:
            f.unlink()
            return True
        if name in self._scan(self.builtin):
            self._set_hidden(self._hidden() | {name})
            return True
        return False

    def _drop(self, name: str):
        """Name ganz verschwinden lassen: eigene Datei weg und ein gleichnamiges Start-Preset ausblenden."""
        f = self._scan(self.folder).get(name)
        if f is not None:
            f.unlink()
        if name in self._scan(self.builtin):
            self._set_hidden(self._hidden() | {name})
