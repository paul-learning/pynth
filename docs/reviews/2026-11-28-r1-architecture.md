# Architektur-Review R1 (Feature-Pause nach Looper, Live-Ansicht, System/Update, Analog-Paket)

- **Reviewer:** `architecture-reviewer` (Claude, unabhaengig; hat den Code nicht geschrieben)
- **Commit:** `a06aa43` (`origin/main` nach PR #57)
- **Datum:** 2026-11-28
- **Vorheriger Report:** keiner (erster Durchlauf)
- **Prozess:** uebernommen aus `paul-learning/gifitup` (`docs/reviews/`, `.claude/agents/`), siehe `docs/reviews/README.md`

## Umfang

Alle getrackten Dateien: `pynth/*.py`, `pynth/_kernel.c`, `web/index.html`, `deploy/`, `presets/`, `README.md`, `requirements.txt`. Groessen mit `wc -l`, Funktionslaengen per `ast` (Signatur bis Ende). Repo: 5.866 Zeilen, davon ~3.300 Python, 238 C, 1.014 HTML/JS. Ausserdem gemessen: C-Pfad gegen numpy-Ersatzpfad (gleiche Noten, gleiche Parameter, 80 Bloecke a 512). Nicht im Umfang: Pi-Hardware, echte Latenzmessung, die Untersuchung "Web-UI laggt" (laeuft in einem eigenen Thread; hier nur die Architektur-Seite davon).

## Zusammenfassung

- **Gut:** klare Modulgrenzen fuer ein Projekt dieser Groesse. `params.py` ist die einzige Quelle fuer Regler-IDs, Bereiche und Umrechnung; Engine, MIDI, Web und Presets benutzen dieselben IDs. Migrationen (`RENAMED`, `DROPPED`) sind zentral. `storage.py` (atomar + fsync + `.bak` + Verlauf) ist fuer einen Pi, der hart ausgeschaltet wird, genau richtig. Der Looper speichert Noten statt Audio und ist (fast) frei von Seiteneffekten.
- **Gut:** Root-Rechte sind eng geschnitten (sudoers mit genauen Befehlen, WLAN-Helfer root-eigen unter `/usr/local/sbin`).
- **Sorge 1: keine Tests, keine CI.** 35 PRs in zwei Tagen auf eine Zustandsmaschine (Looper), Learn-/Takeover-Logik und Datei-Migrationen, ohne ein einziges automatisches Netz (ARCH-R1-1).
- **Sorge 2: Nutzerdaten liegen im Git-Checkout.** Ein gespeichertes Preset kann das Update aus der Web-UI kaputt machen (ARCH-R1-2), und ein kaputtes Update ist ohne SSH nicht mehr zu reparieren (ARCH-R1-3).
- **Sorge 3: das Thread-Modell ist nirgends aufgeschrieben und nicht abgesichert.** MIDI-Callbacks (ein Thread pro Port), HTTP-Threads, Audio-Thread und Hauptschleife aendern dieselben Objekte ohne Lock (ARCH-R1-5, ARCH-R1-6).
- **Sorge 4: zwei DSP-Pfade, die verschieden klingen**, obwohl der Code "gleicher Klang" verspricht (ARCH-R1-4).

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
| ARCH-R1-8 | low | Code-Struktur | `web.do_POST` ist eine if-Kette ueber 30 Routen (97 Zeilen), `__main__.run` 115 Zeilen, `midi._on_message` 78 Zeilen mit MIDI-Learn-Logik mittendrin, `engine.py` 573 Zeilen mit Stimmen, Filter, Effekten und Metronom. Noch lesbar, waechst aber mit jedem Feature. | Beim naechsten Anfassen: Routen-Tabelle `{pfad: handler}` in `web.py`; MIDI-Learn aus `_on_message` in eine Methode; `engine.py` in `voices.py` + `fx.py` aufteilen. Kein eigener PR noetig. |
| ARCH-R1-9 | low | Web-UI | `web/index.html` hat 1.014 Zeilen in einer Datei, globalen Zustand, und baut bei jedem `controller`-Event die ganze Bank- und Live-Ansicht neu (`buildCtrl`). Fuer den Lag siehe den separaten Thread. | In ES-Module aufteilen (`<script type="module">`, kein Build noetig): `api.js`, `live.js`, `controller.js`, `system.js`. Erst nach Abschluss der Lag-Untersuchung. |
| ARCH-R1-10 | low | Doku / Abhaengigkeiten | Doku-Drift: `engine.py` Kopf "z.B. 8192 Samples" (Default ist 512), README Zeile 3 "numpy/scipy" (scipy nur noch im Ersatzpfad), `_kernel.c` "gleicher Klang". `requirements.txt` ohne Versionen, scipy weiter Pflicht. Kein `CLAUDE.md`: jede neue Claude-Sitzung muss Thread-Modell, Datenablage und Regeln neu herleiten. | Versionen pinnen (oder `requirements.lock`), scipy optional. `CLAUDE.md` mit Architektur-Regeln, Thread-Modell und Review-Prozess (in diesem PR angelegt, Regeln dort wachsen mit den Findings). |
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

**Vorgeschlagene Reihenfolge** (zusammen mit dem Security-Report):

1. SEC-R1-1 (CSRF, ein kleiner Fix)
2. ARCH-R1-2 (Datenordner, sonst bricht das Update)
3. ARCH-R1-1 (Tests + CI, mit dem Looper anfangen)
4. ARCH-R1-3 (Update mit Rauchtest und Zurueck)
5. ARCH-R1-5 (Locks)
6. ARCH-R1-4, ARCH-R1-6, ARCH-R1-7, SEC-R1-2
7. Rest beim naechsten Anfassen

Issue-Links: ARCH-R1-1 #61, ARCH-R1-2 #60, ARCH-R1-3 #62, ARCH-R1-4 #64, ARCH-R1-5 #63, ARCH-R1-6 #65, ARCH-R1-7 #66, ARCH-R1-8 bis -10 zusammen in #68, ARCH-R1-11 in #31. Security: SEC-R1-1 #59, SEC-R1-2 #67, SEC-R1-3 bis -5 zusammen in #69.

Abweichung von gifitup: die low-Findings stehen gesammelt als Checkliste in einem Issue je Report statt einzeln, damit das Backlog nicht mit Kleinkram vollaeuft.
