"""Uebersetzung der Web-UI (#40): jeder Text der UI hat einen englischen Eintrag in pynth/i18n.py."""
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from pynth import controller, i18n, looper, system, wifi
from pynth.params import GROUP_LABELS, PARAMS

ROOT = Path(__file__).resolve().parent.parent
LETTER = re.compile(r"[A-Za-zÄÖÜäöüß]")


def _known(s: str) -> bool:
    return s in i18n.EN or s in i18n.SAME or not LETTER.search(s)


class _Texts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "code", "pre"):
            self.skip += 1
        for k, v in attrs:
            if k in ("title", "placeholder", "data-empty") and v:
                self.out.append(v)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "code", "pre"):
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            t = " ".join(data.split())
            if t:
                self.out.append(t)


def _js_tr_literals(src: str) -> list[str]:
    """Texte in tr('...'): aneinandergehaengte Literale ('a' + 'b') zaehlen als ein Text."""
    out = []
    for m in re.finditer(r"\btr\(", src):
        i, depth, args = m.end(), 1, ""
        while depth:                                   # Argument bis zur passenden Klammer
            c = src[i]
            if c in "'`\"":
                j = src.index(c, i + 1)
                args += src[i:j + 1]
                i = j + 1
                continue
            depth += {"(": 1, ")": -1}.get(c, 0)
            if c == "," and depth == 1:
                break                                  # danach kommen die Platzhalter-Werte
            args += c if depth else ""
            i += 1
        for group in re.findall(r"(?:'[^']*'\s*\+\s*)*'[^']*'", args):
            out.append("".join(re.findall(r"'([^']*)'", group)))
    return out


def test_index_html_texts_translated():
    p = _Texts()
    p.feed((ROOT / "web" / "index.html").read_text())
    missing = [t for t in p.out if not _known(t)]
    assert not missing, missing


def test_js_texts_translated():
    found = []
    for f in sorted((ROOT / "web" / "js").glob("*.js")):
        found += _js_tr_literals(f.read_text())
    assert len(found) > 80                              # Parser findet die Texte wirklich
    missing = [t for t in found if not _known(t)]
    assert not missing, missing


def test_server_texts_translated():
    texts = [p.label for p in PARAMS] + [x for p in PARAMS for x in p.labels] + [p.unit for p in PARAMS]
    texts += list(GROUP_LABELS.values()) + list(controller.TRANSPORT_LABELS)
    texts += [x for pair in looper.STATE_TEXT.values() for x in pair] + list(system.MESSAGES.values()) + list(wifi.MESSAGES)
    missing = [t for t in texts if not _known(t)]
    assert not missing, missing


def test_placeholders_match():
    for de, en in i18n.EN.items():
        assert sorted(re.findall(r"\{(\w+)\}", de)) == sorted(re.findall(r"\{(\w+)\}", en)), de


@pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")
def test_js_tr_patterns():
    """tr() in core.js: direkte Texte, Platzhalter und Server-Meldungen mit eingesetzten Werten."""
    src = (ROOT / "web" / "js" / "core.js").read_text()
    part = src[src.index("let LANG"):src.index("// Feste Texte aus index.html")]
    cases = {
        "Resonanz": "Resonance",
        "Verbinde mit Heimnetz ...": "Connecting to Heimnetz ...",
        "Gelernt: Resonanz -> Knob 2 in Bank 1": "Learned: Resonance -> knob 2 in bank 1",
        "Läuft schon: Update": "Already running: Update",
        "ganz unbekannt": "ganz unbekannt",
    }
    js = (i18n.js_source() + "const localStorage = {getItem: () => 'en'}, document = {documentElement: {}};\n"
          + part + f"\nconst C = {json.dumps(cases)};\n"
          "console.log(JSON.stringify([Object.keys(C).map(k => tr(k)), tr('{n} Takte', {n: 3})]));")
    got, takte = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got == list(cases.values())
    assert takte == "3 bars"
