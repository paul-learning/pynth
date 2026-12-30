# pynth: Hinweise fuer Claude-Sitzungen

Sprache im Repo: Deutsch (Commits, Kommentare, UI, Doku).

## Architektur in einem Absatz
`params.py` ist die einzige Quelle fuer Regler (ID, Bereich, Kurve). Audio: `engine.py` (Audio-Thread, nur Ablauf pro Block) -> `voices.py` (Stimmen), `fx.py` (Effekte), `looper.py`, `dsp.py`, `fast.py` + `_kernel.c` (per ctypes), `audiodev.py` (Audio-Ausgang per Name, Umschalten), `dacmute.py` (Auto-Mute von PCM512x-DACs aus, per amixer vor dem Oeffnen). Eingang: `midi.py` (rtmidi-Threads, nur Nachricht -> Aufruf) -> `controller.py` (Baenke, Pads, Learn; `ctrlconfig.py`, `buttons.py`) und `midimap.py` (Direkt-Belegung + Learn am Regler), `midiclock.py` (MIDI-Clock fuer den Looper-Sync), `midiports.py` (welche Ports pynth oeffnet, Anzeige, Netzwerk-MIDI ueber rtpmidid), `btmidi.py` (Bluetooth-MIDI: suchen/koppeln ueber BlueZ, busctl/bluetoothctl; der Port selbst ist ein normaler ALSA-Port), `clockout.py` (Pi als Clock-Master: Clock + Start/Stop an MIDI-Ausgaenge, liest `Engine.transport`), `encoders.py` (M5Stack 8-Encoder, je Einheit ein I2C-Bus, eigener Thread; Belegung `LAYOUT` -> `Controller.nudge_param`, Looper, Presets; Preset-Namen eingeben: `nameentry.py`), `gpio.py` (Kippschalter am GPIO waehlen die Encoder-Seite statt des Schalters auf der Einheit; `/dev/gpiochipN` per ioctl, gelesen im Thread `encoders`), `oled.py` (2 SH1106-Displays ueber den Encodern, je ein I2C-Bus, eigener Thread; zeigt `EncoderPoller.view()`; Startbild beim Booten: `splash.py` als eigener Dienst, pynth beendet es per `splash.stop()`), `battery.py` (Akku PiSugar 3 an I2C-Bus 1: Ladestand, Herunterfahren bei leerem Akku; den Strom trennt danach `deploy/pynth-poweroff.sh`), `recorder.py` (Mehrspur-Aufnahme: Ringpuffer im Callback, WAV pro Spur). UI und System: `web.py` (HTTP-Threads, SSE; liefert `web/index.html`, `web/app.css`, `web/js/*.js`), `events.py` (Event-Bus, alle Event-Namen), `i18n.py` (englische Texte, als `/js/texts.js`), `wifi.py`, `system.py` (Ausschalten, sudo), `update.py` (Update mit PIN, Probelauf, Rueckweg). Daten: `storage.py` (atomar), `presets.py`. Verdrahtung, Start und Hauptschleife: `app.py`; `__main__.py` ist nur Kommandozeile.

## Regeln
- Audio-Thread: keine Locks, kein I/O, keine Logs, keine Broadcasts (#65). Melden heisst: Zustand ablegen, ein normaler Thread sendet (Beispiel `LooperReporter`).
- Zustand, den MIDI- und HTTP-Threads teilen, braucht ein Lock (siehe Threads).
- Dateien nur ueber `storage.save_json` schreiben.
- Neue oder umbenannte Parameter: `params.py` (+ `RENAMED`/`DROPPED`).
- Konstanten in `_kernel.c` und Python muessen gleich sein.
- Neues Verhalten bekommt einen Test in `tests/` (`python -m pytest -q`, laeuft auch in CI). Klang absichtlich geaendert: `PYNTH_UPDATE_GOLDEN=1 python -m pytest tests/test_engine.py` und im PR sagen, warum.
- Neue Features verdrahten nur in `app.py` (#71); kein Feature-Code in `__main__`, `midi.py`, `web.py` ausser einem Aufruf.
- Regeln stehen auf dem Server: der Browser bekommt Grenzen, Texte und abgeleitete Werte, statt sie selbst zu kennen (#74).
- Gespeicherte Werte sind sprachneutral (`off`/`on`), die Anzeige uebersetzt (#75).
- UI-Texte sind deutsch im Code; im JS ueber `tr('...')`, Englisch in `pynth/i18n.py` (#40). `tests/test_i18n.py` meldet fehlende Eintraege.
- Refactoring-Plan und Zielstruktur: `docs/reviews/2026-11-28-r1-architecture.md`, Abschnitt Wartbarkeit (#76).

## Threads
- Audio-Callback (sounddevice): `Engine.render`, liest Werte nur als Schnappschuss, Events kommen ueber `engine.events` (Queue).
- rtmidi, ein Thread pro Port: `MidiManager._on_message` -> `Controller` / `MidiMap` / `MidiClock` (legt nur `snap` ab, der Audio-Thread liest `now()`). `midi-scan`: Ports alle 3 s.
- HTTP, ein Thread pro Anfrage (`web.py`), SSE-Verbindungen bleiben offen.
- Hauptschleife (`app.run`): `state.json` alle 5 s. Dazu `diag`, WLAN und Update im Hintergrund.
- `rec-writer` (nur waehrend einer Aufnahme): holt alle 0,1 s den Ring des Audio-Callbacks ab und schreibt WAV; `rec-status` meldet jede Sekunde die Laufzeit.
- `encoders` (nur mit I2C-Bus): fragt die Encoder-Einheit(en) sanft ab (Pausen, bei Fehlern immer laenger warten), ruft den Controller (dessen Lock) und laedt Presets (`params.load_flat`, wie der HTTP-Thread).
- `displays` (nur mit Displays und Encodern): alle 50 ms Encoder-Ansicht + Werte lesen (ohne Lock, Schnappschuesse), zeichnen nur bei Aenderung, `os.write` auf `/dev/i2c-N`.
- `battery` (nur mit I2C-Bus 1): misst alle 5 s, legt `info()` als Ganzes ab (Web/Displays lesen ohne Lock), ruft bei leerem Akku `System.power`.
- `clock-out` (`app.run`): sendet MIDI-Clock, schlaeft bis zum naechsten Tick; `clock-out-scan` oeffnet die Ausgaenge (nur bei Sync = Master). `ClockOut._lock` schuetzt die offenen Ports.
- `bluetooth` (nur waehrend einer Aktion aus der Web-UI): suchen, koppeln, verbinden; `Bluetooth._lock` schuetzt nur `busy`.
- `looper-report` (`app.run`): alle 20 ms `LooperReporter.check()`, sendet Looper-Wechsel an die Web-UI.
- Locks: `AudioOut._lock` (Umschalten des Audio-Ausgangs aus HTTP), `MidiManager._lock` (Nachrichten nacheinander, immer zuerst), `Controller._lock`, `Recorder._lock` (Start/Stopp/Loeschen aus HTTP, vor `AudioOut._lock`), `MidiMap._lock` (haelt es nie, waehrend es den Controller aufruft; darum darf der Controller `forget_spec` aufrufen), `EventBus._lock`. `info()` liefert Kopien, weil das JSON spaeter in einem anderen Thread entsteht.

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
- Web-UI geaendert: `tests/test_start.py` laedt die Seite in CI im Browser und meldet JS-Fehler beim Laden. Was erst nach einem Klick laeuft, sieht er nicht: das einmal selbst durchklicken (Playwright).
- Audio-Thread: eine Exception bricht nur den Block ab (Log, Stille), ein verlorenes Note-Off haengt dann. Neue Noten-Pfade mit einem Engine-Test durchspielen, auch Loslassen/Umschalten mitten in einer Note.
- HTTP/Keep-Alive: `web.py` braucht TCP_NODELAY (`disable_nagle_algorithm`), sonst kommt jede Antwort ~40 ms zu spaet (Nagle + Delayed ACK). Test: `test_keepalive_antwort_ohne_nagle_verzoegerung`.
- sounddevice: Duplex-Stream (`sd.Stream`) liefert `latency` als (Eingang, Ausgang); Fakes in Tests muessen das nachbilden, sonst merkt CI nichts.
- Neue Start-Presets vor `pytest` committen: Tests mit dem echten Repo starten `datadir.prepare`, das verschiebt unversionierte `presets/*.json` in einen Datenordner (sie sind dann weg).
- Audio-Block unter 512 Samples (#122: 256) knackt auf dem Pi: andere Python-Threads halten den GIL bis ~5 ms, das frisst einen 5,8-ms-Block. Kleinere Latenz nur ueber den ALSA-Puffer (`low`), nicht ueber den Block.
- I2C aus Python: `fcntl.ioctl` mit Puffer (z.B. smbus2 `i2c_rdwr`) haelt den GIL fuer den ganzen Bus-Zugriff, bei Timeouts bis 1 s (Web/Audio stehen). `os.read`/`os.write` auf `/dev/i2c-N` nehmen.
- Stimme abschalten: die Huellkurve muss vorher genau 0 sein (nicht nur -60 dB), sonst knackt das Ende leise. Release endet darum per `REL_FLOOR` bei 0.
