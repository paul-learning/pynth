# pynth: Hinweise fuer Claude-Sitzungen

Sprache im Repo: Deutsch (Commits, Kommentare, UI, Doku).

## Architektur in einem Absatz
`params.py` ist die einzige Quelle fuer Regler (ID, Bereich, Kurve). Audio: `engine.py` (Audio-Thread) -> `looper.py`, `dsp.py`, `fast.py` + `_kernel.c` (per ctypes). Eingang: `midi.py` (rtmidi-Threads) -> `controller.py`. UI und System: `web.py` (HTTP-Threads, SSE), `wifi.py`, `system.py` (sudo). Daten: `storage.py` (atomar), `presets.py`. Start und Hauptschleife: `__main__.py`.

## Regeln
- Audio-Thread: keine Locks, kein I/O, keine Logs, keine Broadcasts (Ziel, siehe ARCH-R1-6).
- Zustand, den MIDI- und HTTP-Threads teilen, braucht ein Lock (Ziel, siehe ARCH-R1-5).
- Dateien nur ueber `storage.save_json` schreiben.
- Neue oder umbenannte Parameter: `params.py` (+ `RENAMED`/`DROPPED`).
- Konstanten in `_kernel.c` und Python muessen gleich sein.
- Neues Verhalten bekommt einen Test (sobald `tests/` existiert, ARCH-R1-1).
- Neue Features verdrahten nur an einer Stelle (Ziel `app.py`, #71); kein Feature-Code in `__main__`, `midi.py`, `web.py` ausser einem Aufruf.
- Regeln stehen auf dem Server: der Browser bekommt Grenzen, Texte und abgeleitete Werte, statt sie selbst zu kennen (#74).
- Gespeicherte Werte sind sprachneutral (`off`/`on`), die Anzeige uebersetzt (#75).
- Refactoring-Plan und Zielstruktur: `docs/reviews/2026-11-28-r1-architecture.md`, Abschnitt Wartbarkeit (#76).

## Review-Prozess
Siehe `docs/reviews/README.md` und `.claude/agents/`. Pro PR `code-reviewer`; bei `web.py`, `system.py`, `wifi.py`, `deploy/`, Rechten zusaetzlich `security-reviewer`. Feature-Pause nach ~10 bis 15 Feature-PRs: `architecture-reviewer` + `security-reviewer` ueber alles.

## Review-Lehren
Eine Zeile pro wiederkehrender Fehlerart, max. 50 Zeilen.
- (noch leer)
