"""midi.py: Nachricht -> Aufruf (#105). Tasten-Erkennung (buttons.py), controller.json (ctrlconfig.py)."""
import pytest

from pynth.buttons import PC_CC_GAP, RELEASE_WINDOW, ButtonPress
from pynth.controller import Controller
from pynth.ctrlconfig import DEFAULT_CONFIG, parse
from pynth.midi import MidiManager
from pynth.midimap import MidiMap
from pynth.params import ParamStore


class Msg:
    """Wie mido.Message, ohne mido."""

    def __init__(self, type, **kw):
        self.type = type
        self.__dict__.update(kw)

    def dict(self):
        return dict(self.__dict__)


class FakeEngine:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):                     # note_on, note_off, pitch_bend, sustain_pedal, panic
        return lambda *a: self.calls.append((name, *a))


@pytest.fixture
def rig(tmp_path):
    params = ParamStore()
    ctl = Controller(params, tmp_path / "controller.json")
    mm = MidiMap(params, tmp_path / "midi_map.json", ctl)
    eng = FakeEngine()
    midi = MidiManager(eng, params.bus, mm, ctl)
    mm.on_change = midi.announce
    ctl.on_learned = mm.forget_spec
    transport = []
    ctl.on_transport = transport.append
    return midi, eng, ctl, params, transport


def test_notes_bend_pedal_panic_reach_engine(rig):
    midi, eng, *_ = rig
    midi._on_message(Msg("note_on", channel=0, note=60, velocity=90))
    midi._on_message(Msg("note_on", channel=0, note=60, velocity=0))      # = Note-Off
    midi._on_message(Msg("pitchwheel", channel=0, pitch=4096))
    midi._on_message(Msg("control_change", channel=0, control=64, value=127))
    midi._on_message(Msg("control_change", channel=0, control=123, value=0))
    assert eng.calls == [("note_on", 60, 90), ("note_off", 60), ("pitch_bend", 0.5),
                         ("sustain_pedal", True), ("panic",)]


def test_pad_and_transport_notes_do_not_play(rig):
    midi, eng, ctl, _, transport = rig
    ctl.config["pads"][2] = "note:1:40"
    ctl.config["transport"][0] = "note:1:41"
    midi._on_message(Msg("note_on", channel=0, note=40, velocity=100))
    midi._on_message(Msg("note_on", channel=0, note=41, velocity=100))
    midi._on_message(Msg("note_off", channel=0, note=41, velocity=0))
    assert ctl.bank == 2 and transport == ["record"] and eng.calls == []


def test_mmc_sysex_and_program_change(rig):
    midi, _, ctl, _, transport = rig
    midi._on_message(Msg("sysex", data=(0x7F, 0x7F, 0x06, 0x02)))            # MMC Play
    ctl.config["pads"][1] = "pc:1:5"
    midi._on_message(Msg("program_change", channel=0, program=5))
    assert transport == ["play"] and ctl.bank == 1


def test_direct_mapping_and_controller_knob_priority(rig):
    midi, _, ctl, params, _ = rig
    midi.map.mapping["1:74"] = "filter.resonance"
    midi._on_message(Msg("control_change", channel=0, control=74, value=127))
    assert params.values["filter.resonance"] == 1.0
    ctl.config["knobs"][0] = "cc:1:74"                 # jetzt Bank-Knob: Controller hat Vorrang
    ctl.assign(0, 0, "lfo.rate")
    midi._on_message(Msg("control_change", channel=0, control=74, value=0))
    assert params.values["filter.resonance"] == 1.0
    assert params.values["lfo.rate"] == params.params["lfo.rate"].min


def test_controller_learn_forgets_direct_mapping(rig):
    midi, _, ctl, _, _ = rig
    midi.map.mapping["1:21"] = "lfo.rate"
    ctl.learn("knob", 0)
    for v in (10, 30):                                 # Knob bewegt sich deutlich
        midi._on_message(Msg("control_change", channel=0, control=21, value=v))
    assert ctl.config["knobs"][0] == "cc:1:21" and "1:21" not in midi.map.mapping


def test_unknown_message_is_ignored(rig):
    midi, eng, *_ = rig
    midi._on_message(Msg("note_on", channel=0))         # kaputt: ohne note/velocity
    assert eng.calls == []


# ----------------------------- buttons.py -----------------------------
class Clock:
    t = 100.0

    def __call__(self):
        return self.t


def test_momentary_counts_press_not_release():
    clk = Clock()
    b = ButtonPress(clk)
    assert b.is_press("n", "note", True)
    clk.t += 0.1
    assert not b.is_press("n", "note", False)           # Loslassen
    clk.t += RELEASE_WINDOW + 1
    assert b.is_press("n", "note", True)


def test_toggle_counts_every_message():
    clk = Clock()
    b = ButtonPress(clk)
    assert b.is_press("n", "note", True)
    clk.t += 2
    assert b.is_press("n", "note", True)                # zweimal "an": Toggle erkannt
    clk.t += 0.1
    assert b.is_press("n", "note", False)


def test_cc_right_after_program_change_is_bank_select():
    clk = Clock()
    b = ButtonPress(clk)
    b.program_change()
    clk.t += PC_CC_GAP / 2
    assert not b.is_press("c", "cc", True)
    clk.t += PC_CC_GAP
    assert b.is_press("c", "cc", True)


# ----------------------------- ctrlconfig.py -----------------------------
def test_parse_fills_defaults_and_drops_unknown_ids():
    known = {"filter.cutoff", "looper.bpm"}
    cfg = parse({"knobs": ["cc:1:21"], "takeover": "nonsense",
                 "banks": [{"name": "A", "params": ["filter.cutoff", "gibts.nicht", "looper.speed"]}]}, known)
    assert cfg["knobs"] == ["cc:1:21"] + [None] * 7
    assert cfg["takeover"] == DEFAULT_CONFIG["takeover"]
    assert cfg["banks"][0]["params"][:3] == ["filter.cutoff", None, "looper.bpm"]    # alte ID umbenannt
    assert parse(None, known) == DEFAULT_CONFIG and parse(None, known) is not DEFAULT_CONFIG
