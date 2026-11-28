"""app.py verdrahtet alles an einer Stelle (#71): Callbacks kommen dort an, wo sie hingehoeren."""
from types import SimpleNamespace

import pytest

from pynth import app, events


@pytest.fixture
def built(tmp_path):
    args = SimpleNamespace(data=tmp_path, preset=None, samplerate=44100, blocksize=512, no_midi=False)
    return app.build(args)


def test_transport_buttons_reach_looper(built):
    bars = built.params.values["looper.bars"]
    built.controller.transport("bar_add")
    assert built.params.values["looper.bars"] == bars + 1
    built.controller.transport("bar_remove")
    assert built.params.values["looper.bars"] == bars
    built.controller.transport("record")
    assert built.engine.events.get_nowait() == ("loop", "record", 0)


def test_looper_reports_on_bus(built):
    sub = built.bus.subscribe()
    built.engine.looper.notify({"state": "x"})
    assert sub.get(0) == (events.LOOPER, {"state": "x"})
    assert built.params.bus is built.bus


def test_learned_knob_forgets_direct_mapping(built):
    assert built.controller.on_learned == built.midi.forget_spec


def test_state_survives_restart(built, tmp_path):
    built.params.set("filter.cutoff", 1234.0)
    built.save_state()
    _, _, params = app.load_params(SimpleNamespace(data=tmp_path, preset=None))
    assert params.values["filter.cutoff"] == pytest.approx(1234.0)
