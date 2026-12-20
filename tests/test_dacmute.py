"""DAC-HAT (PCM512x): Auto-Mute aus, sonst knackt es kurz nach jeder ausgeklungenen Note."""
import subprocess

from pynth.dacmute import card_of, disable_auto_mute


class Run:
    def __init__(self, code=0, exc=None):
        self.code, self.exc, self.calls = code, exc, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(cmd, self.code, "", "")


def test_card_number_from_device_name():
    assert card_of("Raspberry Pi DAC Pro: pcm512x-hifi pcm512x-hifi-0 (hw:2,0)") == 2
    assert card_of("default") is None
    assert card_of(None) is None


def test_switches_off_auto_mute_on_that_card():
    run = Run()
    assert disable_auto_mute("IQaudIO DAC+: pcm512x (hw:1,0)", run=run)
    assert run.calls == [["amixer", "-q", "-c", "1", "sset", "Auto Mute", "off"]]


def test_cards_without_auto_mute_and_missing_amixer_are_quiet():
    assert not disable_auto_mute("Scarlett 4i4 USB: Audio (hw:3,0)", run=Run(code=1))
    assert not disable_auto_mute("x (hw:0,0)", run=Run(exc=FileNotFoundError("amixer")))
    assert not disable_auto_mute("x (hw:0,0)", run=Run(exc=subprocess.TimeoutExpired("amixer", 3)))
    run = Run()
    assert not disable_auto_mute("sysdefault", run=run) and run.calls == []
