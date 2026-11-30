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


def test_looper_reports_on_bus_from_reporter_not_audio_thread(built):
    """#65: der Audio-Thread (render) sendet nichts, der Reporter-Thread schickt die Meldung."""
    sub = built.bus.subscribe()
    built.engine.looper_cmd("record")
    built.engine.render(512)
    assert sub.q.empty()
    assert built.looper_reporter.check()
    event, info = sub.get(0)
    assert event == events.LOOPER and info["state"] == "countin"
    assert not built.looper_reporter.check()           # nichts Neues: keine zweite Meldung
    assert built.params.bus is built.bus


def test_learned_knob_forgets_direct_mapping(built):
    assert built.controller.on_learned == built.midi.map.forget_spec
    assert built.midi.map.on_change == built.midi.announce


def test_state_survives_restart(built, tmp_path):
    built.params.set("filter.cutoff", 1234.0)
    built.save_state()
    _, _, params = app.load_params(SimpleNamespace(data=tmp_path, preset=None))
    assert params.values["filter.cutoff"] == pytest.approx(1234.0)


class _Status:
    output_underflow = False


class _Boom:
    stats = {"underruns": 0}

    def render(self, n):
        raise ValueError("kaputt")


def test_audio_callback_does_not_log_and_reports_later(caplog):
    """#109: ein Fehler im Audio-Callback gibt Stille, geloggt wird erst in check() (anderer Thread)."""
    import logging

    import numpy as np
    t = [0.0]
    rep = app.AudioReport(clock=lambda: t[0])
    cb = app.make_callback(_Boom(), 1, rep)
    out = np.ones((4, 1), dtype=np.float32)
    with caplog.at_level(logging.DEBUG):
        for _ in range(3):
            cb(out, 4, None, _Status())
    assert not caplog.records and not out.any() and rep.errors == 3
    with caplog.at_level(logging.DEBUG):
        rep.check()
        rep.check()                                    # nichts Neues: kein zweites Log
        cb(out, 4, None, _Status())
        rep.check()                                    # neuer Fehler, aber zu bald: wartet
        t[0] += rep.ERROR_LOG_GAP
        rep.check()
    msgs = [r.getMessage() for r in caplog.records]
    assert len(msgs) == 2 and caplog.records[0].exc_info and "1 weitere" in msgs[1]


def test_realtime_result_is_logged_outside_audio_thread(caplog):
    import logging
    rep = app.AudioReport(rt_prio=70)
    rep.rt = (70, "Operation not permitted")
    with caplog.at_level(logging.INFO):
        rep.check()
        rep.check()
    assert [r.levelname for r in caplog.records] == ["WARNING"]
