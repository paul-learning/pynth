"""Netzwerk-MIDI (rtpmidid): welche Ports pynth oeffnet, Anzeige, Status (midiports.py)."""
from pynth import midiports
from pynth.clockout import ClockOut
from pynth.midi import MidiManager
from pynth.midimap import MidiMap
from pynth.params import ParamStore

MAC = "rtpmidid:MacBook 128:1"
CONTROL = "rtpmidid:Network Export 128:0"
USB = "Keystep 37:Keystep 37 MIDI 1 24:0"


def test_netzwerk_ports_ja_steuer_ports_und_wir_selbst_nein():
    assert midiports.usable(MAC) and midiports.usable(USB)
    assert not midiports.usable(CONTROL)
    assert not midiports.usable("rtpmidid:Network 128:0")
    assert not midiports.usable("Midi Through:Midi Through Port-0 14:0")
    assert not midiports.usable("RtMidiIn Client:pynth 130:0")
    assert midiports.is_network(MAC) and not midiports.is_network(USB)
    assert midiports.split(MAC) == ("rtpmidid", "MacBook")
    assert midiports.split("TR-8S") == ("", "TR-8S")


def test_anzeige_netzwerk_als_gegenstelle():
    assert str(midiports.label(MAC)) == "MacBook (Netzwerk)"
    assert midiports.label(USB) == USB


def test_status_aus_alsa_clients(tmp_path):
    f = tmp_path / "clients"
    f.write_text('Client 128 : "rtpmidid" [User Legacy]\n')
    st = midiports.net_status(str(f))
    assert st["on"] and st["name"]
    f.write_text('Client  14 : "Midi Through" [Kernel Legacy]\n')
    assert midiports.net_status(str(f)) == {"on": False, "name": "", "allowed": True}
    assert midiports.net_status(str(tmp_path / "fehlt"))["on"] is False


class FakePort:
    def __init__(self, name):
        self.name, self.closed = name, False

    def close(self):
        self.closed = True


class FakeMido:
    def __init__(self, names):
        self.names, self.inputs, self.outputs = names, {}, {}

    def get_input_names(self):
        return list(self.names)

    get_output_names = get_input_names

    def open_input(self, name, callback=None):
        self.inputs[name] = FakePort(name)
        return self.inputs[name]

    def open_output(self, name):
        self.outputs[name] = FakePort(name)
        return self.outputs[name]


def test_eingang_und_clock_ausgang_oeffnen_netzwerk_ports(tmp_path):
    params = ParamStore()
    mido = FakeMido([USB, MAC, CONTROL])
    midi = MidiManager(None, params.bus, MidiMap(params, tmp_path / "midi_map.json"))
    midi._scan(mido)
    assert set(mido.inputs) == {USB, MAC}                   # nie der Steuer-Port
    info = midi.info()
    assert str(info["labels"][MAC]) == "MacBook (Netzwerk)" and info["labels"][USB] == USB
    params.set("looper.sync", "send")
    co = ClockOut(params, None, tmp_path / "midi_out.json")
    co.scan(mido)
    assert set(mido.outputs) == {USB, MAC}
    assert set(co.info()["labels"]) == {USB, MAC}
    mido.names = [USB]                                      # Mac trennt die Sitzung
    midi._scan(mido)
    assert list(midi.ports) == [USB] and mido.inputs[MAC].closed


class Sink:
    def __init__(self, name):
        self.name, self.got, self.closed = name, [], False

    def send(self, m):
        self.got.append(m)

    def close(self):
        self.closed = True


def test_schalter_aus_netzwerk_still_usb_weiter(tmp_path):
    params = ParamStore()
    assert params.values["looper.netmidi"] == "on"
    eng = []

    class Eng:
        def note_on(self, n, v):
            eng.append(n)

    midi = MidiManager(Eng(), params.bus, MidiMap(params, tmp_path / "midi_map.json"))
    midi.net_allowed = lambda: midiports.net_allowed(params.values)
    mido = FakeMido([USB, MAC])
    midi._scan(mido)
    params.set("looper.netmidi", "off")

    class Note:
        type, channel, note, velocity = "note_on", 0, 60, 100

        def dict(self):
            return {"type": self.type, "channel": 0, "note": 60, "velocity": 100}

    midi._on_message(Note(), MAC)           # noch offen, aber schon still
    midi._on_message(Note(), USB)
    assert eng == [60]
    midi._scan(mido)                        # naechster Scan schliesst den Netzwerk-Port
    assert list(midi.ports) == [USB] and mido.inputs[MAC].closed
    assert midi.info()["net"]["allowed"] is False
    # Clock: kein Ton mehr an den Netzwerk-Ausgang, auch bevor der Scan ihn schliesst
    params.set("looper.sync", "send")
    co = ClockOut(params, None, tmp_path / "midi_out.json")
    co.ports = {USB: Sink(USB), MAC: Sink(MAC)}
    co._msgs = {"clock": "c"}
    co._send(["clock"])
    assert co.ports[USB].got == ["c"] and co.ports[MAC].got == []
    co.scan(FakeMido([USB, MAC]))
    assert list(co.ports) == [USB]
    params.set("looper.netmidi", "on")      # wieder an: Port kommt beim naechsten Scan
    midi._scan(mido)
    assert set(midi.ports) == {USB, MAC}
