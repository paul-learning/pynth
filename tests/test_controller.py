import json

from pynth.controller import Controller
from pynth.params import ParamStore


def make(tmp_path):
    ps = ParamStore()
    return ps, Controller(ps, tmp_path / "controller.json")


def test_knob_learn_needs_real_movement(tmp_path):
    ps, c = make(tmp_path)
    c.learn("knob", 0)
    c.handle_cc(1, 21, 64)
    c.handle_cc(1, 21, 65)                    # Zittern: noch nicht gelernt
    assert c.config["knobs"][0] is None
    c.handle_cc(1, 21, 70)
    assert c.config["knobs"][0] == "cc:1:21"
    assert c.learn_slot is None
    saved = json.loads((tmp_path / "controller.json").read_text())
    assert saved["knobs"][0] == "cc:1:21"


def test_knob_moves_assigned_param_in_active_bank(tmp_path):
    ps, c = make(tmp_path)
    c.config["knobs"][0] = "cc:1:21"
    c.assign(0, 0, "filter.cutoff")
    c.handle_cc(1, 21, 127)
    assert ps.values["filter.cutoff"] == ps.params["filter.cutoff"].max
    c.set_bank(1)                             # Bank 2 leer: Knob tut nichts
    c.handle_cc(1, 21, 0)
    assert ps.values["filter.cutoff"] == ps.params["filter.cutoff"].max


def test_pickup_waits_until_value_is_crossed(tmp_path):
    ps, c = make(tmp_path)
    c.config["knobs"][0] = "cc:1:21"
    c.assign(0, 0, "mix.osc1")
    c.set_takeover("pickup")
    ps.set("mix.osc1", 0.5)
    c.handle_cc(1, 21, 10)                    # weit weg: greift nicht
    assert ps.values["mix.osc1"] == 0.5
    c.handle_cc(1, 21, 30)
    assert ps.values["mix.osc1"] == 0.5
    c.handle_cc(1, 21, 80)                    # ueber 0,5 gedreht: greift
    assert abs(ps.values["mix.osc1"] - 80 / 127) < 1e-9


def test_next_bank_counts_each_press_once(tmp_path):
    ps, c = make(tmp_path)                    # Default: note:*:0 ist Weiter-Taste
    assert c.bank == 0
    c.handle_note(10, 0, 100)
    c.handle_note_off(10, 0)                  # Loslassen (momentary) zaehlt nicht
    assert c.bank == 1
    c.handle_note(10, 0, 100)
    assert c.bank == 2


def test_pad_learn_and_press(tmp_path):
    ps, c = make(tmp_path)
    c.learn("pad", 2)
    c.handle_note(10, 40, 100)
    assert c.config["pads"][2] == "note:10:40"
    c.handle_note(10, 40, 100)
    assert c.bank == 2


def test_transport_key_calls_looper(tmp_path):
    ps, c = make(tmp_path)
    got = []
    c.on_transport = got.append
    c.learn("transport", 0)
    c.handle_cc(1, 50, 127)
    c.handle_cc(1, 50, 0)
    assert c.config["transport"][0] == "cc:1:50"
    c.handle_cc(1, 50, 127)
    assert got == ["record"]


class _CC:
    type, channel = "control_change", 0

    def __init__(self, control, value):
        self.control, self.value = control, value

    def dict(self):
        return {"type": self.type, "channel": 0, "control": self.control, "value": self.value}


def _midi(ps, c, tmp_path):
    from pynth.midi import MidiManager
    from pynth.midimap import MidiMap
    mm = MidiMap(ps, tmp_path / "midi_map.json", c)
    midi = MidiManager(None, ps.bus, mm, c)
    mm.on_change = midi.announce
    c.on_learned = mm.forget_spec
    return midi


def test_midi_learn_on_bank_knob_goes_into_active_bank(tmp_path):
    ps, c = make(tmp_path)
    midi = _midi(ps, c, tmp_path)
    c.config["knobs"][0] = "cc:1:21"
    c.set_bank(2)
    midi.map.learn("lfo.rate")
    midi._on_message(_CC(21, 10))
    assert c.config["banks"][2]["params"][0] == "lfo.rate"
    assert "1:21" not in midi.map.mapping and midi.map.learn_target is None
    assert "Knob 1 in Bank 3" in str(midi.last_message)


def test_midi_learn_on_other_cc_maps_directly(tmp_path):
    ps, c = make(tmp_path)
    midi = _midi(ps, c, tmp_path)
    midi.map.learn("lfo.rate")
    midi._on_message(_CC(74, 127))
    assert midi.map.mapping == {"1:74": "lfo.rate"}
    assert ps.values["lfo.rate"] == ps.params["lfo.rate"].max     # Wert gilt sofort
    assert "kein Bank-Knob" in str(midi.last_message)
