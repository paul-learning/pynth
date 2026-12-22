"""Uebersetzung der Web-UI (#40): jeder Text der UI hat einen englischen Eintrag in pynth/i18n.py."""
import ast
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from pynth import btmidi, controller, i18n, looper, system, wifi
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
    texts += [x for pair in looper.STATE_TEXT.values() for x in pair] + list(system.MESSAGES.values()) + [system.CUTOFF_MSG] + list(wifi.MESSAGES)
    texts += list(btmidi.MESSAGES)
    missing = [t for t in texts if not _known(t)]
    assert not missing, missing


def test_placeholders_match():
    for de, en in i18n.EN.items():
        assert sorted(re.findall(r"\{(\w+)\}", de)) == sorted(re.findall(r"\{(\w+)\}", en)), de


def _msg_calls():
    """Alle Msg("...", k=...) mit festem Text im Server-Code: (Datei:Zeile, Text, Namen der Werte)."""
    out = []
    for f in sorted((ROOT / "pynth").glob("*.py")):
        for node in ast.walk(ast.parse(f.read_text())):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "Msg"
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                out.append((f"{f.name}:{node.lineno}", node.args[0].value, sorted(k.arg for k in node.keywords)))
    return out


def test_server_msgs_known_and_complete():
    """Server-Meldungen (#107): Text ist ein bekannter Schluessel, die Werte passen zu den Platzhaltern."""
    calls = _msg_calls()
    assert len(calls) > 30                              # Suche findet die Meldungen wirklich
    for where, text, names in calls:
        assert _known(text), (where, text)
        assert sorted(re.findall(r"\{(\w+)\}", text)) == names, (where, text, names)
    for label in system.BUSY_TEXT.values():
        assert _known(label), label


def test_msg_python_side():
    m = i18n.Msg("Läuft schon: {what}", what=i18n.Msg("Update"))
    assert json.loads(json.dumps(m)) == {"text": "Läuft schon: {what}", "vars": {"what": {"text": "Update"}}}
    assert str(m) == "Läuft schon: Update"
    assert str(i18n.lines("Fehler: {e}", "x")) == "Fehler: {e}\nx"


@pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")
def test_js_tr_msgs():
    """tr() in core.js: direkte Texte, Platzhalter und Server-Meldungen ({text, vars}, auch verschachtelt)."""
    src = (ROOT / "web" / "js" / "core.js").read_text()
    part = src[src.index("let LANG"):src.index("// Feste Texte aus index.html")]
    cases = [
        ("Resonanz", "Resonance"),
        (i18n.Msg("Verbinde mit {ssid} ...", ssid="Heimnetz"), "Connecting to Heimnetz ..."),
        (i18n.Msg("Gelernt: {label} -> Knob {k} in Bank {b}", label=i18n.Msg("Resonanz"), k=2, b=1),
         "Learned: Resonance -> knob 2 in bank 1"),
        (i18n.Msg("Läuft schon: {what}", what=i18n.Msg("Update")), "Already running: Update"),
        ("ganz unbekannt", "ganz unbekannt"),
        (i18n.Msg("ganz unbekannt: {x}", x="1"), "ganz unbekannt: 1"),
    ]
    js = (i18n.js_source() + "const localStorage = {getItem: () => 'en'}, document = {documentElement: {}};\n"
          + part + f"\nconst C = {json.dumps([c for c, _ in cases])};\n"
          "console.log(JSON.stringify([C.map(k => tr(k)), tr('{n} Takte', {n: 3})]));")
    got, takte = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert got == [want for _, want in cases]
    assert takte == "3 bars"
