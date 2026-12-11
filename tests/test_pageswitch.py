"""Grosse Kippschalter fuer die Encoder-Seite (pageswitch.py): erst nach dem ersten Schliessen, entprellt."""
import struct

import pytest

from pynth import pageswitch
from pynth.encoders import EncoderPoller
from pynth.pageswitch import PageSwitches, parse_pins
from tests.test_encoders import Clock, FakeBus


class FakeLines:
    def __init__(self, pins):
        self.levels = [1] * len(pins)            # Pull-up: offen bzw. nicht angeschlossen

    def read(self):
        return list(self.levels)

    def close(self):
        pass


def switches(pins=(22, 23)):
    made = []
    sw = PageSwitches(pins, lines_factory=lambda p: made.append(FakeLines(p)) or made[-1])
    sw.poll()
    return sw, made[0]


def test_parse_pins():
    assert parse_pins(None) == (22, 23)
    assert parse_pins("5, 6") == (5, 6)
    assert parse_pins("off") == ()
    with pytest.raises(ValueError):
        parse_pins("40")


def test_line_request_layout_matches_linux_uapi():
    buf = pageswitch.line_request((22, 23))
    assert len(buf) == 592
    assert struct.unpack_from("2I", buf, 0) == (22, 23)
    assert struct.unpack_from("Q", buf, 288)[0] == pageswitch.FLAG_INPUT | pageswitch.FLAG_BIAS_PULL_UP
    assert struct.unpack_from("I", buf, 560)[0] == 2
    assert pageswitch.GET_LINE == 0xC250B407 and pageswitch.GET_VALUES == 0xC010B40E


def test_unconnected_or_open_never_takes_over():
    sw, lines = switches()
    for _ in range(5):
        assert sw.poll() == [None, None]


def test_closed_once_then_follows_level_debounced():
    sw, lines = switches()
    lines.levels[0] = 0                          # Encoder 1: geschlossen = gruen
    assert sw.poll() == [None, None]             # einmal ist noch Prellen
    assert sw.poll() == [1, None]
    lines.levels[0] = 1
    assert sw.poll() == [1, None]
    assert sw.poll() == [0, None]                # offen = rot


def test_missing_gpio_is_quiet():
    def fail(pins):
        raise OSError("kein Chip")
    sw = PageSwitches((22,), lines_factory=fail)
    assert sw.poll() == [None] and sw.poll() == [None]


def test_poller_big_switch_overrides_small_one():
    got = []
    bus = FakeBus()
    sw, lines = switches((22,))
    p = EncoderPoller(((3, 0x41),), lambda u, ev: got.append(ev), bus_factory=lambda n: bus,
                      clock=Clock(), page_switches=sw)
    p.poll_once()
    assert got == [("switch", 1)]                # noch der kleine Schalter
    got.clear()
    lines.levels[0] = 1
    bus.switch = 0
    p.poll_once()
    assert got == [("switch", 0)]
    lines.levels[0] = 0                          # grosser Schalter geschlossen: gruen
    p.poll_once()
    p.poll_once()
    assert got[-1] == ("switch", 1)
    got.clear()
    bus.switch = 1
    p.poll_once()
    bus.switch = 0
    p.poll_once()                                # kleiner Schalter zaehlt nicht mehr
    assert got == []
