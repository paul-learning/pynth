"""Presets am Encoder speichern: Namenseingabe (nameentry.py) und Bedienung am Preset-Knopf."""
from types import SimpleNamespace

import pytest

from pynth import encoders, i18n
from pynth.encoders import EncoderBinding, EncoderPoller, Unit
from pynth.events import EventBus
from pynth.nameentry import CHARS, MAX_LEN, NameEntry, suggest
from pynth.params import ParamStore
from pynth.presets import PresetStore

LONG_PRESS = encoders.LONG_PRESS + 0.01         # knapp darueber (Rundung)
K = 7                                             # Preset-Knopf: Encoder 2, rote Seite


class Rig:
    """Preset-Knopf mit echtem PresetStore und einer Uhr von Hand."""

    def __init__(self, tmp_path):
        self.now = 0.0
        self.ps = ParamStore()
        self.store = PresetStore(tmp_path / "presets")
        self.store.save("Bass", self.ps.values)
        self.b = EncoderBinding(
            SimpleNamespace(params=self.ps), presets=self.store.list, clock=lambda: self.now,
            load_preset=lambda n: self.ps.load_flat(self.store.load(n), n),
            save_preset=lambda n: self.store.save_current(self.ps, n, overwrite=True))
        self.u = Unit(0x41, 1, 4)
        self.b(self.u, ("switch", 0))

    def turn(self, detents):
        self.b(self.u, ("turn", K, 2 * detents, False))

    def press(self, secs=0.1):
        self.b(self.u, ("press", K))
        self.now += secs
        self.b.tick(self.u)
        self.b(self.u, ("release", K))

    def open(self):
        self.turn(50)                             # ans Ende: hinter dem letzten Preset
        assert self.view["preset_new"] and self.view["knobs"][K]["press"] == "Name eingeben"
        self.press(2 * LONG_PRESS)                # auch lang gedrueckt: oeffnet nur, speichert nicht
        assert self.view["naming"]

    @property
    def view(self):
        return self.b.view(self.u)

    def type(self, text):
        for i, ch in enumerate(text):
            if i:
                self.press()
            self.turn(CHARS.index(ch))


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_vorschlag_mit_langem_druck_speichern(rig):
    rig.ps.set("filter.cutoff", 432)
    rig.open()
    assert rig.view["naming"] == {"text": "my sound 1", "cursor": None, "hint": "Lang: speichern"}
    rig.press(LONG_PRESS)
    assert rig.store.list() == ["Bass", "my sound 1"]
    assert rig.store.load("my sound 1")["filter.cutoff"] == pytest.approx(432)
    assert rig.ps.preset_name == rig.view["preset"] == "my sound 1" and rig.view["naming"] is None
    assert rig.b.touched[1][0] == encoders.SAVED
    rig.open()
    assert rig.view["naming"]["text"] == "my sound 2"            # zaehlt hoch


def test_speichert_schon_beim_halten(rig):
    rig.open()
    rig.b(rig.u, ("press", K))
    rig.now += LONG_PRESS
    rig.b.tick(rig.u)
    assert "my sound 1" in rig.store.list()
    rig.b(rig.u, ("release", K))                                 # Loslassen danach tut nichts
    assert rig.view["naming"] is None and rig.ps.preset_name == "my sound 1"


def test_eigener_name_ueberschreibt_vorschlag(rig):
    rig.open()
    rig.type("pad 7")
    assert rig.view["naming"]["text"] == "pad 7" and rig.view["naming"]["cursor"] == 4
    rig.b(rig.u, ("turn", K, 2, True))                           # Wackeln beim Druecken zaehlt nicht
    rig.press(LONG_PRESS)
    assert rig.store.list() == ["Bass", "pad 7"]


def test_vorhandener_name_fragt_nach(rig):
    rig.ps.set("filter.cutoff", 432)
    rig.open()
    rig.type("bass")
    rig.press(LONG_PRESS)
    assert rig.view["naming"]["hint"] == "Überschreiben? Lang"
    assert rig.store.load("Bass")["filter.cutoff"] != pytest.approx(432)
    rig.turn(1)                                                  # weiter tippen nimmt die Frage zurueck
    rig.turn(-1)
    assert rig.view["naming"]["hint"] == "Lang: speichern"
    rig.press(LONG_PRESS)
    rig.press(LONG_PRESS)                                        # zweimal lang: ueberschreiben
    assert rig.store.list() == ["Bass"]                          # Gross/Klein egal, kein Doppel
    assert rig.store.load("Bass")["filter.cutoff"] == pytest.approx(432)


def test_abbrechen_und_seite_umschalten(rig):
    rig.open()
    rig.turn(-1)
    assert rig.view["naming"]["hint"] == "Drücken: abbrechen"
    rig.press()
    assert rig.view["naming"] is None and not rig.view["preset_new"]
    rig.open()
    rig.b(rig.u, ("switch", 0))                                  # nach einem Lesefehler: bleibt offen
    assert rig.view["naming"]
    rig.b(rig.u, ("switch", 1))
    rig.b(rig.u, ("switch", 0))
    assert rig.view["naming"] is None and rig.store.list() == ["Bass"]


def test_fehler_beim_speichern_bleibt_offen(rig):
    def voll(name):
        raise OSError(28, "No space left on device")
    rig.b.save_preset = voll
    rig.open()
    rig.press(LONG_PRESS)
    assert rig.view["naming"]["hint"] == "Fehler beim Speichern"


def test_name_entry_loeschen_anhaengen_laenge():
    e = NameEntry("my sound 1")
    e.press()                                                    # ohne Drehen: hinten anhaengen
    e.turn(2)
    assert e.name() == "my sound 1b"
    e.turn(-3)
    assert e.press() and e.press() and e.text == "my sound"
    assert e.name() == "my sound"
    e = NameEntry("x")
    e.turn(0.5)
    assert e.char is None                                        # halbe Raste: noch nichts
    for _ in range(2 * MAX_LEN):
        e.turn(1)
        e.press()
    assert len(e.name()) <= MAX_LEN
    assert suggest(["My Sound 1", "my sound 3"]) == "my sound 2"


def test_poller_ruft_tick_und_verdrahtung(tmp_path, monkeypatch):
    from pynth.app import build_encoders
    monkeypatch.setattr(encoders, "available", lambda *a, **k: True)
    ps, store = ParamStore(), PresetStore(tmp_path / "presets")
    ps.bus = ps.bus or EventBus()
    p = build_encoders(SimpleNamespace(encoders=((4, 0x41),), i2c_bus=None, page_switches=()),
                       SimpleNamespace(params=ps), presets=store, params=ps)
    p.on_event.save_preset("neu")
    assert store.list() == ["neu"] and isinstance(p, EncoderPoller)
    ticks = []
    p.on_tick = ticks.append
    monkeypatch.setattr(p, "_read", lambda u: ([0] * 8, bytes(8), 0))
    monkeypatch.setattr(p, "_write_leds", lambda u: None)
    p.poll_once()
    assert ticks == p.units


def test_texte_uebersetzt():
    from pynth.nameentry import HINTS
    assert [t for t in (*HINTS, encoders.NEW_TEXT, "Name eingeben") if t not in i18n.EN] == []
