"""Startbild auf den Displays (splash.py): Bilder, wenig Bus-Last, Ende per SIGTERM oder Zeit, Uebergabe."""
import os
import signal
import subprocess
import sys

from pynth import oled, splash


class FakeDev:
    def __init__(self, bus, log):
        self.bus, self.log = bus, log

    def init(self):
        self.log.append(("init", self.bus))

    def command(self, *cmd):
        self.log.append(("cmd", self.bus, *cmd))

    def page(self, p, data, x0=0):
        assert 0 < len(data) and x0 + len(data) <= oled.W
        self.log.append(("page", self.bus, len(data)))

    def close(self):
        pass


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 0.01)


def test_logo_wird_aufgedeckt_und_punkt_laeuft():
    first = splash.draw(0, 0)
    assert not any(first.get(x, y) for x in range(oled.W // 2, oled.W) for y in range(splash.LOGO_Y, 30))
    full = splash.draw(0, splash.REVEAL)
    assert any(full.get(x, y) for x in range(oled.W // 2, oled.W) for y in range(splash.LOGO_Y, 30))
    assert splash.draw(0, splash.REVEAL + 3).buf != splash.draw(0, splash.REVEAL + 4).buf


def test_tastatur_arpeggio_dreht_je_schritt_einen_knopf():
    for step in range(1, 40):
        changed = [k for k in range(8) if splash.knob_value(k, step) != splash.knob_value(k, step - 1)]
        assert changed == [step % 8]
    assert splash.draw(1, 0).buf != splash.draw(1, 2).buf        # naechste Note


def test_wenig_bytes_pro_bild_nach_dem_aufdecken():
    log = []
    s = oled.Screen(0, 5, factory=lambda bus: FakeDev(bus, log))
    s2 = oled.Screen(1, 6, factory=lambda bus: FakeDev(bus, log))
    for n in range(splash.REVEAL + 2):
        s.show(("splash", 0, n), n)
        s2.show(("splash", 1, n), n)
    log.clear()
    for n in range(splash.REVEAL + 2, splash.REVEAL + 26):
        s.show(("splash", 0, n), n)
        s2.show(("splash", 1, n), n)
    per_frame = sum(x[2] for x in log if x[0] == "page") / 24
    assert per_frame < 120, per_frame                         # ganze Bilder waeren 2 * 1024 Byte


def test_run_endet_nach_zeit_und_schaltet_aus(tmp_path):
    log, clock = [], Clock()
    pid = tmp_path / "splash.pid"
    n = splash.run(buses=(5, 6), max_seconds=2.0, clock=clock, sleep=clock.sleep,
                   factory=lambda bus: FakeDev(bus, log), pid_file=str(pid), exists=lambda p: True,
                   access=lambda p, m: True)
    assert 8 <= n <= 14                                       # ~6 Bilder/s
    assert ("cmd", 5, oled.DISPLAY_OFF) in log and ("cmd", 6, oled.DISPLAY_OFF) in log
    assert not pid.exists()


def test_run_ohne_displays_endet_gleich(tmp_path):
    clock = Clock()
    n = splash.run(buses=(5, 6), clock=clock, sleep=clock.sleep, factory=None,
                   pid_file=str(tmp_path / "p"), exists=lambda p: False)
    assert n == 0 and clock.t <= splash.WAIT_FOR_BUS + 1


def test_sigterm_beendet_run(tmp_path):
    log, clock = [], Clock()

    def sleep(s):
        clock.sleep(s)
        if clock.t > 1.0:
            os.kill(os.getpid(), signal.SIGTERM)

    old = signal.getsignal(signal.SIGTERM)
    try:
        n = splash.run(buses=(5,), clock=clock, sleep=sleep, factory=lambda bus: FakeDev(bus, log),
                       pid_file=str(tmp_path / "p"), exists=lambda p: True, access=lambda p, m: True)
    finally:
        signal.signal(signal.SIGTERM, old)
    assert 0 < n < 20 and log[-1] == ("cmd", 5, oled.DISPLAY_OFF)


def test_stop_beendet_laufendes_startbild(tmp_path):
    pid_file = tmp_path / "splash.pid"
    assert splash.stop(pid_file=str(pid_file)) is False       # keins da
    p = subprocess.Popen([sys.executable, "-c", "import time  # pynth.splash\ntime.sleep(30)"])
    try:
        pid_file.write_text(str(p.pid))
        assert splash.stop(wait=2.0, pid_file=str(pid_file)) is True
        assert p.wait(timeout=2) == -signal.SIGTERM
    finally:
        p.kill()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:                                                      # fremder Prozess mit der PID: nicht anfassen
        pid_file.write_text(str(other.pid))
        assert splash.stop(wait=0, pid_file=str(pid_file)) is False
        assert other.poll() is None
    finally:
        other.kill()


def test_wartet_auf_rechte_und_versucht_schnell_neu(tmp_path):
    """Beim Booten: Bus erst ohne Rechte (udev), dann antwortet das Display kurz nicht. Das Startbild
    muss trotzdem nach Sekundenbruchteilen da sein (nicht erst nach pynths Pausen bis 30 s)."""
    log, clock = [], Clock()
    tries = []

    def factory(bus):
        tries.append(clock.t)
        if len(tries) < 3:
            raise OSError(121, "Remote I/O error")
        return FakeDev(bus, log)

    n = splash.run(buses=(5,), max_seconds=5.0, clock=clock, sleep=clock.sleep, factory=factory,
                   pid_file=str(tmp_path / "p"), exists=lambda p: True,
                   access=lambda p, m: clock.t > 1.0)
    assert tries[0] > 1.0                                   # erst mit Rechten geoeffnet
    first_page = next(i for i, x in enumerate(log) if x[0] == "page")
    assert first_page >= 0 and tries[-1] - tries[0] < 1.5 and n > 0


def test_erstes_display_wartet_nicht_auf_das_zweite(tmp_path):
    log, clock = [], Clock()
    n = splash.run(buses=(5, 6), max_seconds=4.0, clock=clock, sleep=clock.sleep,
                   factory=lambda bus: FakeDev(bus, log), pid_file=str(tmp_path / "p"),
                   exists=lambda p: p.endswith("-5") or clock.t > 2.0, access=lambda p, m: True)
    inits = [x[1] for x in log if x[0] == "init"]
    first6 = next(i for i, x in enumerate(log) if x == ("init", 6))
    assert inits == [5, 6] and any(x[0] == "page" and x[1] == 5 for x in log[:first6]) and n > 0
