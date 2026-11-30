"""Gleichzeitiges Aendern aus MIDI- und HTTP-Threads (#63)."""
import json
import threading

from pynth.controller import Controller
from pynth.midi import MidiManager
from pynth.midimap import MidiMap
from pynth.params import ParamStore
from pynth.storage import save_json


class CC:
    """Wie mido.Message('control_change'), ohne mido."""
    type = "control_change"
    channel = 0

    def __init__(self, control, value):
        self.control, self.value = control, value

    def dict(self):
        return {"type": self.type, "channel": self.channel, "control": self.control, "value": self.value}


def run_parallel(*fns, n=200):
    errors = []

    def loop(fn):
        try:
            for i in range(n):
                fn(i)
        except Exception as e:            # noqa: BLE001 - jeder Fehler zaehlt
            errors.append(e)
    ts = [threading.Thread(target=loop, args=(f,)) for f in fns]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors


def test_save_json_parallel_never_leaves_half_file(tmp_path):
    path = tmp_path / "state.json"
    run_parallel(lambda i: save_json(path, {"a": i, "x": "y" * 2000}),
                 lambda i: save_json(path, {"b": i, "x": "z" * 2000}), n=50)
    assert set(json.loads(path.read_text())) in ({"a", "x"}, {"b", "x"})
    assert not list(tmp_path.glob("*.tmp"))


def test_controller_info_is_snapshot(tmp_path):
    c = Controller(ParamStore(), tmp_path / "controller.json")
    info = c.info()
    c.assign(0, 0, "filter.cutoff")
    assert info["banks"][0]["params"][0] != "filter.cutoff"


def test_midi_and_web_threads_together(tmp_path):
    params = ParamStore()
    ctl = Controller(params, tmp_path / "controller.json")
    mm = MidiMap(params, tmp_path / "midi_map.json", ctl)
    midi = MidiManager(None, params.bus, mm, ctl)
    mm.on_change = midi.announce
    ctl.on_learned = mm.forget_spec
    ids = ["filter.cutoff", "filter.resonance", "lfo.rate"]

    def web(i):
        midi.map.learn(ids[i % 3])
        if i % 7 == 0:
            ctl.learn("knob", i % 8)       # Controller-Learn: MIDI-Thread ruft dann forget_spec
        json.dumps(midi.info())
        json.dumps(ctl.info())
        ctl.assign(i % 4, i % 8, ids[i % 3])

    def knob(i):                           # ein MIDI-Port-Thread dreht Knoepfe (lernt dabei)
        midi._on_message(CC(i % 5, i % 128), "port")
        midi.map.unmap(ids[(i + 1) % 3])

    run_parallel(web, knob, n=100)
