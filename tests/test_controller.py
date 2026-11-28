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
