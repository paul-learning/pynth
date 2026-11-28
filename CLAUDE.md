# pynth: Hinweise fuer Claude-Sitzungen

Sprache im Repo: Deutsch (Commits, Kommentare, UI, Doku).

## Architektur in einem Absatz
`params.py` ist die einzige Quelle fuer Regler (ID, Bereich, Kurve). Audio: `engine.py` (Audio-Thread) -> `looper.py`, `dsp.py`, `fast.py` + `_kernel.c` (per ctypes). Eingang: `midi.py` (rtmidi-Threads) -> `controller.py`. UI und System: `web.py` (HTTP-Threads, SSE), `events.py` (Event-Bus, alle Event-Namen), `wifi.py`, `system.py` (sudo). Daten: `storage.py` (atomar), `presets.py`. Verdrahtung, Start und Hauptschleife: `app.py`; `__main__.py` ist nur Kommandozeile.

## Regeln
- Audio-Thread: keine Locks, kein I/O, keine Logs, keine Broadcasts (Ziel, siehe ARCH-R1-6).
- Zustand, den MIDI- und HTTP-Threads teilen, braucht ein Lock (Ziel, siehe ARCH-R1-5).
- Dateien nur ueber `storage.save_json` schreiben.
- Neue oder umbenannte Parameter: `params.py` (+ `RENAMED`/`DROPPED`).
- Konstanten in `_kernel.c` und Python muessen gleich sein.
- Neues Verhalten bekommt einen Test in `tests/` (`python -m pytest -q`, laeuft auch in CI). Klang absichtlich geaendert: `PYNTH_UPDATE_GOLDEN=1 python -m pytest tests/test_engine.py` und im PR sagen, warum.
- Neue Features verdrahten nur in `app.py` (#71); kein Feature-Code in `__main__`, `midi.py`, `web.py` ausser einem Aufruf.
- Regeln stehen auf dem Server: der Browser bekommt Grenzen, Texte und abgeleitete Werte, statt sie selbst zu kennen (#74).
- Gespeicherte Werte sind sprachneutral (`off`/`on`), die Anzeige uebersetzt (#75).
- Refactoring-Plan und Zielstruktur: `docs/reviews/2026-11-28-r1-architecture.md`, Abschnitt Wartbarkeit (#76).

## Vor jedem PR: kurzer Selbst-Check
Leichtgewichtig, ein Durchgang ueber den eigenen Diff (`git diff origin/main...`), kein Agent, keine Extra-Runden.
1. Sanity: tut der Diff, was der PR sagt, und nichts sonst? Toter Code, vergessene Debug-Ausgaben, Regeln oben verletzt?
2. Test: deckt ein CI-Test die Aenderung ab? Wenn ein kleiner, stabiler Test einen echten Fehler fangen wuerde, dazuschreiben; sonst bewusst weglassen.
3. Im PR-Text unter **Selbst-Check** ein bis zwei Zeilen: was aufgefallen ist und ob ein Test dazukam (und warum ja/nein).
Faellt dabei eine neue Fehlerart auf, eine Zeile unter Review-Lehren.

## Wartbarkeits-Check
Ab und zu (etwa alle 20 bis 30 Feature-PRs) `.claude/agents/architecture-reviewer.md` laufen lassen, siehe `docs/reviews/README.md`. Ergaenzt den kurzen Selbst-Check oben, ersetzt ihn nicht.

## Review-Lehren
Eine Zeile pro wiederkehrender Fehlerart, max. 50 Zeilen.
- (noch leer)
