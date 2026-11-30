# Architektur-Review R2 (Feature-Pause nach Arp, Glide/Mono, Update-Rueckweg, Looper speichern)

- **Commit:** `31ed9e9` (`origin/main` nach PR #103)
- **Datum:** 2026-11-30
- **Vorheriger Report:** [R1](2026-11-28-r1-architecture.md), Commit `a06aa43`
- **Gemessen:** `wc -l`, Funktionslaengen per `ast`, `coverage` ueber `pytest` (186 Tests, 6 s), `git log --stat` seit R1, Querverweise zwischen `web/js/*.js`

## Stand der Findings aus R1

Alle R1-Issues sind geschlossen (#59 bis #76, #31). Der Refactoring-Plan ist umgesetzt: `app.py` als Verdrahtungsort, `events.py`, `voices.py`/`fx.py`, C-Kern Pflicht, Routen-Tabelle in `web.py`, Locks fuer Controller/MIDI, Audio-Thread ohne Locks (`LooperReporter`), Nutzerdaten in `~/pynth-data`, Update mit Probelauf und Rueckweg, sprachneutrale Werte, `index.html` in CSS + 7 JS-Dateien. Uebrig aus R1: MIDI-Learn liegt noch halb in `midi.py` (ARCH-R2-2), `bar_add/bar_remove` stehen in `Engine.looper_cmd` statt im Looper (ARCH-R2-7).

## Zusammenfassung

Der Code ist deutlich wartbarer als bei R1. Ein Feature fasst jetzt typischerweise sein Modul, `i18n.py`, ein JS-Modul und Tests an (Arp, Looper speichern, Hotspot-Passwort, IP-Anzeige), nicht mehr `__main__`/`web.py`/`midi.py`. DSP und Looper sind gut getestet (engine/voices/arp/params 96 %, looper 88 %). Die Schwachstellen haben sich verschoben: (1) der **Startpfad** (`__main__`, `app.run`) ist ungetestet, obwohl der Update-Rueckweg genau von `--render` abhaengt; (2) **`controller.py`** ist mit 514 Zeilen die groesste Datei und teilt sich MIDI-Learn mit `midi.py`; (3) **`core.js`** ruft Looper-, Live- und Controller-Code direkt auf, jede neue Ansicht aendert ihn; (4) Server-Meldungen sind **deutsche Fliesstexte**, die der Browser per Regex zurueckuebersetzt.

## Groessen (Python, Zeilen)

| Datei | R1 | R2 |
|---|---|---|
| `controller.py` | 450 | **514** |
| `i18n.py` | – | 434 (Tabelle) |
| `looper.py` | 357 | 424 |
| `system.py` | 256 | **403** |
| `web.py` | 266 | 394 (davon ~80 Kopfdoku) |
| `engine.py` | 573 | 282 |

Laengste Funktionen: `web.make_handler` 127 (Klasse), `looper.command` 64, `system._do_update` 58, `looper.tick` 56, `engine._render` 55, `midi._handle` 53, `voices.render` 52.

Abdeckung (`coverage`): `__main__` 0 %, `leds` 0 %, `wifi` 48 %, `app` 49 %, `system` 60 %, `midi` 62 %, `web` 70 %, `controller` 76 %, gesamt 73 %.

## Findings

| ID | Schwere | Aufwand | Finding | Empfehlung |
|---|---|---|---|---|
| ARCH-R2-1 | medium | S | **Startpfad nicht in CI.** `__main__` 0 %, `app.run`/`start_audio` ungetestet. `python -m pynth --render` ist der Probelauf des Updates (`system._smoke_test`): bricht er im echten Repo, rollt **jedes** Update zurueck, und CI merkt es nicht (der Test nutzt ein Fake-Paket). JS-Laufzeitfehler findet nur die manuelle Review-Lehre (Playwright). | Ein Test startet `python -m pynth --render tmp.wav` als Subprozess; ein zweiter startet den Server mit `--no-audio --no-midi --port 0`, holt `/api/state` und alle `UI_FILES`. Optional: Chromium (in CI vorhanden) laedt die Seite, Test schlaegt bei Konsolenfehlern fehl; dann kann die erste Review-Lehre weg. |
| ARCH-R2-2 | medium | M | **`controller.py` (514 Z.) macht zu viel, MIDI-Learn auf zwei Module verteilt.** Darin: Laden/Speichern, Learn mit Wizard und Bewegungserkennung, Tasten-Erkennung (momentary/toggle, PC-Abstand), Pickup, Transport, Hinweistexte. Direkt-Belegung (`midi_map.json`, `learn_target`, `_learn`) bleibt in `midi.py` und ruft `controller.learn_direct/forget_input/unassign_param`, umgekehrt `on_learned -> midi.forget_spec`; dafuer braucht es die Lock-Reihenfolge-Regel. | `midimap.py` (Direkt-Belegung + Learn eines Reglers) neben dem Controller, beide ueber `app.py` verbunden; `ButtonPress` (`_is_press`, Toggle-Erkennung) als kleine eigene Klasse. `midi.py` nur noch Nachricht -> Aufruf. Tests: `_handle` mit Fake-Nachrichten (heute 62 %). |
| ARCH-R2-3 | medium | S | **`core.js` kennt die Bereiche.** `refresh(id)` ruft `drawLooper`, `drawLoopSettings`, `refreshLive`, `refreshKnobVals` und hat Sonderfaelle (`id.startsWith('looper.') \|\| id === 'arp.on'`); `build` ruft `buildCtrl`. Zyklen core <-> looper/live/ctrl, alles ueber globale Variablen (`schema`, `values`, `loop`, `ctrl`). Jede neue Ansicht aendert `core.js`. | Kleiner Hook in `core.js`: `onParam(fn)` / `onBuild(fn)`; `looper.js`, `live.js`, `ctrl.js` melden sich an. Kein Build-Schritt noetig. Danach kennt `core.js` keinen Bereich mehr. |
| ARCH-R2-4 | low | S | **Server-Meldungen als deutsche Fliesstexte.** `controller`, `midi`, `system`, `wifi` bauen f-Strings mit eingesetzten Werten; der Browser erkennt sie per Regex aus den `i18n`-Schluesseln (`PATTERNS`, `NESTED` in `core.js`). `test_i18n` prueft nur feste Listen; z.B. fehlen die Update-Hinweise "Dienst-Datei/sudo-Regel geändert ..." und "requirements.txt geändert ...". Ein Komma im Python-Text bricht die Uebersetzung still. | Meldungen als `{"text": "<Schluessel>", "vars": {...}}` senden (Helfer `i18n.msg(key, **vars)`), Browser nimmt `tr(text, vars)`; der Test prueft dann jeden `msg(...)`-Aufruf per `ast`. Der Regex-Rueckweg entfaellt. |
| ARCH-R2-5 | low | S | **`system.py` (403 Z.) sind drei Features:** Ausschalten, Update (PIN, git, Probelauf, Rueckweg, ~200 Z.), Version/IP-Adressen. Der Pfad `/home/pynth/...` steht 24-mal im Repo, davon 6x in `system.py`-Texten und 2x fest in `system.js`/`wifi.js` (`SETUP_CMD`). | `update.py` abspalten (mit PIN), `System` behaelt Ausschalten + Status. Installationsbefehle als Konstanten auf dem Server, der Browser bekommt sie mit dem Status (Regel #74). |
| ARCH-R2-6 | low | S | **Echtzeit, Rest:** der Audio-Callback ruft bei einer Exception `log.exception` auf, also bei einem Dauerfehler ~86 Logzeilen/s mit Handler-Lock im SCHED_FIFO-Thread (gegen die Regel in `CLAUDE.md`). `Looper.saved()` verlaesst sich darauf, dass `events` ausserhalb der Aufnahme nur neu zugewiesen wird; die Invariante steht nur im Docstring, kein Test. | Fehler im Callback zaehlen und den letzten Traceback ablegen, `diag` loggt ihn (Muster `LooperReporter`). Fuer `saved()` ein Test, der waehrend Overdub/Stop/Clear kopiert. |
| ARCH-R2-7 | low | S | **Kleinkram, der beim naechsten Anfassen mit kann:** `web.do_GET` hat drei Kopien von "Bytes mit Header senden"; `_git()` doppelt in `system.py` und `datadir.py`; `Engine.looper_cmd` rechnet `bar_add/bar_remove` selbst (R1-14); "Takt +" steht in `controller.TRANSPORT_LABELS` und `midi.MMC_TEXT`; `deploy/pynth-wifi` (359 Z. Bash, laeuft als root) und die Install-Skripte werden in CI nicht geprueft; in `pynth.service` steht der Kommentar zum Rueckweg ueber der WLAN-Zeile statt ueber `update_guard`, und der Kopf sagt "cp" statt `install-system.sh`. | `_send(body, ctype, cache)` in `web.py`; ein `gitutil.run()`; `bar_add/bar_remove` als Looper-Befehle; `MMC_TEXT` aus `TRANSPORT_LABELS`; CI-Schritt `shellcheck deploy/pynth-wifi deploy/*.sh`. |

Security nur am Rand: nichts Neues. `innerHTML` bekommt Server-Texte (Bank-Namen, Geraetename), aber nur aus eigenen Eingaben hinter dem CSRF-Schutz; SSIDs werden escaped.

## Naechste Schritte

1. **ARCH-R2-1** zuerst (klein, schuetzt das Update und jeden weiteren Schritt).
2. **ARCH-R2-3** und **ARCH-R2-2**: die beiden Stellen, die bei neuen Features am meisten mitwachsen.
3. Rest beim naechsten Anfassen des Moduls; ARCH-R2-4 vor neuen Server-Meldungen.

Issues (Label `review-finding`): ARCH-R2-1 #104, ARCH-R2-2 #105, ARCH-R2-3 #106, ARCH-R2-4 #107, ARCH-R2-5 #108, ARCH-R2-6 #109, ARCH-R2-7 #110.
