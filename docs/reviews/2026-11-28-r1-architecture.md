# Architektur-Review R1 (Feature-Pause nach Looper, Live-Ansicht, System/Update, Analog-Paket)

- **Reviewer:** `architecture-reviewer` (Claude, unabhaengig; hat den Code nicht geschrieben)
- **Commit:** `a06aa43` (`origin/main` nach PR #57)
- **Datum:** 2026-11-28
- **Vorheriger Report:** keiner (erster Durchlauf)
- **Prozess:** uebernommen aus `paul-learning/gifitup` (`docs/reviews/`, `.claude/agents/`), siehe `docs/reviews/README.md`

## Umfang

Alle getrackten Dateien: `pynth/*.py`, `pynth/_kernel.c`, `web/index.html`, `deploy/`, `presets/`, `README.md`, `requirements.txt`. Groessen mit `wc -l`, Funktionslaengen per `ast` (Signatur bis Ende). Repo: 5.866 Zeilen, davon ~3.300 Python, 238 C, 1.014 HTML/JS. Ausserdem gemessen: C-Pfad gegen numpy-Ersatzpfad (gleiche Noten, gleiche Parameter, 80 Bloecke a 512). Nicht im Umfang: Pi-Hardware, echte Latenzmessung, die Untersuchung "Web-UI laggt" (laeuft in einem eigenen Thread; hier nur die Architektur-Seite davon).

## Zusammenfassung

> **Nachtrag 2026-11-28 (Fokus Wartbarkeit, auf Wunsch des Owners):** Die groesste Gefahr fuer die Wartbarkeit ist nicht ein einzelnes Modul, sondern das Muster, wie Features dazukommen: ein Feature wird quer durch 6 bis 9 Dateien verdrahtet, ohne Tests, und `web/index.html` und `engine.py` wachsen mit jedem Feature weiter. Siehe Abschnitt **Wartbarkeit** mit Zielstruktur und Refactoring-Plan in kleinen Schritten, und die neuen Findings ARCH-R1-12 bis ARCH-R1-16.

- **Gut:** klare Modulgrenzen fuer ein Projekt dieser Groesse. `params.py` ist die einzige Quelle fuer Regler-IDs, Bereiche und Umrechnung; Engine, MIDI, Web und Presets benutzen dieselben IDs. Migrationen (`RENAMED`, `DROPPED`) sind zentral. `storage.py` (atomar + fsync + `.bak` + Verlauf) ist fuer einen Pi, der hart ausgeschaltet wird, genau richtig. Der Looper speichert Noten statt Audio und ist (fast) frei von Seiteneffekten.
- **Gut:** Root-Rechte sind eng geschnitten (sudoers mit genauen Befehlen, WLAN-Helfer root-eigen unter `/usr/local/sbin`).
- **Sorge 1: keine Tests, keine CI.** 35 PRs in zwei Tagen auf eine Zustandsmaschine (Looper), Learn-/Takeover-Logik und Datei-Migrationen, ohne ein einziges automatisches Netz (ARCH-R1-1).
- **Sorge 2: Nutzerdaten liegen im Git-Checkout.** Ein gespeichertes Preset kann das Update aus der Web-UI kaputt machen (ARCH-R1-2), und ein kaputtes Update ist ohne SSH nicht mehr zu reparieren (ARCH-R1-3).
- **Sorge 3: das Thread-Modell ist nirgends aufgeschrieben und nicht abgesichert.** MIDI-Callbacks (ein Thread pro Port), HTTP-Threads, Audio-Thread und Hauptschleife aendern dieselben Objekte ohne Lock (ARCH-R1-5, ARCH-R1-6).
- **Sorge 4: zwei DSP-Pfade, die verschieden klingen**, obwohl der Code "gleicher Klang" verspricht (ARCH-R1-4).

## Wartbarkeit

### Wie Features heute dazukommen

`git log --stat` ueber alle 37 Commits ohne Merges: die grossen Features fassen jeweils fast alles an.

| Feature (Commit) | Dateien | davon |
|---|---|---|
| Looper (`6939a7b`, `4c4df39`) | 8 bzw. 9 | `__main__`, `controller`, `engine`, `looper`, `midi`, `web`, `index.html`, README |
| Filter-Huellkurve + Delay-Regler (`1ddd394`) | 14 | `params`, `engine`, `_kernel.c`, `fast`, `presets`, `controller`, `__main__`, 6 Presets |
| Update-Knopf (`58657a0`) | 8 | `system`, `web`, `__main__`, `index.html`, `deploy/`, README |
| Knob-Baenke (`e118c8e`) | 7 | `controller`, `midi`, `web`, `__main__`, `index.html` |

Das ist bei 15 Modulen normal, wird aber teuer, weil drei Stellen jedes Mal mitwachsen, statt nur verdrahtet zu werden:

1. **`__main__.run`, `web.App` und `midi.MidiManager` sind zusammen der Ort, an dem alles verbunden wird.** `__main__` baut Engine, Controller, MIDI und setzt `controller.on_transport` (inklusive Looper-Takt-Logik als lokale Funktion), `MidiManager.__init__` setzt `controller.on_learned`, `web.App.__init__` baut `Wifi` und `System` und deren Callbacks, `Engine.__init__` haengt den Looper per Lambda an `params.broadcast`. Wer ein Feature sucht, muss alle vier kennen (ARCH-R1-12).
2. **Die Eingangsschichten enthalten Feature-Logik.** `midi._on_message` (78 Zeilen) entscheidet MIDI-Learn, Bank-Zuweisung, Hinweistexte, Sustain und Panic; `web.do_POST` (30 Routen in einer if-Kette) enthaelt Preset-Namensregeln und Looper-Befehlslisten. Ein Feature landet so in `midi.py` **und** `web.py` **und** seinem eigenen Modul (ARCH-R1-8).
3. **Die Web-UI ist ein zweites Programm mit eigener Kopie der Regeln** (ARCH-R1-9, ARCH-R1-13).

### Die zwei grossen Dateien

- **`web/index.html`, 1.014 Zeilen:** 231 Zeilen CSS, 140 Zeilen Markup, 626 Zeilen JavaScript in einem `<script>` mit ~38 Funktionen und globalem Zustand (`schema`, `values`, `midi`, `ctrl`, `loop`, `ui`, `liveTiles` ...). Es gibt keine Grenzen zwischen Live-Ansicht, Controller-Einrichtung, Looper, WLAN und System: jede Funktion kann jeden Zustand lesen und schreiben. Jeder neue Bereich verlaengert dieselbe Datei.
- **`pynth/engine.py`, 573 Zeilen, ~30 Felder in `Engine.__init__`, 30 Methoden:** Stimmenverwaltung, Huellkurven (zweimal: Python und C), Oszillatoren (zweimal), Filter (Ladder in C, Biquad in numpy), Analog-Drift, Waerme, Lautstaerke, Delay, Hall, Metronom, Looper-Takt-Aufteilung und Statistik. Jede Klangidee aendert diese Klasse, und durch den numpy-Ersatzpfad meist zweimal (ARCH-R1-4).

### Doppelte Regeln und doppelter Zustand

| Was | Wo doppelt | Risiko |
|---|---|---|
| Umrechnung norm <-> Wert (lin/exp/step) | `params.Param.from_norm/to_norm` und JS `fromNorm/toNorm` ("identisch zu params.py") | Kurve aendern, eine Seite vergessen: Regler zeigt anderen Wert als er klingt |
| Looper-Zeitmodell | `looper.py` (`BEATS_PER_BAR`, `MAX_BARS`, Position) und JS (`BEATS = 4`, `Math.min(32, ...)`, `loopPos()` rechnet die Position selbst hoch) | Takt-/Tempo-Features muessen doppelt gebaut werden |
| Looper-Zustaende und Texte | `looper.STATES` und JS `LOOP_TXT`, `LOOP_SHORT`, `loopRunning()` | neuer Zustand bricht die Anzeige still |
| Transport-Tasten | `controller.TRANSPORT`/`TRANSPORT_LABELS` und JS-Liste in `buildTransport` | |
| Looper-Einstellungen | als Parameter in `ParamStore` (`looper.bpm`, `bars`, `quantize`, `click`), Laufzustand im `Looper`, jede Block-Runde per `tick(...)`-Argumenten abgeglichen; "Takt +/-" laeuft ueber eine Funktion in `__main__` | drei Orte fuer ein Feature |
| SSE-Vertrag | ~15 Event-Namen (`param`, `values`, `schema`, `controller`, `looper`, `midi`, `midiraw`, `wifi`, `system`, `update` ...) als lose Strings in Python und JS, Datenform pro Modul in eigenen `info()`-Dicts | kein Ort, an dem der Vertrag steht |
| Auswahlwerte als deutsche UI-Texte | `"aus"`, `"an"` als **gespeicherte Werte** (`looper.quantize`, `looper.click`), Vergleiche `== "an"` in `engine.py` | kollidiert mit #40 (Englisch): Uebersetzen aendert gespeicherte Daten |

### Zielstruktur

Kein grosser Umbau in Unterpakete: bei 15 Modulen reicht ein flaches Paket. Ziel ist, dass ein Feature **ein eigenes Modul plus Verdrahtung an genau einer Stelle** braucht.

```
pynth/
  app.py           NEU  einziger Ort, an dem Objekte gebaut und verbunden werden (Composition Root)
  __main__.py           nur noch Kommandozeile -> app.run() / bench / render
  events.py        NEU  EventBus + Liste aller Event-Namen (der SSE-Vertrag an einer Stelle)
  params.py             nur Regler-Modell (ohne Event-Bus)
  engine.py             duenner Orchestrator: Events -> Stimmen -> Filter -> FX
  voices.py        NEU  Voice, Zuteilung, Huellkurve, Aufruf des C-Kerns
  fx.py            NEU  Waerme, Lautstaerke, Delay, Hall, Metronom
  looper.py, dsp.py, fast.py, _kernel.c   (numpy-Ersatzpfad entfaellt)
  midi.py               nur MIDI-Nachricht -> Aufruf (kein Learn, keine Texte)
  controller.py         Baenke, Pads, Learn (inkl. MIDI-Learn aus midi.py)
  web.py                Routen-Tabelle {pfad: handler}, Handler je 1-3 Zeilen
  presets.py, storage.py, wifi.py, system.py, leds.py
web/
  index.html            nur Markup
  app.css          NEU
  js/api.js        NEU  post(), SSE-Anschluss, Event-Namen
  js/params.js     NEU  Werte-Store, Umrechnung (oder vom Server geliefert)
  js/controls.js, js/live.js, js/looper.js, js/ctrl.js, js/system.js   NEU je ein Bereich
```

Dazu drei Regeln fuer `CLAUDE.md`:

1. **Neue Features verdrahten nur in `app.py`.** Kein Feature-Code in `__main__`, `midi.py` oder `web.py` ausser einer Zeile Aufruf.
2. **Die Regeln stehen auf dem Server.** Der Browser bekommt Grenzen, Texte und abgeleitete Werte (Looper-Position mit Zeitstempel, Transport-Namen, `beats`, `max_bars`) ueber `/api/state` und Events, statt sie selbst zu kennen.
3. **Gespeicherte Werte sind sprachneutral** (`off`/`on`, `1/4`), die Anzeige uebersetzt.

### Refactoring-Plan in kleinen Schritten

Jeder Schritt ist ein eigener PR, aendert kein Verhalten (ausser wo genannt) und ist einzeln mergebar. Reihenfolge so, dass jeder Schritt den naechsten billiger macht.

| # | Schritt | Groesse | Issue |
|---|---|---|---|
| 0 | **Sicherheitsnetz:** `pytest` + CI; Charakterisierungstests fuer Looper, Controller-Learn, Presets, und ein "Golden"-Render (fester Zufalls-Seed, Pruefsumme/RMS des Demo-Renders), damit alle weiteren Schritte beweisbar nichts am Klang aendern | M | #61 |
| 1 | **numpy-Ersatzpfad und `svf_lowpass` entfernen**, C-Kern Pflicht. `engine.py` verliert ~120 Zeilen und jede DSP-Aenderung wird nur noch einmal gebaut | S | #64 |
| 2 | **`events.py`:** EventBus aus `ParamStore` herausziehen, alle Event-Namen als Konstanten, volle Queues trennen den Client | S | #66 |
| 3 | **`app.py` als einziger Verdrahtungsort:** aus `__main__.run`, `web.App.__init__` und `MidiManager.__init__` herausziehen; `web.App` bekommt fertige Objekte | M | #71 |
| 4 | **Eingangsschichten duenn:** Routen-Tabelle in `web.py`; MIDI-Learn aus `midi._on_message` nach `controller.py`; Locks fuer Controller/MIDI-Map gleich mit (ARCH-R1-5) | M | #72, #63 |
| 5 | **`engine.py` aufteilen** in `voices.py` + `fx.py`, Engine nur noch Ablauf | M | #73 |
| 6 | **`index.html` aufteilen:** CSS nach `app.css`, JS als ES-Module pro Bereich (kein Build-Schritt; `web.py` liefert `web/js/*.js` aus einer festen Liste). Erst nach dem Lag-Thread | M | #74 |
| 7 | **Doppelte Regeln abbauen:** Looper-Konstanten, Transport-Namen und Position mit Zeitstempel vom Server; JS-Umrechnung bleibt, aber ein Test vergleicht sie mit `params.py` (gleiche Wertetabelle) | S | #74 |
| 8 | **Sprachneutrale Auswahlwerte** mit Migration alter Werte (`aus` -> `off`), vor #40 | S | #75 |

Danach naechste Feature-Pause: `architecture-reviewer` misst, ob ein Feature wirklich nur noch sein Modul + `app.py` + ein JS-Modul anfasst.

## Hotspots

### 10 groesste Dateien (Zeilen)

| Datei | Zeilen |
|---|---|
| `web/index.html` | 1014 |
| `pynth/engine.py` | 573 |
| `pynth/controller.py` | 450 |
| `README.md` | 382 |
| `pynth/looper.py` | 357 |
| `pynth/__main__.py` | 326 |
| `deploy/pynth-wifi` | 281 |
| `pynth/web.py` | 266 |
| `pynth/system.py` | 256 |
| `pynth/midi.py` | 252 |

### 10 laengste Funktionen (Python)

| Funktion | Zeilen |
|---|---|
| `web.make_handler` (Klasse `Handler` darin) | 166 |
| `__main__.run` | 115 |
| `web.Handler.do_POST` (if-Kette, 30 Routen) | 97 |
| `midi.MidiManager._on_message` | 78 |
| `engine.Engine._render` | 74 |
| `looper.Looper.command` | 63 |
| `looper.Looper.tick` | 56 |
| `system.System._do_update` | 50 |
| `engine.Engine._render_voices_c` | 43 |
| `engine.Engine._apply` | 35 |

Keine Linter, also auch keine abgeschalteten Grenzen. `web/index.html`: ~38 Funktionen in einem `<script>`, globaler Zustand.

## Findings

| ID | Schwere | Bereich | Finding | Empfehlung |
|---|---|---|---|---|
| ARCH-R1-1 | high | Testbarkeit / CI | **Keine Tests, keine CI.** `looper.py` (6 Zustaende x 5 Befehle, Quantisierung, Takt-Aenderung, Pedal, Vorzaehler), `controller.py` (Learn, Pickup, Toggle-/Momentary-Erkennung), `presets.flatten` (drei Altformate) und `storage.load_json` (Fallback auf `.bak`) sind reine Logik ohne Hardware und waeren billig zu testen. Ohne Netz faellt jeder Fehler erst beim Spielen auf, und jeder neue Feature-PR kann alte Looper-Faelle still brechen. | `pytest` + GitHub Action (Ubuntu, `gcc` vorhanden): (1) Looper-Szenarien als Tabellentests, (2) Preset-Roundtrip `nest`/`flatten` + Altformate, (3) Engine-Smoke: `--render` mit C-Kern, Pegel endlich und < 1, (4) `load_json` mit kaputter Datei. Ab dann: jeder Feature-PR bringt Tests mit. Mit dem Looper anfangen. |
| ARCH-R1-2 | high | Daten / Deploy | **Nutzerdaten im Git-Checkout.** `--data` ist standardmaessig das Repo (`ROOT`). Eigene Presets landen in `presets/`, wo die 6 Start-Presets getrackt sind. Speichern unter dem Namen "Warm Pad" ueberschreibt `presets/warm_pad.json` (`PresetStore._find` matcht den Namen), Loeschen loescht eine getrackte Datei. Sobald `main` eine dieser Dateien aendert, scheitert `git pull --ff-only` im Update-Knopf ("local changes would be overwritten"). `state.json`, `controller.json`, `pin.json`, `backups/` liegen ebenfalls im Checkout (nur per `.gitignore` geschuetzt). | Eigener Datenordner ausserhalb des Repos (z.B. `/home/pynth/pynth-data`, `--data` Default dorthin, einmalige Migration). Start-Presets nur lesend aus dem Repo, eigene Presets im Datenordner; gleicher Name = eigene Kopie. |
| ARCH-R1-3 | medium | Betrieb / Update | **Update ohne Sicherheitsnetz.** `_do_update` macht `git pull`, uebersetzt den C-Kern (Fehler werden ignoriert), startet neu. Startet der neue Stand nicht (Import-Fehler, Syntaxfehler, Abhaengigkeit fehlt), laeuft `Restart=on-failure` im Kreis, die Web-UI ist weg und nur SSH hilft. Es gibt kein Zurueck auf den alten Commit. | Vor dem Neustart im neuen Stand einen Rauchtest laufen lassen (`python -m pynth --render /tmp/check.wav` mit Timeout); scheitert er: `git reset --hard <alt>` und Meldung in der UI. Optional: beim Start "letzter guter Commit" merken und nach 3 Fehlstarts automatisch zurueck. |
| ARCH-R1-4 | medium | DSP / Einfachheit | **Zwei Render-Pfade, die verschieden klingen.** Ohne C-Kern nimmt die Engine einen Biquad statt des Ladder-Filters, ohne Drive-Kennlinie, und ohne das Gleiten der Analog-Drift. Gemessen bei gleichem Input (3 Noten, 80 Bloecke): RMS 0,085 (C) vs. 0,087 (numpy), groesste Abweichung pro Sample 0,22 bzw. 0,30 bei `fx.analog` 0,5. `_kernel.c` sagt im Kopf "gleicher Klang, nur langsamer". Ausserdem: `svf_lowpass` in C ist toter Code (nur in `fast.py` registriert), und `EXP_K`, `ATK_RC`, `NVP`, `WAVE_ID` sind in C und Python doppelt ("muss passen"), ungeprueft. Jedes neue Feature muss zweimal gebaut werden. | C-Kern verpflichtend machen (`gcc` gehoert zu Pi OS; ohne Compiler laut abbrechen statt still anders zu klingen) und den numpy-Ersatzpfad streichen, oder ihn ausdruecklich als "Notbetrieb, klingt anders" fuehren. `svf_lowpass` entfernen. Konstanten per Test vergleichen (C-Funktion `kernel_consts()` oder Parsen von `_kernel.c` im Test). |
| ARCH-R1-5 | medium | Nebenlaeufigkeit | **Gemeinsamer Zustand ohne Lock.** `Controller` und `MidiManager` werden aus rtmidi-Callbacks (ein Thread pro MIDI-Port) und aus HTTP-Threads gleichzeitig geaendert (`learn_slot`, `config[...]`, `mapping`). `save_json` schreibt immer nach `<datei>.tmp`: zwei Threads, die gleichzeitig `controller.json` speichern (MIDI-Learn + Web-Zuweisung) oder `state.json` (Hauptschleife alle 5 s + `before_shutdown` aus dem Web-Thread), schreiben in dieselbe tmp-Datei; `os.replace` kann dann eine gemischte Datei einsetzen oder mit `FileNotFoundError` scheitern. | Ein `threading.Lock` pro Store (`Controller`, `MidiManager`, `save_state`) um Aendern + Speichern; `save_json` mit eindeutigem tmp-Namen (`tempfile.mkstemp(dir=...)`). Kurzes Kapitel "Threads" in README/CLAUDE.md: welcher Thread besitzt was. |
| ARCH-R1-6 | medium | Echtzeit | **Der Audio-Thread erledigt Nicht-DSP-Arbeit.** `Looper._set` ruft im Audio-Callback `params.broadcast` auf: `threading.Lock` (den auch HTTP-Threads bei subscribe/unsubscribe halten) plus `Queue.put_nowait` pro SSE-Client, jeweils mit eigener Condition. `Engine._alloc`/`_level` legen pro Stimme numpy-Arrays fuer einen einzigen Wert an. Bei SCHED_FIFO + GIL ist jedes Lock, das ein HTTP-Thread haelt, eine moegliche Wartezeit im Callback. Abgrenzung: die Lag-Untersuchung der Web-UI laeuft separat; hier geht es nur um die Audio-Seite. | Audio-Thread schreibt nur noch einen Zustand (z.B. `looper.version += 1`), ein normaler Thread (die bestehende Hauptschleife oder ein 20-Hz-Ticker) sendet die SSE-Events. `_level` skalar rechnen (eine Formel, kein Array). |
| ARCH-R1-7 | medium | Kopplung | **`ParamStore` ist zugleich Event-Bus fuer alles.** Looper, WLAN, System, MIDI-Monitor und Controller senden ueber `params.broadcast`. Laeuft die SSE-Queue eines Clients voll (500), werden Events still verworfen; der Browser zeigt dann dauerhaft falsche Werte, ohne es zu merken. | Eigenen kleinen `EventBus` (Datei `events.py`) herausziehen. Bei voller Queue den Client trennen (Browser laedt beim Wiederverbinden neu, das ist schon eingebaut: `es.onopen`). |
| ARCH-R1-8 | medium | Code-Struktur / Eingangsschichten | `web.do_POST` ist eine if-Kette ueber 30 Routen (97 Zeilen), `__main__.run` 115 Zeilen, `midi._on_message` 78 Zeilen mit MIDI-Learn-Logik mittendrin, `engine.py` 573 Zeilen mit Stimmen, Filter, Effekten und Metronom. Feature-Logik in den Eingangsschichten: jedes Feature landet in `midi.py` und `web.py` mit. (Nachtrag: von low auf medium, siehe Abschnitt Wartbarkeit.) | Plan-Schritte 4 und 5: Routen-Tabelle in `web.py`, MIDI-Learn nach `controller.py`, `engine.py` in `voices.py` + `fx.py`. |
| ARCH-R1-9 | medium | Web-UI | `web/index.html` hat 1.014 Zeilen in einer Datei, globalen Zustand, und baut bei jedem `controller`-Event die ganze Bank- und Live-Ansicht neu (`buildCtrl`). Kein Bereich ist vom anderen getrennt; jede neue Karte verlaengert dieselbe Datei. Fuer den Lag siehe den separaten Thread. (Nachtrag: von low auf medium.) | Plan-Schritte 6 und 7: CSS + ES-Module pro Bereich, kein Build noetig. Erst nach Abschluss der Lag-Untersuchung. |
| ARCH-R1-10 | low | Doku / Abhaengigkeiten | Doku-Drift: `engine.py` Kopf "z.B. 8192 Samples" (Default ist 512), README Zeile 3 "numpy/scipy" (scipy nur noch im Ersatzpfad), `_kernel.c` "gleicher Klang". `requirements.txt` ohne Versionen, scipy weiter Pflicht. Kein `CLAUDE.md`: jede neue Claude-Sitzung muss Thread-Modell, Datenablage und Regeln neu herleiten. | Versionen pinnen (oder `requirements.lock`), scipy optional. `CLAUDE.md` mit Architektur-Regeln, Thread-Modell und Review-Prozess (in diesem PR angelegt, Regeln dort wachsen mit den Findings). |
| ARCH-R1-12 | medium | Kopplung / Verdrahtung | **Kein einzelner Ort, an dem die Anwendung zusammengebaut wird.** `__main__.run` (115 Zeilen) baut Engine, Controller, MIDI und Web und enthaelt die Looper-Takt-Logik als lokale Funktion `transport`; `MidiManager.__init__` setzt `controller.on_learned`; `web.App.__init__` baut `Wifi` und `System` samt Callbacks; `Engine.__init__` haengt den Looper per Lambda an `params.broadcast`. Wer ein Feature nachvollziehen will, muss alle vier Stellen kennen. | Plan-Schritt 3: `app.py` als Composition Root; `__main__` nur noch Kommandozeile; Module bekommen ihre Abhaengigkeiten uebergeben statt sie zu bauen. |
| ARCH-R1-13 | medium | Doppelte Regeln (UI <-> Server) | **Die Web-UI kennt Regeln des Servers selbst:** Norm-Umrechnung ("identisch zu params.py"), Looper-Zeitmodell (`BEATS = 4`, max. 32 Takte, eigene Positionsrechnung `loopPos()`), Looper-Zustaende und Transport-Namen. Tabelle im Abschnitt Wartbarkeit. | Plan-Schritt 7: Konstanten und abgeleitete Werte vom Server liefern; fuer die Umrechnung ein Test mit gemeinsamer Wertetabelle. |
| ARCH-R1-14 | medium | Zustandsmodell | **Looper-Zustand an drei Orten:** Einstellungen als Parameter in `ParamStore`, Laufzustand in `Looper`, Abgleich jede Block-Runde ueber `tick(bpm, bars, quantize, click)`, "Takt +/-" in `__main__`. Ein Looper-Feature fasst dadurch `params`, `looper`, `engine`, `__main__`, `controller` und JS an. | Mit Schritt 3: Looper liest seine Einstellungen selbst (ein `LooperSettings`-Blick auf `ParamStore`), `bar_add/bar_remove` als Looper-Befehle statt Funktion in `__main__`. |
| ARCH-R1-15 | low | Daten / i18n | **Gespeicherte Auswahlwerte sind deutsche UI-Texte** (`"aus"`, `"an"` fuer `looper.quantize`/`looper.click`), `engine.py` vergleicht `== "an"`. #40 (Englisch) muesste gespeicherte Daten umbenennen. | Plan-Schritt 8: Werte `off`/`on`, Migration ueber `RENAMED`-artige Wert-Tabelle beim Laden, Anzeige-Texte getrennt. |
| ARCH-R1-16 | low | Vertrag UI <-> Server | ~15 SSE-Event-Namen und ihre Datenformen sind lose Strings und handgebaute `info()`-Dicts in jedem Modul; kein Ort beschreibt den Vertrag. | Plan-Schritt 2: `events.py` mit allen Namen; kurze Tabelle "Event -> Daten" im Modulkopf. |
| ARCH-R1-11 | low | Daten | `presets._slug`: "Pad!" und "Pad?" werden beide `pad.json`, das zweite Speichern ueberschreibt das erste Preset still. Loeschen ohne Rueckfrage. | Gehoert zu #31 (Presets umbenennen / Ueberschreiben bestaetigen): dort als Checkliste ergaenzen. |

Keine Prompt-Injection-Versuche in Code, Kommentaren oder Doku gefunden.

## Vorgeschlagene Entscheidungen (statt ADRs)

pynth hat keine ADRs; fuer ein Hobby-Projekt reicht ein Abschnitt "Entscheidungen" in `CLAUDE.md`. Zu entscheiden:

1. **Datenordner** ausserhalb des Repos (ARCH-R1-2).
2. **C-Kern Pflicht oder nicht** (ARCH-R1-4).
3. **Thread-Regel:** "Der Audio-Thread nimmt keine Locks und sendet nichts" (ARCH-R1-6).

## Modul-Diagramm (tatsaechlicher Code bei `a06aa43`)

```mermaid
graph TD
    main["__main__.py<br/>(Start, Hauptschleife, Audio-Callback)"] --> engine
    main --> midi
    main --> web
    main --> controller
    main --> presets
    main --> leds
    midi["midi.py<br/>(rtmidi-Threads, MIDI-Learn)"] --> controller["controller.py<br/>(Baenke, Pads, Learn)"]
    midi --> engine
    web["web.py<br/>(HTTP-Threads, SSE)"] --> engine
    web --> wifi["wifi.py"] -. sudo .-> helper["/usr/local/sbin/pynth-wifi (root)"]
    web --> system["system.py<br/>(Ausschalten, Update)"] -. sudo .-> systemctl
    engine["engine.py<br/>(Audio-Thread)"] --> looper["looper.py"]
    engine --> dsp["dsp.py"] --> fast["fast.py (ctypes)"] --> kernel["_kernel.c"]
    engine --> fast
    params["params.py<br/>ParamStore = Werte + Event-Bus"]
    engine --> params
    midi --> params
    controller --> params
    web --> params
    looper -. "notify im Audio-Thread (ARCH-R1-6)" .-> params
    presets["presets.py"] --> storage["storage.py"]
    controller --> storage
    midi --> storage
    presets -. "schreibt ins Repo (ARCH-R1-2)" .-> repo[("Git-Checkout")]
```

## Tracking

Jedes umsetzbare Finding hat ein Issue mit Label `review-finding` (Links unten). ARCH-R1-11 steht in #31 statt in einem eigenen Issue.

**Vorgeschlagene Reihenfolge** (Nachtrag: Wartbarkeit vorne, auf Wunsch des Owners):

1. SEC-R1-1 (#59) und ARCH-R1-2 (#60): klein und dringend, laufen schon als PRs
2. Refactoring-Plan Schritt 0 bis 8 (Abschnitt Wartbarkeit), in dieser Reihenfolge; Uebersicht in #76
3. ARCH-R1-3 (Update mit Rauchtest), ARCH-R1-6, SEC-R1-2 dazwischen, wenn passend
4. Rest beim naechsten Anfassen

Issue-Links: Refactoring-Plan #76 (Schritte #71 bis #75). ARCH-R1-1 #61, ARCH-R1-2 #60, ARCH-R1-3 #62, ARCH-R1-4 #64, ARCH-R1-5 #63, ARCH-R1-6 #65, ARCH-R1-7 #66, ARCH-R1-8 in #72/#73, ARCH-R1-9 in #74, ARCH-R1-10 in #68, ARCH-R1-12 und -14 in #71, ARCH-R1-13 und -16 in #74/#66, ARCH-R1-15 in #75, ARCH-R1-11 in #31. Security: SEC-R1-1 #59, SEC-R1-2 #67, SEC-R1-3 bis -5 zusammen in #69.

Abweichung von gifitup: die low-Findings stehen gesammelt als Checkliste in einem Issue je Report statt einzeln, damit das Backlog nicht mit Kleinkram vollaeuft.
