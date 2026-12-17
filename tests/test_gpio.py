"""Kippschalter fuer die Encoder-Seiten (gpio.py): Pins, ioctl-Aufbau, Entprellen, Vorrang vor dem Schalter der Einheit."""
import errno
import struct

import pytest

from pynth import gpio
from pynth.encoders import EncoderPoller

from test_encoders import Clock, FakeBus, binding


def test_parse_pins():
    assert gpio.parse_pins(None) is None
    assert gpio.parse_pins("4,17") == (4, 17)
    assert gpio.parse_pins("x,17") == (None, 17)
    assert gpio.parse_pins("off") == ()
    with pytest.raises(ValueError):
        gpio.parse_pins("40")


def test_ioctl_numbers_match_linux_header():
    # Werte aus linux/gpio.h (so auch in libgpiod)
    assert gpio.GPIO_GET_CHIPINFO_IOCTL == 0x8044B401
    assert gpio.GPIO_V2_GET_LINE_IOCTL == 0xC250B407
    assert gpio.GPIO_V2_LINE_GET_VALUES_IOCTL == 0xC010B40E


def test_line_request_input_pull_up_active_low():
    req = gpio.line_request((4, 17))
    assert len(req) == 592
    assert struct.unpack_from("<2I", req, 0) == (4, 17)
    assert bytes(req[256:262]) == b"pynth\0"
    flags = struct.unpack_from("<Q", req, 288)[0]
    assert flags == gpio.FLAG_INPUT | gpio.FLAG_BIAS_PULL_UP | gpio.FLAG_ACTIVE_LOW
    assert struct.unpack_from("<I", req, 296)[0] == 0          # keine Attribute
    assert struct.unpack_from("<I", req, 560)[0] == 2


def test_lines_request_and_read_values(tmp_path):
    chip = tmp_path / "gpiochip0"
    chip.write_bytes(b"")
    calls = []

    def ioctl(fd, req, buf, mutate):
        calls.append(req)
        if req == gpio.GPIO_V2_GET_LINE_IOCTL:
            struct.pack_into("<i", buf, 588, 99)            # Kernel liefert den fd der Leitungen
        else:
            assert fd == 99 and struct.unpack_from("<Q", buf, 8)[0] == 0b11
            struct.pack_into("<Q", buf, 0, 0b10)            # GPIO 17 zu, GPIO 4 offen
        return 0

    lines = gpio.Lines(str(chip), (4, 17), ioctl=ioctl)
    assert lines.get() == {4: 0, 17: 1}
    assert calls == [gpio.GPIO_V2_GET_LINE_IOCTL, gpio.GPIO_V2_LINE_GET_VALUES_IOCTL]


def test_find_chip_by_label(tmp_path):
    paths = []
    for i, label in enumerate((b"gpio-brcmstb@107d508500", b"pinctrl-rp1")):
        (tmp_path / f"gpiochip{i}").write_bytes(b"")
        paths.append(str(tmp_path / f"gpiochip{i}"))
    labels = iter((b"gpio-brcmstb@107d508500", b"pinctrl-rp1"))

    def ioctl(fd, req, buf, mutate):
        buf[32:64] = next(labels).ljust(32, b"\0")

    assert gpio.find_chip(paths, ioctl=ioctl) == paths[1]
    assert gpio.find_chip([], ioctl=ioctl) is None


def test_debounce_needs_stable_reading():
    clock = Clock()
    d = gpio.Debounce(hold=0.03, clock=clock)
    assert d.feed(1) == 1
    assert d.feed(0) == 1                                   # einmal anders: Prellen
    clock.t = 0.01
    assert d.feed(1) == 1
    clock.t = 0.1
    assert d.feed(0) == 1
    clock.t = 0.2
    assert d.feed(0) == 0                                   # zweimal und lang genug gleich


class FakeLines:
    def __init__(self, values):
        self.values = values
        self.fail = False

    def get(self):
        if self.fail:
            raise OSError(errno.EIO, "I/O error")
        return dict(self.values)

    def close(self):
        pass


def test_no_chip_or_no_permission_falls_back():
    assert gpio.page_switches((), chip="/dev/gpiochip0") is None

    def denied(chip, pins):
        raise PermissionError(errno.EACCES, "Permission denied")

    assert gpio.page_switches((4, 17), chip="/dev/gpiochip0", open_lines=denied) is None


def test_toggle_switch_overrides_unit_switch(tmp_path):
    b = binding(tmp_path)[1]
    buses = {3: FakeBus(), 4: FakeBus()}
    buses[3].switch = buses[4].switch = 1                   # Schalter der Einheiten: gruen
    lines = FakeLines({4: 0, 17: 1})                        # Kippschalter 1 offen = rot
    clock = Clock()
    sw = gpio.PageSwitches((4, None), lines, clock=clock)   # gleiche Uhr wie der Poller
    p = EncoderPoller(((3, 0x41), (4, 0x41)), b, bus_factory=buses.__getitem__, clock=clock,
                      page_switch=sw.read)
    p.poll_once()
    u1, u2 = p.units
    assert b.page(u1) == "red" and b.page(u2) == "green"    # Encoder 2 ohne Pin: Schalter der Einheit
    lines.values[4] = 1                                     # umlegen
    p.poll_once()
    assert b.page(u1) == "red"                              # entprellt: noch nicht
    clock.t = 0.1
    p.poll_once()
    assert b.page(u1) == "green"
    assert p.view()["units"][0]["page"] == "green"
    lines.fail = True                                       # GPIO weg: wieder der Schalter der Einheit
    buses[3].switch = 0
    p.poll_once()
    assert b.page(u1) == "red"
