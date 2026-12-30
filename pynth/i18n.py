"""Uebersetzung der Web-UI (#40): Deutsch ist die Quelle, hier steht das Englische dazu.

Schluessel sind die deutschen Texte, wie sie in `web/index.html`, in `tr('...')` in
`web/js/*.js` und in den Texten vom Server (Regler, Gruppen, Looper, Meldungen) stehen.
`{name}` ist ein Platzhalter: im JS `tr('{n} Takte', {n})`. Meldungen vom Server mit
eingesetzten Werten sind `Msg("Verbinde mit {ssid} ...", ssid=...)` (#107): im JSON
{"text": Schluessel, "vars": {...}}, der Browser uebersetzt mit `tr(msg)`. Werte, die selbst
uebersetzt werden sollen, sind wieder ein Msg. Der Browser muss so nie raten, was eingesetzt ist.
Der Browser bekommt die Tabelle als `/js/texts.js` (web.py) und uebersetzt selbst;
gespeicherte Werte bleiben sprachneutral (#75).

Fehlt ein Text, bleibt er deutsch. tests/test_i18n.py prueft, dass alle Texte der UI hier
stehen (oder in SAME, wenn sie auf Englisch gleich heissen), auch jedes `Msg(...)` im Code.
"""
from __future__ import annotations

import json
import re


class Msg(dict):
    """Meldung an die Web-UI: deutscher Text als Schluessel plus eingesetzte Werte.
    JSON: {"text": "...", "vars": {...}}; str() = fertiger deutscher Text (Log, Tests)."""

    def __init__(self, text: str, **vars):
        super().__init__(text=text, vars=vars) if vars else super().__init__(text=text)

    def __str__(self) -> str:
        vars = self.get("vars", {})
        return re.sub(r"\{(\w+)\}", lambda m: str(vars[m[1]]) if m[1] in vars else m[0], self["text"])

    __repr__ = __str__


def lines(*parts) -> Msg:
    """Mehrzeilige Meldung aus Teilen (Msg oder roher Text, z.B. git-Ausgabe), jede Zeile fuer sich."""
    parts = [p for p in parts if p]
    return Msg("\n".join(f"{{l{i}}}" for i in range(len(parts))), **{f"l{i}": p for i, p in enumerate(parts)})

LANGS = ("en", "de")
DEFAULT_LANG = "en"         # Synth-Begriffe sind meist englisch; Umschalter DE/EN in der Kopfzeile

# Auf Englisch gleich (kein Eintrag noetig, steht hier nur fuer den Test)
SAME = frozenset({
    "Pynth", "PYNTH", "Panic", "Stop", "Play", "Looper", "Bank 1", "120 BPM", "Update", "PIN", "WLAN", "LAN", "Hotspot",
    "System", "Osc 1", "Osc 2", "Noise", "Master", "Attack", "Decay", "Sustain", "Release", "Cutoff",
    "Drive", "Env Amount", "Rate", "Delay", "Analog", "BPM", "Click", "Mix", "LFO", "Filter", "Pitchbend",
    "Record", "● Overdub", "Knob", "Knobs", "Pads", "1/4", "1/8", "1/16", "Looper: Record / Stop / Play",
    "● Rec", "■ Stop", "▶ Play", "EN", "DE", "Hz", "ct", "s",
    "poly", "mono", "Legato", "Glide", "Arp", "Arpeggiator", "Hold", "1/8 T", "Sync", "Start",
    "E2 Filter FX", "E1 Global", "E2 Arp Preset", "Preset", "Osc 1 Mix", "Osc 2 Mix", "Noise Mix", "LFO Rate",
    "Delay Mix",
})

EN = {
    # --- Kopfzeile ---
    "Preset laden": "Load preset",
    "Preset-Name": "Preset name",
    # Preset am Encoder speichern (encoders.py, nameentry.py; auf dem Display hoechstens 21 Zeichen)
    "+ Speichern": "+ Save",
    "Name eingeben": "Enter name",
    "Drücken: Name": "Press: name",
    "Lang: speichern": "Hold: save",
    "Drücken: löschen": "Press: delete",
    "Drücken: abbrechen": "Press: cancel",
    "Überschreiben? Lang": "Exists! Hold: replace",
    "Fehler beim Speichern": "Save failed",
    "Gespeichert": "Saved",
    "Speichern": "Save",
    "Ausgewähltes Preset löschen": "Delete selected preset",
    "Löschen": "Delete",
    "Umbenennen": "Rename",
    "Aktuelles Preset umbenennen (neuen Namen ins Feld schreiben oder danach eingeben)":
        "Rename current preset (type the new name in the field, or enter it afterwards)",
    'Preset "{name}" gibt es schon. Überschreiben?': 'Preset "{name}" already exists. Overwrite?',
    'Neuer Name für "{name}":': 'New name for "{name}":',
    'Preset "{name}" löschen?': 'Delete preset "{name}"?',
    "Alle Noten aus": "All notes off",
    "Zwischen Detail-Ansicht und Live-Ansicht (nur die 8 Knobs der aktiven Bank) wechseln":
        "Switch between detail view and live view (only the 8 knobs of the active bank)",
    "Live-Ansicht": "Live view",
    "Detail-Ansicht": "Detail view",
    "Record (während Wiedergabe: Overdub)": "Record (during playback: overdub)",
    "Aktive Knob-Bank (Pads am Controller schalten um)": "Active knob bank (pads on the controller switch it)",
    "verbinde ...": "connecting ...",
    "Looper leer": "Looper empty",
    "Verbindung weg - versuche neu ...": "Connection lost - retrying ...",
    "Sprache": "Language",
    "Unbenannt": "Untitled",
    "Aktuell: {name}": "Current: {name}",
    "Stimmen": "Voices",
    # --- Live-Ansicht ---
    "An: auf dem Wert (unterer Teil der Kachel) hoch/runter wischen ändert ihn, Auswahl antippen, "
    "Doppeltipp = Standardwert. Oben auf der Kachel wischen scrollt.":
        "On: swipe up/down on the value (lower part of the tile) to change it, tap a choice to select it, "
        "double tap = default. Swiping on the top of the tile scrolls.",
    "✋ Touch aus": "✋ Touch off",
    "✋ Touch an": "✋ Touch on",
    "Vollbild (blendet die Browser-Leisten aus)": "Full screen (hides the browser bars)",
    "Vollbild beenden": "Exit full screen",
    "Kein Controller gefunden: die Live-Ansicht zeigt die Knob-Bänke, sobald ein MIDI-Controller da ist.":
        "No controller found: the live view shows the knob banks as soon as a MIDI controller is connected.",
    "frei": "free",
    "● greift": "● engaged",
    "○ abholen": "○ pick up",
    # --- Looper ---
    "Record: die Aufnahme startet mit dem ersten Ton. Während die Schleife läuft: Overdub":
        "Record: recording starts with the first note. While the loop plays: overdub",
    "Play (auch leer: nur Click)": "Play (also when empty: click only)",
    "leer": "empty",
    "Länge der Schleife (Vor/Zurück am Controller)": "Loop length (forward/back on the controller)",
    "1 Takt": "1 bar",
    "{n} Takte": "{n} bars",
    "4 Takte": "4 bars",
    "Tempo (Regler BPM, per L auf einen Knob legbar)": "Tempo (BPM control, can be put on a knob with L)",
    "Click (Metronom) an/aus, betonte Eins": "Click (metronome) on/off, accented one",
    "Click an": "Click on",
    "Click aus": "Click off",
    "Quantisierung der ganzen Schleife (auch nachträglich, aus = Original): aus → 1/4 → 1/8 → 1/16":
        "Quantize the whole loop (also afterwards, off = original): off → 1/4 → 1/8 → 1/16",
    "Q aus": "Q off",
    "Record: Aufnahme startet mit der ersten Note. Während die Schleife läuft: Overdub (dazuspielen)":
        "Record: recording starts with the first note. While the loop plays: overdub (play along)",
    "Play: Schleife von vorn abspielen": "Play: play the loop from the start",
    "Schleife löschen": "Clear loop",
    "Länge der Schleife in Takten (Vor/Zurück am Controller). Weniger Takte löschen nichts: "
    "mit mehr Takten kommen die Noten wieder.":
        "Loop length in bars (forward/back on the controller). Fewer bars delete nothing: "
        "with more bars the notes come back.",
    "Takt −": "Bar −",
    "Takt +": "Bar +",
    "Bereich des BPM-Reglers (Slider, Knob, Live-Ansicht). Erlaubt 30 bis 300. "
    "Kleiner Bereich = feinere Schritte am Knob.":
        "Range of the BPM control (slider, knob, live view). Allowed 30 to 300. "
        "Smaller range = finer steps on the knob.",
    "BPM-Regler von": "BPM control from",
    "bis": "to",
    "(30–300, Doppelklick = 120)": "(30–300, double click = 120)",
    "Tasten am Controller anlernen": "Learn controller buttons",
    "Feld anklicken, dann die Taste am Controller drücken. Rechtsklick löscht. Tasten, die MMC senden "
    "(viele Transport-Tasten ab Werk, auch Vor/Zurück), gehen ohne Anlernen. Eine Taste, die vorher "
    "die Bank umgeschaltet hat, wird dabei als Pad entfernt.":
        "Click a field, then press the button on the controller. Right click clears. Buttons that send MMC "
        "(many transport buttons out of the box, also forward/back) work without learning. A button that "
        "switched the bank before is removed as a pad.",
    "● Vorzähler {n}": "● Count-in {n}",
    "■ {n} Takte bereit": "■ {n} bars ready",
    "{n} Note": "{n} note",
    "{n} Noten": "{n} notes",
    "Takt {bar}, Schlag {beat}": "Bar {bar}, beat {beat}",
    "{name}: Taste drücken ...": "{name}: press button ...",
    # Looper-Zustand (looper.STATE_TEXT)
    "Vorzähler": "Count-in",
    "● Aufnahme": "● Recording",
    "bereit": "ready",
    "▶ läuft": "▶ playing",
    "Leer. Record: die Aufnahme startet mit dem ersten Ton und läuft über alle Takte. Play: nur Click, Rec = dazuspielen.":
        "Empty. Record: recording starts with the first note and runs over all bars. Play: click only, Rec = play along.",
    "● wartet": "● waiting",
    "Spiel los: die Aufnahme startet mit dem ersten Ton. Rec oder Stop = abbrechen.":
        "Go ahead: recording starts with the first note. Rec or Stop = cancel.",
    "● wartet auf den ersten Ton": "● waiting for the first note",
    "Vorzähler: die Aufnahme startet auf der Eins ...": "Count-in: recording starts on the one ...",
    "Aufnahme läuft bis zum Ende der Takte, dann spielt die Schleife. Rec = weiter aufnehmen, "
    "Play = fertig, Stop = aus.":
        "Recording runs to the end of the bars, then the loop plays. Rec = keep recording, "
        "Play = done, Stop = off.",
    "Schleife bereit. Play spielt sie ab, Record nimmt neu auf.": "Loop ready. Play plays it, Record records anew.",
    "Schleife läuft. Regler wirken live mit. Rec = dazuspielen (Overdub), Stop = aus.":
        "Loop playing. Controls act live. Rec = play along (overdub), Stop = off.",
    "Overdub: was du spielst, kommt zur Schleife dazu. Rec oder Play = fertig.":
        "Overdub: what you play is added to the loop. Rec or Play = done.",
    # --- Controller ---
    "Controller-Knobs": "Controller knobs",
    "Name der Bank:": "Bank name:",
    "z.B. Filter, FX, Hüllkurve": "e.g. Filter, FX, Envelope",
    "Enter oder woanders hintippen speichert": "Enter or tapping elsewhere saves",
    "Bank belegen:": "Fill a bank:",
    "Bank wählen (Pad = nächste Bank, oder oben anklicken), dann „L“ am Regler klicken und einen der "
    "8 Knobs drehen. Rechtsklick auf „L“ entfernt die Belegung.":
        "Choose a bank (pad = next bank, or click it above), then click “L” on a control and turn one of "
        "the 8 knobs. Right click on “L” removes the assignment.",
    "Orange umrandet mit K1–K8 = Regler der aktiven Bank. Orange Zahl statt „L“ = Regler direkt "
    "(in allen Bänken) einem CC zugeordnet, z.B. der große Drehregler auf Master.":
        "Orange outline with K1–K8 = control in the active bank. Orange number instead of “L” = control "
        "mapped directly to a CC (in all banks), e.g. the big knob on Master.",
    "Controller einrichten (Knobs/Pads anlernen, Mod-Rad)": "Set up controller (learn knobs/pads, mod wheel)",
    "\"Einrichten\" drücken, dann nacheinander Knob 1 bis 8 drehen und Pad 1 bis 4 drücken. "
    "Einzelne Felder: anklicken und Knob/Pad bewegen, Rechtsklick löscht.":
        "Press \"Set up\", then turn knob 1 to 8 and press pad 1 to 4 one after another. "
        "Single fields: click and move the knob/pad, right click clears.",
    "Einrichten": "Set up",
    "Abbrechen": "Cancel",
    "Mod-Rad steuert:": "Mod wheel controls:",
    "MIDI-Monitor (letzte 40 Nachrichten, zum Kopieren markieren):":
        "MIDI monitor (last 40 messages, select to copy):",
    "Knobs nach Bankwechsel:": "Knobs after bank change:",
    "sofort greifen (voller Weg)": "jump immediately (full travel)",
    "erst abholen (Soft-Takeover, nichts springt)": "pick up first (soft takeover, nothing jumps)",
    "(frei)": "(free)",
    "Knob hat den Wert abgeholt": "Knob has picked up the value",
    "Soft-Takeover: Knob über den aktuellen Wert drehen, dann greift er":
        "Soft takeover: turn the knob past the current value, then it engages",
    "Jeder Druck schaltet zur nächsten Bank (1→2→3→4→1). Für Pads, die alle dasselbe senden.":
        "Each press switches to the next bank (1→2→3→4→1). For pads that all send the same.",
    "Weiter-Taste:": "Next button:",
    "Weiter-Taste": "Next button",
    "Klicken und Taste/Pad drücken zum Anlernen, Rechtsklick = aus":
        "Click and press a button/pad to learn, right click = off",
    "Jetzt Knob {n} drehen ...": "Now turn knob {n} ...",
    "Jetzt die Weiter-Taste drücken ...": "Now press the next button ...",
    "Jetzt Pad {n} drücken ...": "Now press pad {n} ...",
    "MIDI-Learn: klicken, dann Knopf am Controller bewegen. Rechtsklick = Zuordnung löschen":
        "MIDI learn: click, then move a control on the controller. Right click = delete mapping",
    "Zuordnung von \"{name}\" löschen?": "Delete mapping of \"{name}\"?",
    "Knob {k} in Bank {b} - Rechtsklick entfernt": "Knob {k} in bank {b} - right click removes",
    "CC {cc} (Kanal {ch}), alle Bänke - Rechtsklick löscht": "CC {cc} (channel {ch}), all banks - right click deletes",
    "MIDI-Learn: klicken, dann Knob drehen (Bank-Knob = aktive Bank, anderer Regler = alle Bänke)":
        "MIDI learn: click, then turn a knob (bank knob = active bank, other control = all banks)",
    "kein Gerät": "no device",
    "Learn aktiv fuer \"{name}\" - Knopf bewegen ...": "Learn active for \"{name}\" - move a control ...",
    "zuletzt: {msg}": "last: {msg}",
    # Meldungen vom Controller (controller.py, ueber midi.last)
    "Gelernt: {label} -> Knob {k} in Bank {b}": "Learned: {label} -> knob {k} in bank {b}",
    "CC {cc} ist kein Bank-Knob -> {label} gilt in ALLEN Bänken. Falls das ein Bank-Knob sein soll: "
    "Knobs unter 'Controller einrichten' neu anlernen.":
        "CC {cc} is not a bank knob -> {label} applies in ALL banks. If it should be a bank knob: "
        "learn the knobs again under 'Set up controller'.",
    "Note {note} (Kanal {ch}) ist als {role} belegt und spielt nicht. Lösen: in der Web-UI Rechtsklick "
    "auf das Feld.":
        "Note {note} (channel {ch}) is assigned as {role} and does not play. To free it: right click "
        "the field in the web UI.",
    "Looper-Taste „{name}“": "looper button “{name}”",
    "Note {note} (Kanal {ch}) Velocity {v}": "Note {note} (channel {ch}) velocity {v}",
    "Program Change {p} (Kanal {ch})": "Program change {p} (channel {ch})",
    "CC {cc} (Kanal {ch}) = {v}": "CC {cc} (channel {ch}) = {v}",
    "MMC {name} -> Looper": "MMC {name} -> Looper",      # Name uebersetzen (Takt + -> Bar +)
    "MIDI-Clock {name} -> Looper": "MIDI clock {name} -> Looper",
    "Weiter": "Continue",
    "intern": "internal",
    "MIDI-Clock": "MIDI clock",
    "MIDI-Clock senden an:": "Send MIDI clock to:",
    "Sync = Master: pynth schickt Tempo (MIDI-Clock), Start und Stop an andere Geräte":
        "Sync = Master: pynth sends tempo (MIDI clock), start and stop to other devices",
    "alle MIDI-Ausgänge": "all MIDI outputs",
    "aktiv, wenn Sync auf „Master“ steht": "active when Sync is set to “Master”",
    "sendet Clock, Start und Stop": "sending clock, start and stop",
    "kein MIDI-Ausgang gefunden": "no MIDI output found",
    "{name} (nicht verbunden)": "{name} (not connected)",
    "{name} (Netzwerk)": "{name} (network)",
    "Netzwerk-MIDI: als „{name}“ erreichbar": "Network MIDI: reachable as “{name}”",
    "Netzwerk-MIDI: aus": "Network MIDI: off",
    "Netzwerk-MIDI": "Network MIDI",
    "Pad {n}": "Pad {n}",
    # --- Regler (params.py) ---
    "Wellenform": "Waveform",
    "Oktave": "Octave",
    "Verstimmung": "Detune",
    "Farbe": "Color",
    "Resonanz": "Resonance",
    "Ziel": "Target",
    "Tiefe": "Depth",
    "Delay Zeit": "Delay time",
    "Hall Mix": "Reverb mix",
    "Hall Größe": "Reverb size",
    "Takte": "Bars",
    "HT": "st",                 # Halbtoene -> semitones
    "noch nichts empfangen": "nothing received yet",
    "Quantisierung": "Quantize",
    "Click Lautst.": "Click level",
    "aus": "off",
    "an": "on",
    "Tonhöhe": "Pitch",
    "Modus": "Mode",
    "Transponieren": "Transpose",
    # Encoder-Ansicht (live.js) und Belegung (encoders.py)
    "Global": "Global",
    "Live": "Live",
    "Presets": "Presets",
    "Preset wählen": "Choose preset",
    "gedrückt": "pressed",
    "Laden": "Load",
    "Arp an/aus": "Arp on/off",
    "🎛 Encoder": "🎛 Encoder",
    "Encoder-Ansicht: je Encoder eine Reihe mit 8 Kacheln wie an den Knöpfen, folgt dem Schalter (grüne/rote Seite). Knopf gedrückt halten zeigt, was gedrückt drehen tut":
        "Encoder view: one row of 8 tiles per encoder, like the knobs; follows the switch (green/red page). Holding a knob shows what push+turn does",
    "⌨ Tastatur": "⌨ Keyboard",
    "Tastatur in der Live-Ansicht ein-/ausblenden": "Show/hide the keyboard in the live view",
    "Muster": "Pattern",
    "Arp an": "Arp on",
    "Arp aus": "Arp off",
    "Arp Hold": "Arp hold",
    "Arpeggiator: aus → an → Hold (Tempo = BPM, Muster und Teilung in der Detail-Ansicht)":
        "Arpeggiator: off → on → hold (tempo = BPM, pattern and division in the detail view)",
    "hoch": "up",
    "runter": "down",
    "hoch-runter": "up-down",
    "Zufall": "random",
    "Teilung": "Division",
    "Oktaven": "Octaves",
    "Lautstärke": "Volume",
    # Displays ueber den Encodern (oled.py)
    "E1 Osc Hülle": "E1 Osc Env",
    "Seite 1": "Pg 1",
    "Seite 2": "Pg 2",
    "Halten": "Hold",
    "Drücken: laden": "Press: load",
    "Osc 1 Welle": "Osc 1 wave",
    "Osc 2 Welle": "Osc 2 wave",
    "Osc 1 Oktave": "Osc 1 octave",
    "Osc 2 Oktave": "Osc 2 octave",
    "LFO Welle": "LFO wave",
    "LFO Ziel": "LFO target",
    "LFO Tiefe": "LFO depth",
    "Noise Farbe": "Noise color",
    "Arp Muster": "Arp pattern",
    "Arp Teilung": "Arp division",
    "Arp Oktaven": "Arp octaves",
    # Gruppen (params.GROUP_LABELS)
    "Oszillator 1": "Oscillator 1",
    "Oszillator 2": "Oscillator 2",
    "Hüllkurve (ADSR)": "Envelope (ADSR)",
    "Ladder-Filter": "Ladder filter",
    "Effekte": "Effects",
    # --- Test-Klaviatur ---
    "Okt -": "Oct -",
    "Okt +": "Oct +",
    "Tastatur: A W S E D F T G Z H U J K O L": "Keyboard: A W S E D F T G Z H U J K O L",
    # --- WLAN ---
    "Hotspot geht aus, der Pi verbindet sich mit einem gespeicherten WLAN in Reichweite":
        "Hotspot turns off, the Pi connects to a saved Wi-Fi in range",
    "Ins bekannte WLAN wechseln": "Switch to known Wi-Fi",
    "WLANs suchen": "Search Wi-Fi",
    "Liste zeigen": "Show list",
    "Im Hotspot kann der Pi nicht suchen: dafür geht der Hotspot ca. 20 s aus":
        "In hotspot mode the Pi cannot search: the hotspot goes off for about 20 s",
    "Neu suchen (Hotspot ~20 s weg)": "Search again (hotspot gone ~20 s)",
    "Pi spannt sein eigenes WLAN auf (bestehende Verbindung wird getrennt)":
        "Pi opens its own Wi-Fi (the current connection is dropped)",
    "Hotspot starten": "Start hotspot",
    "WLAN-Name (SSID)": "Wi-Fi name (SSID)",
    "Passwort": "Password",
    "Verbinden": "Connect",
    "Ohne bekanntes WLAN macht der Pi nach etwa einer Minute den Hotspot „pynth“ auf, die UI ist dann unter "
    "http://pynth.home (oder http://10.42.0.1) erreichbar. Gespeicherte WLANs sind markiert: antippen und "
    "ohne Passwort „Verbinden“. Beim Wechsel ins WLAN wird der Hotspot getrennt: Tablet ins gleiche WLAN "
    "und http://pynth.local öffnen. Klappt es nicht (z.B. falsches Passwort), kommt der Hotspot nach ca. "
    "1–2 Minuten zurück.":
        "Without a known Wi-Fi the Pi opens the hotspot “pynth” after about a minute, the UI is then at "
        "http://pynth.home (or http://10.42.0.1). Saved networks are marked: tap one and “Connect” without "
        "a password. Switching to Wi-Fi drops the hotspot: put the tablet on the same Wi-Fi and open "
        "http://pynth.local. If it fails (e.g. wrong password), the hotspot comes back after about "
        "1–2 minutes.",
    "kein WLAN-Gerät": "no Wi-Fi device",
    "Hotspot aktiv ({ip})": "Hotspot active ({ip})",
    "verbunden mit {name}": "connected to {name}",
    "nicht verbunden": "not connected",
    "WLAN-Setup ist noch nicht installiert: {cmd}": "Wi-Fi setup is not installed yet: {cmd}",
    "suche ...": "searching ...",
    "Im Hotspot kann der Pi nicht gleichzeitig suchen: das ist die Liste von vor dem Hotspot. "
    "„Neu suchen“ schaltet den Hotspot dafür ca. 20 s aus, danach Seite neu laden. "
    "Fehlt dein Netz, Namen unten eintippen.":
        "In hotspot mode the Pi cannot search at the same time: this is the list from before the hotspot. "
        "“Search again” turns the hotspot off for about 20 s, then reload the page. "
        "If your network is missing, type its name below.",
    "keine WLANs gefunden": "no Wi-Fi networks found",
    # --- Hotspot-Passwort (#67) ---
    "Hotspot-Passwort": "Hotspot password",
    "Neues Hotspot-Passwort": "New hotspot password",
    "Passwort ändern": "Change password",
    "Hotspot „{ssid}“, Passwort: {pw}": "Hotspot “{ssid}”, password: {pw}",
    "Passwort muss {min} bis {max} Zeichen haben": "Password must have {min} to {max} characters",
    "Passwort muss 8 bis 63 Zeichen haben": "Password must have 8 to 63 characters",
    "Nur Buchstaben a-z/A-Z, Ziffern, Leerzeichen und einfache Zeichen (keine Umlaute)":
        "Only letters a-z/A-Z, digits, spaces and plain symbols (no umlauts)",
    "Ändere Hotspot-Passwort ...": "Changing hotspot password ...",
    "Hotspot-Passwort nicht lesbar: deploy/install-wifi.sh nochmal ausführen":
        "Hotspot password not readable: run deploy/install-wifi.sh again",
    "Hotspot-Passwort geaendert": "Hotspot password changed",
    "Du bist wahrscheinlich über den Hotspot hier. Der Hotspot startet mit dem neuen Passwort neu, "
    "die Verbindung reißt kurz ab: danach am Tablet das WLAN „{ssid}“ mit dem neuen Passwort verbinden. Weiter?":
        "You are probably connected through the hotspot. It restarts with the new password and the "
        "connection drops briefly: then connect the tablet to the Wi-Fi “{ssid}” with the new password. Continue?",
    "Hotspot startet mit dem neuen Passwort neu. Tablet neu verbinden, dann Seite neu laden.":
        "Hotspot restarts with the new password. Reconnect the tablet, then reload the page.",
    "Gespeichert. Gilt ab dem nächsten Hotspot-Start.": "Saved. Applies from the next hotspot start.",
    "gespeichert": "saved",
    "nicht in der Liste": "not in the list",
    "Passwort (leer = gespeichertes)": "Password (empty = saved one)",
    "offen, kein Passwort": "open, no password",
    "Bitte ein WLAN wählen oder den Namen eintippen": "Please choose a Wi-Fi or type its name",
    "WLAN-Passwörter haben mindestens 8 Zeichen": "Wi-Fi passwords have at least 8 characters",
    "Verbinde mit {ssid} ... Falls du über den Hotspot hier bist, reißt die Verbindung jetzt ab: "
    "Tablet ins WLAN „{ssid}“ und http://pynth.local öffnen.":
        "Connecting to {ssid} ... If you are here via the hotspot, the connection drops now: "
        "put the tablet on the Wi-Fi “{ssid}” and open http://pynth.local.",
    "Hotspot starten? Die aktuelle WLAN-Verbindung des Pi wird getrennt.":
        "Start the hotspot? The Pi's current Wi-Fi connection will be dropped.",
    "Hotspot ausschalten und ein bekanntes WLAN suchen? Findet der Pi keins, ist der Hotspot nach ca. "
    "1 Minute wieder da.":
        "Turn off the hotspot and look for a known Wi-Fi? If the Pi finds none, the hotspot is back after "
        "about 1 minute.",
    "Hotspot geht aus. Findet der Pi ein bekanntes WLAN, Tablet ins gleiche WLAN und http://pynth.local "
    "öffnen. Sonst ist der Hotspot in ca. 1 Minute wieder da.":
        "Hotspot turns off. If the Pi finds a known Wi-Fi, put the tablet on the same Wi-Fi and open "
        "http://pynth.local. Otherwise the hotspot is back in about 1 minute.",
    "Hotspot ist ca. 20 s aus. Danach verbindet sich das Tablet meist von selbst wieder, dann Seite neu laden.":
        "Hotspot is off for about 20 s. After that the tablet usually reconnects by itself, then reload the page.",
    # Meldungen vom Server (wifi.py, web.py)
    "Verbinde mit {ssid} ...": "Connecting to {ssid} ...",
    "Starte Hotspot ...": "Starting hotspot ...",
    "Suche bekanntes WLAN ...": "Looking for known Wi-Fi ...",
    "Suche WLANs ...": "Searching Wi-Fi ...",
    "Scan fehlgeschlagen: {e}": "Scan failed: {e}",
    "WLAN-Setup nicht installiert (deploy/install-wifi.sh)": "Wi-Fi setup not installed (deploy/install-wifi.sh)",
    "WLAN ist gerade beschaeftigt": "Wi-Fi is busy right now",
    "ungueltige Eingabe": "invalid input",
    "fertig": "done",
    # --- System ---
    "Ausschalten, Neustart, Update": "Power off, restart, update",
    "Zustand sichern und den Pi sauber herunterfahren (statt Stecker ziehen)":
        "Save the state and shut the Pi down cleanly (instead of pulling the plug)",
    "⏻ Ausschalten": "⏻ Power off",
    "Zustand sichern und den Pi neu starten": "Save the state and restart the Pi",
    "Pi neu starten": "Restart Pi",
    "Holt die neueste Fassung von GitHub (git pull) und startet Pynth neu. Braucht Internet am Pi. "
    "Die PIN wird am Pi gesetzt (":
        "Fetches the latest version from GitHub (git pull) and restarts Pynth. Needs internet on the Pi. "
        "The PIN is set on the Pi (",
    "Update holen + neu starten": "Get update + restart",
    "Diagnose": "Diagnostics",
    "Wenn die UI hinterherhinkt: hier sieht man, ob es am Pi oder am Browser liegt. "
    "Alle 2 s neu, nur solange diese Karte offen ist.":
        "If the UI lags: this shows whether it is the Pi or the browser. "
        "Refreshed every 2 s, only while this card is open.",
    "Noch nicht eingerichtet, einmal am Pi ausführen: {cmd}": "Not set up yet, run once on the Pi: {cmd}",
    "kein Git-Checkout": "no git checkout",
    "Neustart-Regel fehlt": "restart rule missing",
    "keine PIN gesetzt": "no PIN set",
    "Noch nicht bereit ({list}). Einmal am Pi ausführen: {cmd}": "Not ready yet ({list}). Run once on the Pi: {cmd}",
    "Pynth startet neu ...": "Pynth is restarting ...",
    "prüfe PIN ...": "checking PIN ...",
    "keine Verbindung": "no connection",
    "Pi antwortet nicht": "Pi does not answer",
    "Pi jetzt ausschalten? Der aktuelle Sound wird vorher gesichert.":
        "Power off the Pi now? The current sound is saved first.",
    "Pi jetzt neu starten? Der aktuelle Sound wird vorher gesichert.":
        "Restart the Pi now? The current sound is saved first.",
    # Diagnose-Zeilen (system.js)
    "Pi: noch keine Messung (2 s warten)": "Pi: no measurement yet (wait 2 s)",
    "Pi:      CPU pynth {cpu}% (max {max}%)": "Pi:      CPU pynth {cpu}% (max {max}%)",
    ", Pi gesamt {total}%": ", Pi total {total}%",
    "Audio:   Last {load}%, Spitze {peak}%, Underruns {u}": "Audio:   load {load}%, peak {peak}%, underruns {u}",
    "Python:  Verzögerung {lag} ms, max {max} ms": "Python:  lag {lag} ms, max {max} ms",
    "  ← Pi zu langsam für die UI": "  ← Pi too slow for the UI",
    "Strom:   nicht messbar": "Power:   not measurable",
    "UNTERSPANNUNG jetzt": "UNDERVOLTAGE now",
    "Unterspannung seit dem Start": "undervoltage since boot",
    "GEDROSSELT jetzt": "THROTTLED now",
    "war gedrosselt": "was throttled",
    "Strom:   {p}": "Power:   {p}",
    "ok": "ok",
    "  ← Netzteil/Powerbank zu schwach (5 V, min. 2,5 A)": "  ← power supply/power bank too weak (5 V, min. 2.5 A)",
    "Hardware: {hw}": "Hardware: {hw}",
    "Offene Browser-Verbindungen: {n}": "Open browser connections: {n}",
    "  ← alte Tabs schließen": "  ← close old tabs",
    "Browser: Ping {ping} ms, Regler-Anfragen {avg} ms (max {max} ms), Hänger {stall} ms":
        "Browser: ping {ping} ms, control requests {avg} ms (max {max} ms), stalls {stall} ms",
    "  ← Browser/Gerät überlastet": "  ← browser/device overloaded",
    # Meldungen vom Server (system.py)
    "Pi fährt herunter. Wenn die grüne LED aus ist (ca. 20 s), kannst du den Stecker ziehen.":
        "Pi is shutting down. When the green LED is off (about 20 s), you can pull the plug.",
    "Pi startet neu. Die Seite lädt von selbst neu, sobald Pynth wieder läuft (ca. 1 Minute).":
        "Pi is restarting. The page reloads by itself as soon as Pynth runs again (about 1 minute).",
    "Nicht eingerichtet. Einmal am Pi ausführen: {cmd}": "Not set up. Run once on the Pi: {cmd}",
    "Läuft schon: {what}": "Already running: {what}",
    "Ausschalten": "Power off",
    "Neustart": "Restart",
    "Fehler {code}": "Error {code}",
    "Keine PIN gesetzt. Einmal am Pi ausführen: {cmd}": "No PIN set. Run once on the Pi: {cmd}",
    "Falsche PIN. Zu viele Fehlversuche, Update für {n} Minuten gesperrt":
        "Wrong PIN. Too many attempts, update locked for {n} minutes",
    "Falsche PIN": "Wrong PIN",
    "Zu viele Fehlversuche, bitte {n} s warten": "Too many attempts, please wait {n} s",
    "Kein Git-Checkout gefunden": "No git checkout found",
    "Neustart nicht eingerichtet. Einmal am Pi ausführen: {cmd}": "Restart not set up. Run once on the Pi: {cmd}",
    "Fehler: {e}": "Error: {e}",
    "Der Pi ist auf Branch „{branch}“, nicht „{main}“. Bitte per SSH wechseln.":
        "The Pi is on branch “{branch}”, not “{main}”. Please switch via SSH.",
    "Hole Änderungen von GitHub ...": "Fetching changes from GitHub ...",
    "Keine Antwort von GitHub (Internet?). Nichts geändert.": "No answer from GitHub (internet?). Nothing changed.",
    "git pull fehlgeschlagen, nichts neu gestartet:": "git pull failed, nothing restarted:",
    "Schon aktuell, kein Neustart nötig.": "Already up to date, no restart needed.",
    "{n} neue Änderung(en):": "{n} new change(s):",
    "Hinweis: {note}": "Note: {note}",
    "Neustart fehlgeschlagen: {e}. Das Update ist geladen, wirkt aber erst nach einem Neustart.":
        "Restart failed: {e}. The update is downloaded but only takes effect after a restart.",
    "unbekannt: {what}": "unknown: {what}",
    "Verbunden mit {ssid}": "Connected to {ssid}",
    "Verbindung mit {ssid} fehlgeschlagen (falsches Passwort oder Netz nicht in Reichweite)":
        "Connecting to {ssid} failed (wrong password or network out of range)",
    "Hotspot laeuft": "Hotspot running",
    "Kein bekanntes WLAN in Reichweite, Hotspot laeuft wieder": "No known Wi-Fi in range, hotspot is back on",
    "WLAN-Liste aktualisiert": "Wi-Fi list updated",
    "Hotspot-Passwort geaendert": "Hotspot password changed",
    "WLAN ist gerade beschaeftigt, bitte nochmal": "Wi-Fi is busy right now, please try again",
    "Dienst-Datei/sudo-Regel geändert: per SSH {cmd} ausführen.": "Service file/sudo rule changed: run {cmd} via SSH.",
    "Installiere Python-Pakete (requirements.txt) ...": "Installing Python packages (requirements.txt) ...",
    "Python-Pakete ließen sich nicht installieren.": "Python packages could not be installed.",
    "pip nach {n} s abgebrochen (Internet?)": "pip stopped after {n} s (internet?)",
    "WLAN-Skript geändert: per SSH {cmd}": "Wi-Fi script changed: via SSH {cmd}",
    "Übersetze den C-Kern ...": "Compiling the C core ...",
    "Teste den neuen Stand ...": "Testing the new version ...",
    "Läuft: Stand {rev} vom {date}": "Running: version {rev} from {date}",
    "Audio-Ausgang": "Audio output",
    "Wohin der Ton geht. „Automatisch“ nimmt eine USB-Soundkarte oder einen DAC, wenn einer da ist, sonst die Kopfhörer-Buchse. Karte erst nach dem Start eingesteckt: „Neu suchen“. Hat die Karte Eingänge (z.B. Drum Machine an der Scarlett), lassen sie sich hier mithören.":
        "Where the sound goes. “Automatic” uses a USB sound card or a DAC if one is present, otherwise the headphone jack. Card plugged in after start: “Search again”. If the card has inputs (e.g. a drum machine on the Scarlett), you can monitor them here.",
    "Audio-Ausgang wählen (wird gemerkt)": "Choose the audio output (remembered)",
    "Soundkarten neu suchen, kurz still": "Search sound cards again, briefly silent",
    "Neu suchen": "Search again",
    "Automatisch ({name})": "Automatic ({name})",
    "Automatisch (Kopfhörer-Buchse)": "Automatic (headphone jack)",
    "Spielt über: {name}, {n} Kanäle": "Playing through: {name}, {n} channels",
    "Audio aus": "Audio off",
    "schalte um ...": "switching ...",
    "Kein Audio-Ausgang geht": "No audio output works",
    "Mithören geht mit dieser Karte nicht": "Monitoring does not work with this card",
    "Eingang {n} mithören": "Monitor input {n}",
    # --- Aufnahme (recorder.py, web/js/rec.js) ---
    "Mehrspur-Aufnahme starten/stoppen: eine WAV-Datei für den Synth und je eine für jeden Eingang der Karte":
        "Start/stop multitrack recording: one WAV file for the synth and one for each input of the card",
    "⏺ Aufnahme": "⏺ Rec tracks",
    "Aufnahme": "Rec tracks",
    "Aufnahmen": "Recordings",
    "Nimmt jede Spur einzeln als WAV auf (24 Bit): den Synth und jeden Eingang der Karte (z.B. Drum Machine an der "
    "Scarlett), egal ob er mitgehört wird. Laden als ZIP pro Sitzung oder einzeln, danach löschen, damit die Karte "
    "frei bleibt.":
        "Records every track as its own WAV file (24 bit): the synth and every input of the card (e.g. a drum "
        "machine on the Scarlett), whether it is monitored or not. Download one ZIP per session or single files, "
        "then delete them to keep the card free.",
    "⏺ Aufnahme starten": "⏺ Start recording",
    "Aufnahme starten": "Start recording",
    "Aufnahme stoppen": "Stop recording",
    "{t}, {n} Spuren": "{t}, {n} tracks",
    "{free} frei (ca. {h} h Aufnahme)": "{free} free (about {h} h of recording)",
    "{s} s fehlen in der Aufnahme (Karte zu langsam)": "{s} s missing in the recording (card too slow)",
    "Noch keine Aufnahmen": "No recordings yet",
    "läuft ...": "recording ...",
    "ZIP laden": "Download ZIP",
    'Aufnahme "{name}" löschen ({size})? Das geht nicht rückgängig.':
        'Delete recording "{name}" ({size})? This cannot be undone.',
    "Karte fast voll, Aufnahme gestoppt": "Card almost full, recording stopped",
    "Aufnahme erreicht 4 GB pro Spur, gestoppt": "Recording reached 4 GB per track, stopped",
    "Aufnahme abgebrochen: {err}": "Recording aborted: {err}",
    "Laufende Aufnahme erst stoppen": "Stop the running recording first",
    "{name} geht nicht, spiele über den Systemstandard": "{name} does not work, playing through the system default",
    "Adresse: {list}": "Address: {list}",
    "Adresse: kein Netz": "Address: no network",
    " (PR #{n})": " (PR #{n})",
    ", nach fehlgeschlagenem Update zurückgesetzt": ", rolled back after a failed update",
    "Der neue Stand startet nicht.": "The new version does not start.",
    "{why} Zurück auf den alten Stand, Pynth läuft weiter wie vorher.":
        "{why} Back to the old version, Pynth keeps running as before.",
    "{why} Zurücksetzen fehlgeschlagen. Per SSH: git reset --hard {old}":
        "{why} Going back failed. Via SSH: git reset --hard {old}",
    "Probelauf nach {n} s abgebrochen": "Test run stopped after {n} s",
    "Ohne Rückweg, falls der neue Stand nach dem Neustart nicht läuft. Einrichten per SSH: {cmd}":
        "No way back if the new version does not run after the restart. Set up via SSH: {cmd}",
    "Update installiert, Pynth läuft (Stand {rev})": "Update installed, Pynth is running (version {rev})",
    "Der neue Stand ({new}) startete nicht. Pynth ist automatisch zurück auf {old}.":
        "The new version ({new}) did not start. Pynth went back to {old} automatically.",
    "Der neue Stand ({new}) startete nicht, Zurücksetzen fehlgeschlagen. Per SSH: git reset --hard {old}":
        "The new version ({new}) did not start, going back failed. Via SSH: git reset --hard {old}",
    "Starte Pynth neu ... die Seite lädt gleich von selbst neu.": "Restarting Pynth ... the page reloads by itself shortly.",
    # Bluetooth-MIDI (btmidi.py, web/js/bt.js)
    "Bluetooth-MIDI": "Bluetooth MIDI",
    "Kabellose Keyboards und Controller (BLE-MIDI, z.B. Akai LPK25 Wireless): am Gerät Pairing starten (beim LPK25 die Taste PAIR), „Geräte suchen“, dann „Verbinden“. Der Pi merkt sich das Gerät und verbindet es wieder, sobald es eingeschaltet ist. Es erscheint dann wie ein USB-Keyboard unter MIDI.":
        "Wireless keyboards and controllers (BLE MIDI, e.g. Akai LPK25 Wireless): start pairing on the device (LPK25: the PAIR button), “Search devices”, then “Connect”. The Pi remembers the device and reconnects it as soon as it is switched on. It then shows up under MIDI like a USB keyboard.",
    "Geräte suchen": "Search devices",
    "kein Bluetooth": "no Bluetooth",
    "Bluetooth ist aus": "Bluetooth is off",
    "verbunden: {names}": "connected: {names}",
    "kein Gerät verbunden": "no device connected",
    "Für kurze Latenz einmal am Pi ausführen: {cmd}": "For low latency, run once on the Pi: {cmd}",
    "Bluetooth einrichten, einmal am Pi ausführen: {cmd}": "Set up Bluetooth, run once on the Pi: {cmd}",
    "verbunden": "connected",
    "gemerkt": "remembered",
    "gefunden": "found",
    "Trennen": "Disconnect",
    "Vergessen": "Forget",
    "„{name}“ vergessen? Es verbindet sich dann nicht mehr von selbst, zum Verbinden neu koppeln.":
        "Forget “{name}”? It will no longer reconnect by itself; pair it again to connect.",
    "noch keine Geräte: am Gerät Pairing starten, dann suchen": "no devices yet: start pairing on the device, then search",
    "Kein Bluetooth am Pi gefunden": "No Bluetooth found on the Pi",
    "Suche Bluetooth-MIDI-Geräte ...": "Searching for Bluetooth MIDI devices ...",
    "Gerät nicht gefunden: am Gerät Pairing starten (z.B. PAIR drücken) und neu suchen":
        "Device not found: start pairing on the device (e.g. press PAIR) and search again",
    "Verbinde mit {name} ...": "Connecting to {name} ...",
    "Trenne {name} ...": "Disconnecting {name} ...",
    "Vergesse {name} ...": "Forgetting {name} ...",
    "{n} Bluetooth-Gerät(e) gefunden": "{n} Bluetooth device(s) found",
    "Verbunden mit {name}": "Connected to {name}",
    "{name} getrennt": "{name} disconnected",
    "{name} vergessen": "{name} forgotten",
    "Bluetooth lässt sich nicht einschalten: {err}": "Cannot switch Bluetooth on: {err}",
    "Verbinden mit {name} fehlgeschlagen: {err}": "Connecting to {name} failed: {err}",
    "{name} (Bluetooth)": "{name} (Bluetooth)",
    "Bluetooth ist gerade beschaeftigt": "Bluetooth is busy right now",
    # Akku (battery.py, oled.py, web/js/system.js)
    "Der Akku ist fast leer.": "The battery is almost empty.",
    "Pi fährt herunter. Der Akku schaltet sich danach selbst ab (ca. 30 s, dann sind alle LEDs aus).":
        "The Pi is shutting down. The battery then switches itself off (about 30 s, then all LEDs are off).",
    "Akku leer": "Battery empty",
    "Akku schwach": "Battery low",
    "Netzteil anstecken": "Plug in charger",
    "lädt": "charging",
    "am Netzteil": "plugged in",
    "Akku: {percent} %": "Battery: {percent} %",
    "Akku fast leer: Netzteil anstecken, sonst fährt der Pi gleich herunter.":
        "Battery almost empty: plug in the charger, otherwise the Pi shuts down shortly.",
}


def js_source() -> str:
    """Inhalt von /js/texts.js: die Tabelle fuer den Browser (vor core.js geladen)."""
    return (f"// Erzeugt aus pynth/i18n.py, nicht von Hand aendern\n"
            f"const TEXTS = {json.dumps({'en': EN}, ensure_ascii=False)};\n"
            f"const LANGS = {json.dumps(list(LANGS))}, DEFAULT_LANG = {json.dumps(DEFAULT_LANG)};\n")
