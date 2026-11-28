"""Event-Bus: Namen an einer Stelle, volle Queue trennt den Browser (#66)."""
import queue
import re
from pathlib import Path

import pytest

from pynth import events
from pynth.events import EventBus
from pynth.params import ParamStore

ROOT = Path(__file__).resolve().parent.parent


def test_publish_reaches_all_subscribers():
    bus = EventBus()
    a, b = bus.subscribe(), bus.subscribe()
    bus.publish(events.PARAM, {"id": "x"})
    assert a.get(0) == b.get(0) == (events.PARAM, {"id": "x"})
    bus.unsubscribe(a)
    assert bus.count() == 1


def test_full_queue_drops_client_instead_of_losing_events():
    bus = EventBus()
    slow, ok = bus.subscribe(), bus.subscribe()
    for i in range(events.QUEUE_SIZE + 1):
        bus.publish(events.PARAM, i)
        if i % 100 == 0:
            while True:                   # der schnelle Browser liest mit
                try:
                    ok.get(0)
                except queue.Empty:
                    break
    assert slow.dropped and not ok.dropped
    assert bus.count() == 1


def test_paramstore_publishes_on_bus():
    ps = ParamStore()
    sub = ps.bus.subscribe()
    ps.set("master.volume", 0.3)
    event, data = sub.get(0)
    assert event == events.PARAM and data["id"] == "master.volume"


def test_browser_listens_to_exactly_the_known_events():
    html = "".join(f.read_text() for f in (ROOT / "web" / "js").glob("*.js"))
    heard = set(re.findall(r"es\.addEventListener\('(\w+)'", html))
    assert heard == events.NAMES


@pytest.mark.parametrize("path", sorted((ROOT / "pynth").glob("*.py")), ids=lambda p: p.name)
def test_no_event_names_as_string_literals(path):
    src = path.read_text()
    assert not re.search(r"(publish|broadcast)\(\s*[\"']", src), "Event-Namen aus pynth/events.py nehmen"
