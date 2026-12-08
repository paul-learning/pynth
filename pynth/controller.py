"""Knob-Baenke fuer einen Controller mit 8 Knobs + 4 Pads (z.B. Samson Graphite M25).

- Die 4 Pads schalten die Bank um, jede Bank belegt die 8 Knobs neu -> 32 Regler.
- Knobs sind absolute Potis (0-127). Standard "jump": Knob setzt sofort seinen Wert.
  Optional "pickup" (Soft-Takeover): nach Bank-/Preset-Wechsel greift ein Knob erst,
  wenn er den aktuellen Wert "abholt" (darueber dreht oder ihn trifft). So springt nichts.
- Mod-Rad (CC 1) steuert standardmaessig die LFO-Tiefe, direkt ohne Abholen.

Welche CCs/Noten der Controller sendet, wird per Learn in der Web-UI eingerichtet
("Controller einrichten": Knob 1..8 drehen, Pad 1..4 druecken). Alles landet in
controller.json (Nutzerdaten, nicht im Repo). Fehlt die Datei, gelten die Defaults unten.
"""
from __future__ import annotations

import copy
import functools
import logging
import threading
import time
from pathlib import Path

from . import events
from .buttons import ButtonPress
from .ctrlconfig import (DEFAULT_CONFIG, N_KNOBS, N_PADS, TAKEOVER_MODES, TRANSPORT,  # noqa: F401
                         TRANSPORT_LABELS, parse)
from .ctrlconfig import matches as _matches
from .i18n import Msg
from .storage import load_json, save_json

log = logging.getLogger("pynth.controller")

PICKUP_TOLERANCE = 3 / 127      # so nah am Wert gilt ein Knob als "abgeholt"
LEARN_MIN_MOVE = 4              # Knob-Learn: erst nach so vielen Schritten Bewegung (Potis zittern um 1-2)
ENC_DETENTS_FULL = 200          # Drehgeber, langsam gedreht: Rasten fuer den ganzen Bereich (fein, 0,5 %)
ENC_MAX_STEPS = 32              # bis zu so vielen Stufen: eine Raste = eine Stufe (Oktave, Wellenform, Takte)
LEARN_TIMEOUT = 60.0            # Tasten-Learn (Pad/Weiter/Looper) verfaellt: sonst schluckt es spaeter eine Keyboard-Note


def _locked(fn):
    """Oeffentliche Methode unter dem Controller-Lock: MIDI-Threads (einer pro Port) und
    HTTP-Threads aendern Banken, Learn-Zustand und controller.json gleichzeitig (#63).
    Wird es gehalten, ruft der Controller nur on_learned/on_transport (die nehmen kein
    Lock, das jemand anders vor diesem haelt; siehe midimap.py)."""
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        with self._lock:
            return fn(self, *a, **kw)
    return wrapper


class Controller:
    def __init__(self, params, config_file: Path):
        self.params = params
        self.file = Path(config_file)
        self._lock = threading.RLock()
        self.config = copy.deepcopy(DEFAULT_CONFIG)
        self.bank = 0
        self.learn_slot: tuple[str, int] | None = None     # ("knob", 3) / ("pad", 0)
        self.wizard = False                                  # nach jedem Learn automatisch weiter
        self._picked = [False] * N_KNOBS
        self._last_x: list[float | None] = [None] * N_KNOBS   # letzte Knob-Stellung 0..1
        self._last_set: list[object] = [None] * N_KNOBS       # Wert, den der Knob zuletzt gesetzt hat
        self._learn_seen: dict[str, int] = {}                # Learn: erster gesehener CC-Wert je Eingang
        self._wizard_done: set[str] = set()                  # in diesem Einrichten-Durchlauf schon gelernt
        self._press = ButtonPress()                          # Weiter-/Looper-Tasten: neuer Druck? (buttons.py)
        self._learn_t = 0.0
        self.on_learned = None                               # Callback(spec): z.B. alte Direkt-Belegung loeschen
        self._enc: dict = {}                                 # Drehgeber: (bank, knob) -> (pid, x, Wert, Rest)
        self.on_transport = None                             # Callback(eins aus TRANSPORT): Looper
        self._load()

    # ----------------------------- Datei -----------------------------
    def _load(self):
        data = load_json(self.file)
        if isinstance(data, dict):
            self.config = parse(data, self.params.params)
            n = sum(1 for b in self.config["banks"] for p in b["params"] if p)
            log.info("%s geladen: %d Knob-Belegungen in den Baenken", self.file.name, n)

    def _save(self):
        try:
            save_json(self.file, self.config, history=True)
        except OSError as e:
            log.warning("Kann %s nicht schreiben: %s", self.file, e)

    # ----------------------------- Status -----------------------------
    @_locked
    def info(self) -> dict:
        """Kopie: wird spaeter in einem HTTP-Thread zu JSON, waehrend MIDI weiter aendert."""
        return copy.deepcopy({"bank": self.bank, "banks": self.config["banks"],
                               "knobs": self.config["knobs"], "pads": self.config["pads"],
                               "modwheel": self.config["modwheel"], "picked": list(self._picked),
                               "next_bank": self.config["next_bank"],
                               "transport": self.config["transport"],
                               "takeover": self.config["takeover"],
                               "transport_labels": list(TRANSPORT_LABELS),
                               "learn": list(self.learn_slot) if self.learn_slot else None,
                               "wizard": self.wizard})

    def _announce(self):
        self.params.bus.publish(events.CONTROLLER, self.info())

    # ----------------------------- Aktionen (Web) -----------------------------
    @_locked
    def set_bank(self, i: int):
        if 0 <= i < N_PADS and i != self.bank:
            self.bank = i
            self._picked = [False] * N_KNOBS
            self._announce()

    @_locked
    def learn(self, slot: str | None, index: int = 0, wizard: bool = False):
        if slot == "next":
            self.learn_slot, self.wizard = ("next", 0), False
        elif slot == "transport" and 0 <= index < len(TRANSPORT):
            self.learn_slot, self.wizard = ("transport", index), False
        elif slot in ("knob", "pad") and 0 <= index < (N_KNOBS if slot == "knob" else N_PADS):
            self.learn_slot = (slot, index)
            self.wizard = wizard
        else:
            self.learn_slot, self.wizard = None, False
        self._learn_seen = {}
        self._wizard_done = set()
        self._learn_t = time.monotonic()
        self._announce()

    def _button_learning(self) -> bool:
        """Wird gerade eine Taste (Pad, Weiter, Looper) angelernt? Verfaellt nach LEARN_TIMEOUT."""
        if not (self.learn_slot and self.learn_slot[0] in ("pad", "next", "transport")):
            return False
        if not self.wizard and time.monotonic() - self._learn_t > LEARN_TIMEOUT:
            log.info("Tasten-Learn abgelaufen (%s)", self.learn_slot[0])
            self.learn_slot = None
            self._announce()
            return False
        return True

    @_locked
    def note_hint(self, channel: int, note: int, learning: bool) -> Msg | None:
        """Belegte Taste wurde gedrueckt: Text, warum sie nicht spielt (None = nichts zeigen)."""
        role = None if learning else self.role_of("note", channel, note)
        if role:
            return Msg("Note {note} (Kanal {ch}) ist als {role} belegt und spielt nicht. "
                       "Lösen: in der Web-UI Rechtsklick auf das Feld.", note=note, ch=channel, role=role)
        return None

    @_locked
    def learn_direct(self, spec: str, pid: str) -> tuple[bool, Msg, float]:
        """MIDI-Learn eines Reglers auf den Eingang spec ("cc:1:74").
        Ist der Eingang ein Bank-Knob, landet der Regler in der aktiven Bank. Sonst wird er
        direkt (in allen Baenken) belegt und der Eingang hier vergessen.
        Liefert (in_bank, Hinweistext, Anzeigedauer in s)."""
        label = Msg(self.params.params[pid].label)
        knob = self.knob_index(spec)
        if knob is not None:
            self.assign(self.bank, knob, pid)
            log.info("MIDI-Learn: Bank %d Knob %d -> %s", self.bank + 1, knob + 1, pid)
            return True, Msg("Gelernt: {label} -> Knob {k} in Bank {b}", label=label, k=knob + 1, b=self.bank + 1), 3
        self.forget_input(spec)                  # Knopf ist jetzt direkt belegt
        cc = spec.rsplit(":", 1)[1]
        return False, Msg("CC {cc} ist kein Bank-Knob -> {label} gilt in ALLEN Bänken. "
                          "Falls das ein Bank-Knob sein soll: Knobs unter "
                          "'Controller einrichten' neu anlernen.", cc=cc, label=label), 6

    @_locked
    def role_of(self, kind: str, channel: int, number: int) -> Msg | None:
        """Wofuer ist dieser Eingang belegt? (Text fuer die Web-UI, z.B. 'Looper-Taste Takt +')"""
        for i, s in enumerate(self.config["transport"]):
            if _matches(s, kind, channel, number):
                return Msg("Looper-Taste „{name}“", name=Msg(TRANSPORT_LABELS[i]))
        for i, s in enumerate(self.config["pads"]):
            if _matches(s, kind, channel, number):
                return Msg("Pad {n}", n=i + 1)
        if any(_matches(s, kind, channel, number) for s in self.config["next_bank"]):
            return Msg("Weiter-Taste")
        return None

    @_locked
    def set_takeover(self, mode: str):
        if mode in TAKEOVER_MODES:
            self.config["takeover"] = mode
            self._picked = [False] * N_KNOBS
            self._save()
            self._announce()

    @_locked
    def uses_input(self, spec: str) -> bool:
        return any(spec in self.config[k] for k in ("knobs", "pads", "transport"))

    @_locked
    def forget_input(self, spec: str):
        """Eingang wurde anderswo (MIDI-Learn am Regler) belegt -> hier freigeben."""
        changed = False
        for key in ("knobs", "pads", "transport"):
            lst = self.config[key]
            for j, s in enumerate(lst):
                if s == spec:
                    lst[j], changed = None, True
        if changed:
            self._save()
            self._announce()

    @_locked
    def clear(self, slot: str, index: int):
        if slot == "next":
            self.config["next_bank"] = []
            self._save()
            self._announce()
            return
        key = {"knob": "knobs", "pad": "pads", "transport": "transport"}.get(slot)
        if key and 0 <= index < len(self.config[key]):
            self.config[key][index] = None
            self._save()
            self._announce()

    @_locked
    def assign(self, bank: int, knob: int, pid: str | None):
        if 0 <= bank < N_PADS and 0 <= knob < N_KNOBS and (pid is None or pid in self.params.params):
            old = self.config["banks"][bank]["params"][knob]
            log.info("Bank %d Knob %d: %s -> %s", bank + 1, knob + 1, old or "-", pid or "-")
            self.config["banks"][bank]["params"][knob] = pid
            if bank == self.bank:
                self._picked[knob] = False
            self._save()
            self._announce()

    @_locked
    def knob_index(self, spec: str) -> int | None:
        try:
            return self.config["knobs"].index(spec)
        except ValueError:
            return None

    @_locked
    def unassign_param(self, pid: str):
        """Regler aus der aktiven Bank nehmen (Rechtsklick auf "L")."""
        ps = self.config["banks"][self.bank]["params"]
        if pid in ps:
            for k, x in enumerate(ps):
                if x == pid:
                    ps[k] = None
                    log.info("Bank %d Knob %d: %s -> - (entfernt)", self.bank + 1, k + 1, pid)
            self._save()
            self._announce()

    @_locked
    def set_bank_name(self, bank: int, name: str):
        if 0 <= bank < N_PADS:
            name = " ".join(str(name or "").split())[:24]
            if name != self.config["banks"][bank]["name"]:
                self.config["banks"][bank]["name"] = name
                self._save()
                self._announce()

    @_locked
    def set_modwheel(self, pid: str | None):
        if pid is None or pid in self.params.params:
            self.config["modwheel"]["param"] = pid
            self._save()
            self._announce()

    # ----------------------------- MIDI -----------------------------
    def _learn_input(self, spec: str):
        slot, i = self.learn_slot
        if self.wizard and spec in self._wizard_done:
            return      # z.B. Pad loest doppelt aus oder Knob 1 wird weitergedreht: nicht ins naechste Feld
        self._wizard_done.add(spec)
        for key in ("knobs", "pads", "transport"):   # gleicher Eingang darf nur einmal belegt sein
            lst = self.config[key]
            for j, s in enumerate(lst):
                if s == spec:
                    lst[j] = None
        if slot == "next":
            self.config["next_bank"] = [spec]
        else:
            self.config["next_bank"] = [x for x in self.config["next_bank"] if x != spec]
            self.config[{"knob": "knobs", "pad": "pads"}.get(slot, "transport")][i] = spec
        self._learn_seen = {}
        if self.on_learned:
            self.on_learned(spec)
        log.info("Controller-Learn: %s %d <- %s", slot, i + 1, spec)
        if self.wizard:                      # Knob 1..8, dann Pad 1..4
            if slot == "knob" and i + 1 < N_KNOBS:
                self.learn_slot = ("knob", i + 1)
            elif slot == "knob":
                self.learn_slot = ("pad", 0)
            elif i + 1 < N_PADS:
                self.learn_slot = ("pad", i + 1)
            else:
                self.learn_slot, self.wizard = None, False
        else:
            self.learn_slot = None
        self._save()
        self._announce()

    # ----------------------------- Weiter-Taste -----------------------------
    @_locked
    def next_bank(self):
        self.set_bank((self.bank + 1) % N_PADS)

    def _next_input(self, kind: str, channel: int, number: int, on: bool) -> bool:
        """Weiter-Taste. True = Eingang gehoert dazu (verbraucht, nicht spielen).
        Jeder physische Druck zaehlt genau einmal (momentary und toggle, siehe buttons.py)."""
        spec = next((s for s in self.config["next_bank"] if _matches(s, kind, channel, number)), None)
        if spec is None:
            return False
        if self._press.is_press(spec, kind, on):
            self.next_bank()
        return True

    # ----------------------------- Looper-Tasten -----------------------------
    def _transport_input(self, kind: str, channel: int, number: int, on: bool) -> bool:
        """Record/Stop/Play. True = Eingang gehoert dazu (verbraucht)."""
        for i, s in enumerate(self.config["transport"]):
            if _matches(s, kind, channel, number):
                if self._press.is_press(s, kind, on):
                    self.transport(TRANSPORT[i])
                return True
        return False

    @_locked
    def transport(self, action: str):
        if self.on_transport and action in TRANSPORT:
            self.on_transport(action)

    @_locked
    def handle_note_off(self, channel: int, note: int) -> bool:
        """Note-Off. True = gehoert zum Controller, nicht an die Engine."""
        if self._button_learning():
            return self.is_pad_note(channel, note)
        if self._transport_input("note", channel, note, False):
            return True
        if any(_matches(s, "note", channel, note) for s in self.config["pads"]):
            return True
        return self._next_input("note", channel, note, False)

    def _press_pad(self, spec: str) -> bool:
        for i, s in enumerate(self.config["pads"]):
            if s == spec:
                self.set_bank(i)
                return True
        return False

    @_locked
    def handle_program(self, channel: int, program: int) -> bool:
        """Program Change (manche Controller-Pads senden das). True = verarbeitet."""
        spec = f"pc:{channel}:{program}"
        self._press.program_change()
        if self._button_learning():
            self._learn_input(spec)
            return True
        if self._transport_input("pc", channel, program, True):
            return True
        return self._press_pad(spec)

    @_locked
    def handle_note(self, channel: int, note: int, velocity: int) -> bool:
        """Note-On. True = gehoert zum Controller (Pad), nicht spielen."""
        spec = f"note:{channel}:{note}"
        if self._button_learning():
            self._learn_input(spec)
            return True
        if self._transport_input("note", channel, note, True):
            return True
        for i, s in enumerate(self.config["pads"]):     # fest angelernte Pads haben Vorrang
            if _matches(s, "note", channel, note):
                if i != self.bank:
                    self.set_bank(i)
                return True
        return self._next_input("note", channel, note, True)

    @_locked
    def is_pad_note(self, channel: int, note: int) -> bool:
        return any(_matches(s, "note", channel, note)
                   for s in self.config["pads"] + self.config["next_bank"] + self.config["transport"])

    @_locked
    def handle_cc(self, channel: int, cc: int, value: int) -> bool:
        """True = CC wurde hier verarbeitet."""
        x = value / 127.0
        spec = f"cc:{channel}:{cc}"
        if self.learn_slot:
            self._learn_cc(spec, value)
            return True
        if self._transport_input("cc", channel, cc, value >= 64):
            return True
        for i, s in enumerate(self.config["pads"]):     # fest angelernte Pads/Knobs haben Vorrang
            if _matches(s, "cc", channel, cc):
                if value > 0:
                    self.set_bank(i)
                return True
        for i, s in enumerate(self.config["knobs"]):
            if _matches(s, "cc", channel, cc):
                self._knob(i, x)
                return True
        if self._next_input("cc", channel, cc, value >= 64):
            return True
        mw = self.config["modwheel"]
        if mw.get("param") and _matches(mw.get("input"), "cc", channel, cc):
            self.params.set_norm(mw["param"], x, source="midi")
            return True
        return False

    def _learn_cc(self, spec: str, value: int):
        """Nur echte Bewegungen lernen: ein zitterndes Poti darf kein Pad werden."""
        first = self._learn_seen.setdefault(spec, value)
        slot, i = self.learn_slot
        if slot == "knob":
            if any(_matches(n, "cc", *map(int, spec.split(":")[1:])) for n in self.config["next_bank"]):
                return                       # Weiter-Taste (z.B. Pads im CC-Modus) ist kein Knob
            if abs(value - first) >= LEARN_MIN_MOVE:
                self._learn_input(spec)
            return
        # Pad als CC: Druecken = Sprung auf >= 64 (typisch 0 -> 127). Eingaenge, die
        # schon als Knob belegt sind, oder das Mod-Rad zaehlen nicht.
        if spec in self.config["knobs"] or _matches(self.config["modwheel"].get("input"),
                                                    "cc", *map(int, spec.split(":")[1:])):
            return
        if value >= 64 and (value - first >= 64 or (value == first == 127)):
            self._learn_input(spec)
        elif value < 64:
            self._learn_seen[spec] = value

    # ----------------------------- Drehgeber (encoders.py) -----------------------------
    @_locked
    def nudge(self, bank: int, knob: int, detents: float, accel: float = 1.0):
        """Relativer Drehgeber: Regler auf Knob `knob` in Bank `bank` um `detents` Rasten verstellen.
        Auswahl-Regler und grobe Stufen (z.B. Oktave): eine Raste = eine Stufe. Sonst ganzer Bereich
        in ENC_DETENTS_FULL Rasten, accel (schnell gedreht, encoders.accel) macht die Schritte groesser.
        Bruchteile werden gesammelt, damit auch
        langsames Drehen ankommt. Springt nie, darum kein Abholen noetig."""
        if not (0 <= bank < N_PADS and 0 <= knob < N_KNOBS):
            return
        pid = self.config["banks"][bank]["params"][knob]
        if pid:
            self._nudge(pid, (bank, knob), detents, accel)

    @_locked
    def nudge_param(self, pid: str, detents: float, accel: float = 1.0):
        """Wie nudge, aber fuer einen festen Regler (Encoder-Ebene "global")."""
        if pid in self.params.params:
            self._nudge(pid, ("param", pid), detents, accel)

    def _nudge(self, pid: str, key, detents: float, accel: float):
        p = self.params.params[pid]
        cur = self.params.values[pid]
        last = self._enc.get(key)
        if last is None or last[0] != pid or last[2] != cur:     # neu oder woanders geaendert
            last = (pid, p.to_norm(cur), cur, 0.0)
        _, x, _, rest = last
        steps = len(p.choices) if p.is_choice else (round((p.max - p.min) / p.step) if p.step else 0)
        if 0 < steps <= ENC_MAX_STEPS:                            # Stufen: eine Raste = eine Stufe
            rest += detents
            n = int(rest)
            rest -= n
            if p.is_choice:
                i = max(0, min(len(p.choices) - 1, p.choices.index(cur) + n if cur in p.choices else 0))
                self.params.set(pid, p.choices[i], source="midi")
            else:
                self.params.set(pid, cur + n * p.step, source="midi")
            new = self.params.values[pid]
            self._enc[key] = (pid, p.to_norm(new), new, rest)
            return
        x = max(0.0, min(1.0, x + detents * accel / ENC_DETENTS_FULL))
        self.params.set_norm(pid, x, source="midi")
        self._enc[key] = (pid, x, self.params.values[pid], 0.0)

    def _knob(self, i: int, x: float):
        pid = self.config["banks"][self.bank]["params"][i]
        last_x, self._last_x[i] = self._last_x[i], x
        if not pid:
            return
        p = self.params.params[pid]
        cur = self.params.values[pid]
        if self._picked[i] and cur != self._last_set[i]:
            self._picked[i] = False          # Wert wurde woanders geaendert (Web, Preset)
        if self.config["takeover"] == "jump":
            self._picked[i] = True
        elif not self._picked[i]:
            c = p.to_norm(cur)
            crossed = last_x is not None and (last_x - c) * (x - c) <= 0
            if p.from_norm(x) == cur or abs(x - c) <= PICKUP_TOLERANCE or crossed:
                self._picked[i] = True
                self._announce()
            else:
                return
        self.params.set_norm(pid, x, source="midi")
        self._last_set[i] = self.params.values[pid]
