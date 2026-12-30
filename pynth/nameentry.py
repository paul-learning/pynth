"""Preset-Namen mit einem Drehknopf eingeben: drehen, kurz druecken, lang druecken.

Reine Logik ohne I/O und ohne Uhr. EncoderBinding (encoders.py) ruft sie auf, Displays (oled.py) und
Web-UI zeigen view(). Es beginnt mit einem Vorschlag ("my sound 1"):
  - drehen: waehlt ein Zeichen; das erste Drehen ueberschreibt den Vorschlag
  - kurz druecken: Zeichen uebernehmen, weiter zur naechsten Stelle (beim Vorschlag: hinten anhaengen)
  - Zeichen "←" (eine Raste links vom Leerzeichen): druecken loescht das letzte Zeichen, bei leerem
    Namen bricht es ab
  - lang druecken: speichern (name()). Gibt es den Namen schon, erst beim zweiten Mal (confirm).
"""
from __future__ import annotations

BACK = "←"
CHARS = " abcdefghijklmnopqrstuvwxyz0123456789-" + BACK      # im Kreis: links vom Leerzeichen liegt BACK
MAX_LEN = 20
SUGGESTION = "my sound {n}"
# Hinweise deutsch, Displays und Browser uebersetzen (i18n.py); auf dem Display hoechstens 21 Zeichen
HINT_SAVE, HINT_DELETE, HINT_CANCEL = "Lang: speichern", "Drücken: löschen", "Drücken: abbrechen"
HINT_EXISTS, HINT_FAILED = "Überschreiben? Lang", "Fehler beim Speichern"
HINTS = (HINT_SAVE, HINT_DELETE, HINT_CANCEL, HINT_EXISTS, HINT_FAILED)


def find(names, name: str) -> str | None:
    """Vorhandener Name, Gross/Klein egal (die Displays kennen nur Grossbuchstaben)."""
    return next((n for n in names if n.lower() == name.lower()), None)


def suggest(names) -> str:
    """Erster freier Vorschlag: my sound 1, my sound 2, ..."""
    n = 1
    while find(names, SUGGESTION.format(n=n)):
        n += 1
    return SUGGESTION.format(n=n)


class NameEntry:
    def __init__(self, suggestion: str):
        self.suggestion = suggestion
        self.text = suggestion                  # uebernommene Zeichen
        self.char: str | None = None            # Zeichen an der Schreibstelle; None = Vorschlag unberuehrt
        self.confirm: str | None = None         # dieser vorhandene Name wird beim naechsten Mal ersetzt
        self.failed = False
        self._rest = 0.0                        # angefangene Raste

    def turn(self, detents: float):
        self._rest += detents
        n = int(self._rest)
        if not n:
            return
        self._rest -= n
        self.confirm, self.failed = None, False
        if self.char is None:
            self.text, self.char = "", CHARS[0]
        self.char = CHARS[(CHARS.index(self.char) + n) % len(CHARS)]

    def press(self) -> bool:
        """Kurz gedrueckt. False = abbrechen."""
        self.confirm, self.failed = None, False
        if self.char is None:
            self.char = CHARS[0]
        elif self.char == BACK:
            if not self.text:
                return False
            self.text = self.text[:-1]
        elif len(self.text) < MAX_LEN - 1 and (self.text or self.char != " "):
            self.text, self.char = self.text + self.char, CHARS[0]
        return True

    def name(self) -> str:
        """Was gespeichert wird (nichts eingegeben: der Vorschlag)."""
        last = self.char if self.char and self.char != BACK else ""
        return " ".join((self.text + last).split()) or self.suggestion

    def hint(self) -> str:
        if self.failed:
            return HINT_FAILED
        if self.confirm:
            return HINT_EXISTS
        if self.char == BACK:
            return HINT_DELETE if self.text else HINT_CANCEL
        return HINT_SAVE

    def view(self) -> dict:
        """cursor = Schreibstelle in text, None = der ganze Vorschlag ist gewaehlt."""
        return {"text": self.text + (self.char or ""), "cursor": None if self.char is None else len(self.text)}
