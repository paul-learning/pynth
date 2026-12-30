"""Displays ueber den Encodern (oled.py): Bild aus der Encoder-Ansicht, nur Geaendertes schreiben,
Fehler ohne Absturz, Schlafen und Wecken."""
from types import SimpleNamespace

import pytest

from pynth import oled
from pynth.app import build_displays
from pynth.encoders import EncoderBinding, Unit
from pynth.params import ParamStore


class FakeDev:
    """SH1106 im Speicher; fail = so viele Zugriffe werfen OSError."""

    def __init__(self, bus, log):
        self.bus, self.log = bus, log
        self.fail = 0

    def _io(self, what):
        if self.fail:
            self.fail -= 1
            raise OSError(121, "Remote I/O error")
        self.log.append(what)

    def init(self):
        self._io(("init",))

    def command(self, *cmd):
        self._io(("cmd", *cmd))

    def page(self, p, data, x0=0):
        assert 0 < len(data) and x0 + len(data) <= oled.W
        self._io(("page", p))
        self.sent = getattr(self, "sent", 0) + len(data)

    def close(self):
        self.log.append(("close",))


def unit_view(params, page="green", index=0, held=None):
    binding = EncoderBinding(SimpleNamespace(params=params))
    u = Unit(0x41, index, 5)
    binding._page[index] = page
    binding._held[index] = held
    return {"online": True, **binding.view(u)}


def test_schrift_alle_zeichen_gleich_breit():
    assert {len(c) for c in oled.FONT5.values()} == {5}
    assert {len(c) for c in oled.FONT3.values()} == {3}
    assert all(b < 1 << 7 for c in oled.FONT5.values() for b in c)


def test_parse_buses():
    assert oled.parse_buses(None) is None
    assert oled.parse_buses("off") == ()
    assert oled.parse_buses("5,6") == (5, 6)
    with pytest.raises(ValueError):
        oled.parse_buses("x")
    assert oled.resolve_buses(None, exists=lambda p: p.endswith("-5")) == (5,)


def test_kuerzel_fuer_jeden_regler_der_belegung():
    from pynth.encoders import LAYOUT, BARS
    ids = {x for page in LAYOUT.values() for unit in page for knob in unit for x in (knob[0], knob[2]) if x}
    ids = {"looper.bars" if x == BARS else x for x in ids}
    assert ids <= set(oled.SHORT), ids - set(oled.SHORT)
    assert all(len(s) <= 3 for s in oled.SHORT.values())       # 3 Zeichen passen in 16 Pixel


def test_seite_und_werte_als_spalten():
    ps = ParamStore()
    sc = oled.scene(unit_view(ps), 1, ps)
    assert sc[:3] == ("knobs", "E1 Osc Env", "Pg 1")
    labels = [c[0] for c in sc[3]]
    assert labels == ["OS1", "OS2", "DET", "NOI", "ATK", "DEC", "SUS", "REL"]
    ps.set("mix.osc1", 1.0)
    full = oled.scene(unit_view(ps), 1, ps)[3][0][1]
    ps.set("mix.osc1", 0.0)
    empty = oled.scene(unit_view(ps), 1, ps)[3][0][1]
    assert full[1] > empty[1]
    red = oled.scene(unit_view(ps, "red", 1), 2, ps)
    assert red[1:3] == ("E2 Arp Preset", "Pg 2") and red[3][7][0] == "PRE"


def test_gehalten_zeigt_gedrueckt_drehen():
    ps = ParamStore()
    sc = oled.scene(unit_view(ps, held=0), 1, ps)
    assert sc[2] == "Hold"
    assert [c[0] for c in sc[3]][:5] == ["WV1", "WV2", "OC1", "OC2", "BAR"]
    assert sc[3][5][0] == "-" and sc[3][5][1] is None
    # Knopf ohne gedrueckt drehen (Stop): normale Belegung bleibt
    assert oled.scene(unit_view(ps, held=5), 1, ps)[2] == "Pg 1"


def test_gedreht_gross_dann_wieder_spalten():
    ps = ParamStore()
    ps.set("filter.cutoff", 2500)
    v = unit_view(ps, index=1)
    sc = oled.scene(v, 2, ps, touched=("filter.cutoff", 10.0), now=10.5)
    assert sc[0] == "big" and sc[3:5] == ("Cutoff", "2.5k Hz")
    assert oled.scene(v, 2, ps, touched=("filter.cutoff", 10.0), now=10.0 + oled.TOUCH_SHOW + 0.1)[0] == "knobs"
    pre = oled.scene({**v, "preset": "Warm Pad"}, 2, ps, touched=("@preset", 1.0), now=1.0)
    assert pre[3:5] == ("Preset", "Warm Pad")


def test_werte_kurz():
    ps = ParamStore()
    p = ps.params
    assert oled.fmt(p["env.attack"], 0.01) == "10 ms"
    assert oled.fmt(p["env.release"], 2.5) == "2.50 s"
    assert oled.fmt(p["voice.transpose"], -3) == "-3 st"
    assert oled.fmt(p["filter.env_amount"], 0.5) == "+50"
    assert oled.fmt(p["mix.osc1"], 0.6) == "60"
    assert oled.fmt(p["lfo.target"], "pitch") == "Pitch"
    assert oled.fmt(p["looper.bpm"], 120) == "120 BPM"


def test_ohne_einheit_hinweis_und_bild():
    ps = ParamStore()
    sc = oled.scene(None, 2, ps)
    assert sc == ("msg", "Encoder 2", "not connected")
    f = oled.render(sc)
    assert any(f.buf)
    # Kopfzeile invertiert, Balken gezeichnet
    f = oled.render(oled.scene(unit_view(ps), 1, ps))
    assert f.get(0, 0) and f.get(4, oled.BAR_TOP)


def test_schreibt_nur_geaenderte_seiten_und_schlaeft():
    log = []
    s = oled.Screen(0, 5, factory=lambda bus: FakeDev(bus, log))
    ps = ParamStore()
    s.show(oled.scene(unit_view(ps), 1, ps), 0.0)
    assert log[0] == ("init",) and sum(1 for x in log if x[0] == "page") == oled.PAGES
    log.clear()
    s.show(oled.scene(unit_view(ps), 1, ps), 1.0)           # nichts geaendert: nichts schreiben
    assert log == []
    ps.set("mix.osc1", 0.0)
    s.show(oled.scene(unit_view(ps), 1, ps), 2.0)
    pages = [x[1] for x in log if x[0] == "page"]
    assert 0 < len(pages) < oled.PAGES and 0 not in pages     # Kopfzeile bleibt
    log.clear()
    s.show(s.scene, 2.0 + oled.SLEEP_AFTER + 1)
    assert log == [("cmd", oled.DISPLAY_OFF)] and s.asleep
    log.clear()
    ps.set("mix.osc1", 0.5)
    s.show(oled.scene(unit_view(ps), 1, ps), 1000.0)
    assert log[0] == ("cmd", oled.DISPLAY_ON) and not s.asleep


def test_fehler_wartet_und_verbindet_neu():
    log = []
    devs = []

    def factory(bus):
        if not devs:                                          # erster Versuch: kein Display am Bus
            devs.append(None)
            raise FileNotFoundError(2, "kein Bus")
        d = FakeDev(bus, log)
        devs.append(d)
        return d

    s = oled.Screen(1, 6, factory=factory)
    ps = ParamStore()
    sc = oled.scene(None, 2, ps)
    s.show(sc, 0.0)
    assert not s.online and s.retry_at == oled.BACKOFF_START
    s.show(sc, 1.0)                                           # wartet noch
    assert len(devs) == 1
    s.show(sc, oled.BACKOFF_START)
    assert s.online and log[0] == ("init",)
    devs[-1].fail = 1                                         # Display abgezogen
    s.show(oled.scene(unit_view(ps), 2, ps), 3.0)
    assert not s.online and s.dev is None
    s.show(oled.scene(unit_view(ps), 2, ps), 3.0 + oled.BACKOFF_START)
    assert s.online and log.count(("init",)) == 2           # neu eingerichtet, alles neu gezeichnet


def test_binding_merkt_gedrehten_regler():
    ps = ParamStore()
    c = SimpleNamespace(params=ps, nudge_param=lambda *a, **k: None, transport=lambda *a: None)
    b = EncoderBinding(c, clock=lambda: 7.0)
    u = Unit(0x41, 1, 4)
    b(u, ("switch", 1))
    b(u, ("turn", 0, 2, False))
    assert b.touched[1] == ("filter.cutoff", 7.0)


def test_displays_tick_und_verdrahtung():
    ps = ParamStore()
    log = []
    view = {"units": [unit_view(ps)]}
    d = oled.Displays((5, 6), lambda: view, ps, factory=lambda bus: FakeDev(bus, log), clock=lambda: 0.0)
    d.tick()
    assert d.screens[0].scene[0] == "knobs" and d.screens[1].scene[0] == "msg"
    assert [x["online"] for x in d.info()] == [True, True]
    args = SimpleNamespace(displays=())
    assert build_displays(args, object(), ps) is None                      # --displays off
    assert build_displays(SimpleNamespace(displays=None), None, ps) is None  # keine Encoder


def test_alle_display_texte_englisch():
    """Jeder deutsche Text, den ein Display zeigen kann, hat einen englischen Eintrag (wie test_i18n)."""
    from pynth import i18n
    from pynth.params import PARAMS

    def known(t):
        return t in i18n.EN or t in i18n.SAME
    texts = [*oled.TITLES.values(), *oled.PAGE_TAGS.values(), "Halten", "nicht verbunden", "Drücken: laden",
             *oled.LONG.values()]
    for p in PARAMS:
        if p.id in oled.SHORT and p.id not in oled.LONG:
            texts.append(p.label)
        texts += [str(x) for x in p.labels]
    assert [t for t in texts if not known(t)] == []


def test_schnelle_schrift_wie_pixelweise():
    """Text als Bytes (schneller Weg) gibt dasselbe Bild wie Pixel fuer Pixel."""
    for y in (0, 3, 13, 56):
        fast, slow = oled.Frame(), oled.Frame()
        fast.fill(0, 0, 40, 20)
        slow.fill(0, 0, 40, 20)
        fast.text(1, y, "Cutoff 2.5k", on=y != 3)
        x = 1
        for ch in oled.norm("Cutoff 2.5k"):
            for cx, bits in enumerate(oled.FONT5[ch]):
                for yy in range(7):
                    if bits >> yy & 1:
                        slow.pixel(x + cx, y + yy, y != 3)
            x += 6
        assert fast.buf == slow.buf, y


def test_nur_geaenderte_spalten_und_hoechstens_10_bilder():
    log = []
    devs = []
    s = oled.Screen(0, 5, factory=lambda bus: devs.append(FakeDev(bus, log)) or devs[-1])
    ps = ParamStore()
    s.show(oled.scene(unit_view(ps), 1, ps), 0.0)
    devs[0].sent = 0
    ps.set("mix.osc1", 0.0)                                   # nur Spalte 1 aendert sich
    s.show(oled.scene(unit_view(ps), 1, ps), 0.05)            # zu schnell: wartet
    assert devs[0].sent == 0
    s.show(oled.scene(unit_view(ps), 1, ps), 0.1)
    assert 0 < devs[0].sent <= 16 * oled.PAGES


def test_preset_name_eingeben():
    from pynth import i18n, nameentry
    ps = ParamStore()
    unit = {**unit_view(ps, "red", 1), "naming": {"text": "my sound 1", "cursor": None, "hint": nameentry.HINT_SAVE}}
    sc = oled.scene(unit, 2, ps, ("filter.cutoff", 0.0), 0.1)     # bleibt stehen, auch wenn sonst gedreht wird
    assert sc[0] == "name" and sc[4:] == ("my sound 1", None, "Hold: save")
    f = oled.render(sc)
    assert f.get(4, 44) and f.get(121, 44)                        # Strich unter dem ganzen Vorschlag
    long = oled.render(("name", "", "", "", "x" * 14 + "a", 14, ""))
    assert not long.get(4, 44) and long.get(4 + 9 * 12, 44)       # Schreibstelle bleibt im Bild
    for t in (*nameentry.HINTS, "Drücken: Name", "Gespeichert", "+ Speichern"):
        assert t in i18n.EN
        assert max(oled.text_width(t), oled.text_width(i18n.EN[t])) <= oled.W, t
    new = {**unit_view(ps, "red", 1), "preset": "+ Speichern", "preset_new": True}
    assert oled.scene(new, 2, ps, (oled.PRESET, 0.0), 0.1)[4] == "+ Save"
    assert oled.scene(unit_view(ps, "red", 1), 2, ps, (oled.SAVED, 0.0), 0.1)[-1] == "Saved"
