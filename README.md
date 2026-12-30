# Pynth – Raspberry-Pi-Synth mit Web-Reglern

Polyphoner Subtraktiv-Synth in Python (numpy + kleiner C-Kern), spielbar per MIDI-Keyboard
(USB oder BLE) und steuerbar über eine kleine Web-App, die der Pi selbst hostet.

## Design auf einen Blick

```
 MIDI-Keyboard ─┐                      ┌──────────── Web-UI (Browser, Handy) ───────────┐
 Knob-Controller┼─► midi.py ──notes──► │  Slider, Presets, MIDI-Learn, Test-Klaviatur   │
 ESP32 BLE  ────┘      │  CC            └───────▲───────────────────────────┬───────────┘
                       ▼                        │ SSE (Live-Updates)        │ POST
                 ParamStore (params.py)  ◄──────┴───────────────────────────┘
                 eine Liste aller Regler, IDs wie "filter.cutoff"
                       │ liest pro Block einen Schnappschuss
                       ▼
 engine.py:  8 Voices × (Osc1 + Osc2 + Noise white/pink) × ADSR × Velocity
             → 4-Pol-Ladder-Tiefpass mit Sättigung (Cutoff, Resonanz, Drive, LFO pro Sample)
             → Master (gerampt) → Delay → Hall → tanh-Limiter → sounddevice/ALSA
```

* **Ein Parametermodell für alles.** Jeder Regler ist genau einmal in `pynth/params.py`
  definiert (Bereich, Kurve lin/exp, Raster, Einheit, Auswahlwerte). Web-UI, MIDI-CC,
  Presets und Engine nutzen dieselbe ID. MIDI-CC 0–127 und Slider arbeiten normalisiert
  0..1, die Umrechnung in Hz/Sekunden passiert nur dort. Neuer Regler = eine Zeile.
* **Engine**: alles vektorisiert, Phasen-Akkumulatoren statt `np.linspace` (Phase läuft
  über Blockgrenzen weiter), PolyBLEP gegen Aliasing bei Saw/Square, ADSR mit
  Bool-Masken, Voice-Stealing (gleiche Note → leiseste ausklingende → älteste),
  neue Noten starten ab aktuellem Pegel (kein Klick), Sustain-Pedal (CC 64).
* **Bereiche in der UI**: Oszillator 1, Oszillator 2, Noise (white/pink), Mix (Lautstärken
  Osc 1, Osc 2, Noise + Master), Hüllkurve, Filter, LFO, Effekte.
* **Feste Werte** (in `engine.py` oben, als Konstanten änderbar): 8 Stimmen,
  Velocity-Empfindlichkeit 0,6.
* **Filter** ist global (paraphon): ein Filter auf die Summe aller Stimmen. Spart auf dem
  Pi viel CPU. **Env Amount** (−1…+1 = ±4 Oktaven) lässt die Amp-Hüllkurve auch den
  Cutoff bewegen. Weil es ein Filter für alle ist, folgt es der höchsten Stimmen-Hüllkurve:
  jeder neue Anschlag öffnet es wieder. Eine eigene Filter-ADSR gibt es bewusst nicht.
* **Analog** (Effekte, Standard 0,5, 0 = rein digital wie früher): jede Stimme ist
  minimal verstimmt (feste Streuung) und driftet langsam (< 1 Hz, wenige Cent),
  Oszillatoren laufen frei (jeder Anschlag trifft eine andere Phase), die Attack steigt
  wie ein Kondensator (RC-Kurve gegen 1,3) und die Summe wird vor Master/Delay/Hall leicht
  asymmetrisch gesättigt (geradzahlige Obertöne, Pegelausgleich, sanfter Höhenabfall).
  Kostet kaum CPU. Presets ohne den Wert bekommen 0,5.
* **Delay**: zwei Regler. „Delay Zeit“ und „Delay“, der Mix und Feedback gemeinsam
  hochdreht (0 = aus, 1 = Mix 0,6 / Feedback 0,85). Alte Presets, `state.json`,
  MIDI-Map und Controller-Bänke mit „Delay Mix“ werden beim Laden übernommen.
  Klingt wie ein Bandecho: jede Wiederholung wird dunkler und leicht gesättigt, und
  Drehen an der Zeit lässt die Tonhöhe ziehen, statt zu knacksen.
* **Hall**: Freeverb-Art, 8 Kammfilter mit Höhendämpfung im Nachhall (wird mit jeder
  Runde dunkler, wie ein echter Raum) und 4 Allpässe für Dichte, ganz im C-Kern.
* **Web-Stack**: nur Python-Standardbibliothek (`http.server` + Server-Sent Events),
  `web/index.html` mit `app.css` und Vanilla-JS in `web/js/` (ohne Build). Nichts zu
  installieren, kaum RAM. Dreht man einen MIDI-Knopf, bewegt sich der Slider im Browser mit.
* **Sprache**: die Web-UI startet auf Englisch, Umschalter DE/EN oben in der Kopfzeile (merkt
  sich der Browser). Gespeicherte Werte sind sprachneutral (`off`/`on`), Presets und
  `state.json` gelten also in beiden Sprachen.
* **Presets**: JSON, verschachtelt nach Gruppe. Start-Presets in `presets/` (Repo), eigene in `~/pynth-data/presets/`. Fehlende Werte → Default.
  Nur der Klang gehört zum Preset: Master-Lautstärke, Stimmenzahl, Transponieren, Arp und Looper
  bleiben beim Laden stehen und werden nicht mitgespeichert (#145).
  Ältere Formate werden beim Laden übersetzt (Mistral-Format und Pynth 0.1, z.B.
  `osc1.level` → `mix.osc1`); auch alte `midi_map.json`-Einträge werden umgeschrieben.
  Der letzte Zustand wird alle 5 s in `state.json` gesichert und beim Start geladen.

## Installation auf dem Pi

```bash
sudo apt install gcc                         # fuer den C-Kern (bei Pi OS meist schon da)
# als Benutzer pynth
git clone https://github.com/paul-learning/pynth.git ~/pynth
python3 -m venv ~/pynth_venv                 # falls noch nicht vorhanden
~/pynth_venv/bin/pip install -r ~/pynth/requirements.txt
cd ~/pynth
~/pynth_venv/bin/python -m pynth --bench              # CPU-Last messen
~/pynth_venv/bin/python -m pynth                     # starten (Block 512)
```

**Update:** `cd ~/pynth && git pull` und danach `sudo systemctl restart pynth`.
Nutzerdaten werden stromausfallsicher gespeichert (erst in eine Temp-Datei, dann atomar
ersetzt, vorige Fassung als `*.bak`). Ist eine Datei nach einem Stromausfall kaputt, lädt
Pynth automatisch die `.bak` und hebt die kaputte als `*.broken` auf.
Zusätzlich landet jede geänderte Fassung von `controller.json` und `midi_map.json` mit
Zeitstempel in `backups/` (die letzten 30). Zurückholen: Pynth stoppen, gewünschte Fassung
über die Datei kopieren, Pynth starten. Jede Änderung an den Bänken steht im Log
(`journalctl -u pynth | grep Bank`).
**Nutzerdaten liegen außerhalb des Repos** in `~/pynth-data/` (auf dem Pi
`/home/pynth/pynth-data/`, anderer Ort: `--data` oder `PYNTH_DATA`): `state.json`, `loop.json`,
`controller.json`, `midi_map.json`, `pin.json`, `backups/` und eigene Presets in `presets/`.
Pynth ändert nie Dateien im Repo, darum kann `git pull` (auch der Update-Knopf) nicht an
lokalen Änderungen scheitern. Die Start-Presets bleiben im Repo: Speichern unter ihrem Namen
legt eine eigene Kopie an, die sie verdeckt; Löschen der Kopie bringt das Original zurück,
Löschen eines Start-Presets blendet es nur aus (`hidden_presets.json`).
**Umzug von älteren Ständen** passiert beim ersten Start von selbst: Nutzerdateien und eigene
Presets werden aus dem Repo verschoben, überschriebene Start-Presets als eigene übernommen,
gelöschte ausgeblendet, danach stellt Git die Start-Presets im Repo wieder her (Log: `Umzug:`).
Fehlen die Dateien, startet Pynth mit leerem Mapping bzw. Defaults.

Dann im Browser: **http://pynth.local:8080**, nach `install-wifi.sh` auch ohne `:8080`
(**http://pynth.local**). Im Hotspot: **http://pynth.home** bzw. http://10.42.0.1 (siehe WLAN).
Klappt der Name nicht, die IP-Adresse nehmen: sie steht in der Web-UI unter **System**
(„Adresse: …“, mit LAN/WLAN/Hotspot), sonst am Pi `hostname -I`.
Ohne Keyboard spielen: Klaviatur unten oder Computertastatur (A W S E D F T G Z H U J K O L).

Nützliche Optionen:

| Option | Zweck |
|---|---|
| `--blocksize 1024` | Samples pro Block (Standard 512 = 12 ms) |
| `--latency low` | ALSA-Puffer (`low`, `high` oder Sekunden; Standard: `low` extern, `high` eingebaut) |
| `--rt-prio 0` | Echtzeit-Priorität des Audio-Threads aus (Standard 70) |
| `--device Scarlett` | Audio-Gerät per Name (oder Teil davon, `--list-devices`); die Wahl in der Web-UI geht vor |
| `--channels 2` | Kanalzahl zuerst probieren (kann ein Interface sie nicht, nimmt pynth 2 bzw. alle) |
| `--preset "Warm Pad"` | Preset beim Start |
| `--no-audio` | nur UI testen, z.B. am Laptop |
| `--render demo.wav` | Demo ohne Soundkarte rendern |
| `--led off` | Status-LED nicht benutzen (Standard: ACT bzw. led0) |
| `--allow-host synth.lan` | weiterer Name für die Web-UI (mehrfach möglich, siehe unten) |

Autostart: siehe `deploy/pynth.service` (Kommentar oben in der Datei, Puffer je nach Karte, siehe Audio-Ausgang).

## Startzeit und Status-LED

Pynth wartet beim Booten nicht mehr aufs WLAN (`deploy/pynth.service` startet nur noch nach
`sound.target`) und braucht kein scipy (spart auf dem Pi beim Start einige Sekunden). Die Web-UI ist erreichbar, sobald das WLAN da ist.
Der Rückweg-Wächter (`update_guard.py`) startet nur dann ein eigenes Python, wenn ein Update
aussteht, und sounddevice/PortAudio (sucht die Soundkarten ab) lädt parallel zu numpy.

Die grüne ACT-LED zeigt, wie weit pynth ist:

| LED | Bedeutung |
|---|---|
| schnelles Blinken | pynth startet |
| Herzschlag (zweimal kurz, Pause) | spielbereit |
| langsames Blinken | Fehler, z.B. keine Soundkarte (`journalctl -u pynth -e`) |
| normales Flackern bei SD-Zugriff | pynth läuft nicht (oder ist beendet) |

Dafür muss die Dienst-Datei aktuell sein (sie gibt die LED vor dem Start für pynth frei):

```bash
sudo cp /home/pynth/pynth/deploy/pynth.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl restart pynth
```

Keine LED: `--led off` in `ExecStart` ergänzen.

Startzeit messen: pynth schreibt beim Start ins Log, wie lange es gedauert hat, z.B.
`Startzeit Audio laeuft: 2.1 s nach Prozessstart (Importe 0.9 s), 14.3 s nach dem Booten`.

```bash
journalctl -u pynth -b | grep Startzeit       # pynth selbst
systemd-analyze critical-chain pynth.service  # worauf der Dienst beim Booten wartet
systemd-analyze blame | head -20              # langsamste Dienste
```

**Pi schneller hochfahren** (freiwillig): die meiste Zeit vergeht beim Booten, bevor pynth
überhaupt startet. Gemessen am Pi 3: pynth startete erst 31 s nach dem Einschalten des Kernels,
davor lief u.a. cloud-init (~9 s, richtet nur beim allerersten Start Benutzer und WLAN ein).

```bash
sudo bash /home/pynth/pynth/deploy/install-fastboot.sh          # zeigt, was es tut, fragt nach
sudo reboot
sudo bash /home/pynth/pynth/deploy/install-fastboot.sh --undo   # alles zurück
```

Das Skript schaltet cloud-init ab, dazu `NetworkManager-wait-online`, `ModemManager`, `cups`,
`triggerhappy` und die Timer `apt-daily`, `apt-daily-upgrade`, `man-db` (laufen sonst auch mitten
im Spielen; Updates dann von Hand: `sudo apt update && sudo apt full-upgrade`), und setzt
`disable_splash=1`, `boot_delay=0` in `config.txt` sowie `quiet` in `cmdline.txt`. WLAN, Hotspot,
avahi, Bluetooth (BLE-MIDI), rtpmidid, ssh, I2C und DAC bleiben, wie sie sind.
Nach einem Update, das `pynth/_kernel.c` ändert, dauert der erste Start ein paar Sekunden
länger (der C-Kern wird neu übersetzt).

## Audio-Ausgang (USB-Interface, DAC)

Web-UI, Karte **System**, „Audio-Ausgang“: Liste der Soundkarten, die Wahl wird in `audio.json`
gemerkt (per Name, nicht Kartennummer, die wechselt beim Umstecken). „Automatisch“ (Standard)
nimmt die erste externe Karte (USB-Interface wie Scarlett 4i4, DAC-HAT), sonst den Systemstandard
(Kopfhörer-Buchse). Fehlt die gemerkte Karte beim Start, gilt Automatisch. Karte erst nach dem
Start eingesteckt: „Neu suchen“ (kurz still). Geht eine Karte nicht, spielt pynth über den
Systemstandard und zeigt das an. Samplerate bleibt 44,1 kHz; kann eine Karte nur ihre volle
Kanalzahl (4i4: 4), liegt das Signal auf allen Ausgängen.

**Latenz je nach Karte**: externe Karten (DAC-HAT über I2S, USB-Interface) laufen mit kleinem
ALSA-Puffer (`low`), die eingebaute Kopfhörer-Buchse, HDMI und der Systemstandard wie bisher mit
`high`; der Block ist immer 512 Samples (256 waren auf dem Pi zu knapp). Kommen mit `low` mehr als
5 Underruns pro Minute (Knackser), schaltet pynth die Karte bis zum nächsten Start selbst auf `high`
(kurz still, steht im Log). In der ersten Minute nach dem Start zählt das nicht: da bootet der Pi
oft noch, und ein paar Knackser dabei sollen nicht bis zum Neustart die Latenz verdoppeln. Block und Latenz stehen unter **System** in der Diagnose. Knackst es
trotzdem: `vcgencmd get_throttled` prüfen (alles außer `0x0` heißt Unterspannung oder gedrosselte
CPU, dann hilft nur ein stärkeres Netzteil).

**DAC-HAT mit PCM512x** (Raspberry Pi DAC Pro, IQaudio/HiFiBerry DAC+): der Chip schaltet sich nach
kurzer digitaler Stille selbst stumm, das knackt leise kurz nach jeder ausgeklungenen Note. pynth
schaltet das beim Öffnen des Ausgangs ab (`amixer -c N sset 'Auto Mute' off`, `pynth/dacmute.py`).

**Mithören** (z.B. Drum Machine an den Eingängen der Scarlett): unter dem Audio-Ausgang ein
Häkchen je Eingang der Karte, gemerkt in `audio.json`. pynth mischt die angehakten Eingänge
(mono) in den Ausgang, der Stream läuft dann als Ein- und Ausgang. Kostet etwa einen Block
Latenz (512 Samples ≈ 12 ms) und kaum CPU. Ohne Pi, ohne Verzögerung: Direct Monitor bzw. der
Mixer am Interface selbst.

**Aufnahme (Mehrspur)**: Knopf „⏺ Aufnahme“ in der Kopfzeile (auch in der Live-Ansicht). Pro Spur
eine WAV-Datei, 24 Bit, Abtastrate des Streams: der Synth (ohne Mithören, aber mit Click, wenn er an
ist) und jeder Eingang der Karte, ob angehakt oder nicht. Ablage in `~/pynth-data/recordings/<Datum_Zeit>/`.
Die Karte „Aufnahmen“ unten zeigt den freien Platz, lädt eine Sitzung als ZIP (ohne Kompression)
oder einzelne Spuren und löscht sie wieder. Der Audio-Thread kopiert nur in einen Ringpuffer
(30 s), geschrieben wird in einem eigenen Thread; hängt die SD-Karte länger, fehlt ein Stück in der
Aufnahme, gespielt wird trotzdem. Läuft der Stream noch ohne Eingänge, öffnet der erste Start
ihn einmal als Ein- und Ausgang neu (kurz still). Unter 512 MB frei stoppt die Aufnahme.
Platz: Scarlett 4i4 bei 48 kHz = 5 Spuren ≈ 2,6 GB pro Stunde.

## Latenz

Die Schleifen pro Sample (Oszillatoren, Hüllkurven, Filter, Delay, Hall) laufen in einem
kleinen C-Kern (`pynth/_kernel.c`). Pynth übersetzt ihn beim ersten Start selbst mit `cc`
nach `pynth/_build/` (dauert ein paar Sekunden). Der C-Kern ist Pflicht: fehlt der Compiler,
bricht pynth beim Start mit `pynth: C-Kern nicht verfuegbar ... sudo apt install gcc` ab
(`journalctl -u pynth -e`). Einen numpy-Ersatzpfad gibt es nicht mehr, damit jede Klangänderung
nur einmal gebaut wird und überall gleich klingt. CPU-Last messen: `python -m pynth --bench`.

Das Filter ist ein 4-Pol-Ladder (24 dB/Oktave, Moog-Stil) als Zero-Delay-Feedback-Struktur
mit Cutoff pro Sample, dadurch kein Knacksen bei hoher LFO-Tiefe. Eine tanh-Sättigung in
der Rückkopplung hält die Resonanz im Zaum: ganz aufgedreht schwingt das Filter leise selbst
(ein Sinuston auf der Cutoff-Frequenz), statt zu übersteuern. **Drive** (0–1, bis +24 dB)
fährt das Signal stärker in die Sättigung: wärmer, dichter, etwas lauter. Square- und Saw-LFO werden an
den Sprüngen ~2 ms geglättet.

Gegen Aussetzer zusätzlich:
* Der Audio-Thread setzt sich selbst auf Echtzeit-Priorität (SCHED_FIFO 70, braucht
  `LimitRTPRIO` im Dienst), der Python-GIL wird alle 1 ms abgegeben, der Garbage Collector
  prüft die Start-Objekte nicht mehr.
* `deploy/pynth.service` stellt den CPU-Takt beim Start auf `performance`.

`--bench` zeigt pro Blockgröße die mittlere Last und den langsamsten Block ("Spitze").
Die Spitze sollte deutlich unter 100 % bleiben. Die Web-UI zeigt CPU-Last, Underruns
und die echte Ausgabe-Latenz (Block + ALSA-Puffer) live an.

## MIDI

* Alle Eingänge außer "Midi Through" werden automatisch geöffnet, auch später
  eingesteckte (Scan alle 3 s). Bluetooth-MIDI (siehe unten) erscheint nach dem Verbinden ebenso,
  Netzwerk-MIDI nach dem Verbinden (siehe unten).
* **MIDI-Learn**: in der Web-UI auf **L** neben dem Regler klicken, dann Knopf am
  Controller drehen. Rechtsklick auf die Nummer löscht die Zuordnung.
  Gespeichert in `midi_map.json` als `{"<kanal>:<cc>": "<param-id>"}`.
* Fest: Noten, Pitchbend, CC 64 Sustain, CC 123 All Notes Off.
* **Pitchbend**: Bereich in der Web-UI unter Oszillator 2 ("Pitchbend", 0–12 Halbtöne,
  Standard ±2). Der Bend gleitet pro Sample, auch bei großen Blöcken ohne Stufen.

### Bluetooth-MIDI (BLE, z.B. Akai LPK25 Wireless)

Kabellose Keyboards und Controller mit Bluetooth-MIDI (LPK25 Wireless, microKEY Air, ESP32 …)
verbinden sich direkt mit dem Bluetooth des Pi, ohne Dongle. Einmal einrichten:

```bash
sudo bash /home/pynth/pynth/deploy/install-bluetooth.sh          # --undo: main.conf zurück
```

Das Skript schaltet Bluetooth an (rfkill, auch nach dem Booten) und stellt in
`/etc/bluetooth/main.conf` ein kurzes Verbindungsintervall ein (7,5–15 ms statt 30–50 ms, sonst
kommt jede Note spürbar später; `deploy/btconf.py`). pynth muss dafür nicht neu starten.

Koppeln in der Web-UI, Karte **Bluetooth-MIDI**: am Gerät Pairing starten (LPK25: Taste **PAIR**),
„Geräte suchen“ (ca. 10 s), dann „Verbinden“. Der Pi merkt sich das Gerät (vertraut, ohne Koppeln)
und verbindet es von selbst wieder, sobald es eingeschaltet ist. Es erscheint unter MIDI als
„LPK25 Wireless (Bluetooth)“, wie ein USB-Keyboard: Noten, CC, Learn. Es ist auch ein MIDI-Ausgang,
mit Sync = Master bekommt es also die Clock (beim LPK25 den Arpeggiator auf **EXT SYNC** stellen).
„Vergessen“ vergisst das Gerät (z.B. bevor das Gerät zurückgeht).

Grenzen: Raspberry Pi OS baut BlueZ mit MIDI (`--enable-midi`), andere Systeme nicht immer (das
Skript warnt). Auf Pi 3/4/Zero teilen sich WLAN und Bluetooth einen Funkchip: im Hotspot-Betrieb mit
viel WLAN-Verkehr können Noten etwas später kommen. Prüfen per SSH: `bluetoothctl devices`,
`bluetoothctl info <Adresse>`, `aconnect -l` (das Gerät steht dort als eigener Client),
`journalctl -u bluetooth -e`.

### Netzwerk-MIDI (RTP-MIDI, WLAN/LAN)

pynth empfängt und sendet MIDI auch übers Netzwerk, mit RTP-MIDI (Apples „Network MIDI“).
Das macht der Dienst [rtpmidid](https://github.com/davidmoreno/rtpmidid), einmal einrichten:

```bash
sudo bash /home/pynth/pynth/deploy/install-netmidi.sh
```

Das Skript installiert rtpmidid (aus apt, sonst das passende `.deb` des neuesten GitHub-Release,
z.B. `rtpmidid-debian-trixie-arm64-…`; für 32-Bit-Pi-OS (armhf) gibt es dort keins), legt
`deploy/rtpmidid.ini` als `/etc/rtpmidid/default.ini` ab und startet den Dienst. Der Pi meldet
sich dann im Netz unter seinem Hostnamen an (meist **pynth**, UDP 5004/5005). Die MIDI-Zeile der
Web-UI zeigt „Netzwerk-MIDI: als „pynth“ erreichbar“. pynth muss dafür nicht neu starten.

**Verbinden** (die Gegenstelle baut die Verbindung auf):
* **Mac**: Audio-MIDI-Setup → Fenster → MIDI-Studio einblenden → Netzwerk (Globus). Links eine
  Sitzung anlegen und aktivieren, rechts unter „Verzeichnis“ **pynth** wählen, „Verbinden“.
  Im DAW heißt der Port wie die Sitzung (z.B. „Session 1“).
* **Windows**: [rtpMIDI](https://www.tobias-erichsen.de/software/rtpmidi.html) installieren,
  genauso: Sitzung anlegen, **pynth** wählen, „Connect“.
* **iPad/iPhone, Android**: Apps mit RTP-MIDI (z.B. „MIDI Network“, TouchDAW) verbinden sich ebenso.

Danach ist die Gegenstelle für pynth ein normaler MIDI-Port, Anzeige „MacBook (Netzwerk)“:
* **Empfangen**: Noten, CC, Pitchbend, Program Change, MIDI-Learn, Knob-Bänke und MIDI-Clock
  (Looper → Sync: MIDI-Clock), wie bei einem USB-Keyboard.
* **Senden**: mit Looper → Sync: **Master** geht MIDI-Clock mit Start/Stop an die Gegenstelle
  („MIDI-Clock senden an“: alle Ausgänge oder nur sie). Noten schickt pynth (noch) nicht weiter.
* **An/Aus**: Looper → „Netzwerk-MIDI“ (direkt unter Sync, Standard an, gemerkt in `state.json`,
  per „L“ auf einen Knopf legbar). Aus = pynth hört nicht mehr auf Netzwerk-Ports und schickt
  keine Clock dorthin (sofort, die Ports schließen sich beim nächsten Scan), andere im WLAN können
  dann nichts spielen. USB-MIDI bleibt unberührt, rtpmidid läuft weiter (komplett abschalten:
  `--uninstall`, siehe unten).
* Trennt die Gegenstelle, verschwindet der Port nach spätestens 3 s, beim nächsten Verbinden ist
  er wieder da (die Clock-Auswahl bleibt gemerkt).

**Feste Gegenstelle**, die sich nicht selbst verbinden kann (z.B. Hardware mit RTP-MIDI): in
`/etc/rtpmidid/default.ini` einen `[connect_to]`-Abschnitt einkommentieren (Beispiel steht drin),
`sudo systemctl restart rtpmidid`. pynth öffnet den Port und baut damit die Verbindung auf.

Hinweise: Über WLAN schwankt die Laufzeit um einige Millisekunden (Clock-Sync wird etwas
unruhiger, pynth glättet das Tempo über zwei Schläge), ein LAN-Kabel ist genauer. Auch im
Hotspot des Pi möglich. rtpmidid kennt noch kein „Journal“: ein verlorenes UDP-Paket (selten im
LAN) kann ein Note-Off verschlucken, dann hilft Panic. Bewusst aus: pynth verbindet sich nicht von
selbst mit allem, was im Netz RTP-MIDI anbietet, und gibt die USB-Geräte des Pi nicht frei.
Abschalten: `sudo bash /home/pynth/pynth/deploy/install-netmidi.sh --uninstall`. Fehlersuche:
`journalctl -u rtpmidid -e`, `aconnect -l` (Gegenstellen stehen unter Client „rtpmidid“).

### Knob-Bänke (z.B. Samson Graphite M25: 8 Knobs, 4 Pads)

Die 4 Pads schalten die Bank um, jede Bank belegt die 8 Knobs neu, also bis zu 32 Regler.
Alle Bänke starten leer und werden selbst belegt:

* **Bank belegen**: Pad drücken (oder in der Web-UI die Bank wählen), dann **L** am Regler
  klicken und einen der 8 Knobs drehen. Der Regler landet auf diesem Knob in der aktiven Bank.
  Dreht man stattdessen einen Regler, der kein Bank-Knob ist (z.B. den großen Drehregler),
  gilt die Zuordnung in allen Bänken (z.B. Master-Lautstärke). Rechtsklick auf L entfernt.
  Alternativ im Kasten "Controller-Knobs" pro Knob einen Regler auswählen.
* **Weiter-Taste**: jeder Druck schaltet zur nächsten Bank (1 → 2 → 3 → 4 → 1). Standard sind
  Note 0 und CC 0 auf jedem Kanal, weil beim Graphite M25 alle vier Pads dasselbe senden
  (Note 0, im CC-Modus CC 0). Jeder Druck zählt einmal, egal ob das Pad beim Loslassen
  "aus" sendet oder pro Druck zwischen an/aus wechselt (Toggle). CC 0 direkt nach einem
  Program Change (PRESET-Taste am M25) wird ignoriert. Unter "Controller einrichten"
  anlernbar, Rechtsklick schaltet sie ab. Fest angelernte Pads/Knobs haben Vorrang.
  Stop/Play/Record und Vor/Zurück steuern den Looper (siehe unten).
* **Controller-Presets**: Viele Controller (auch der M25) senden je nach Preset andere CCs/Noten.
  Die Knobs/Pads gelten für das Preset, auf dem sie angelernt wurden. Nach einem Preset-Wechsel
  am Controller "Einrichten" neu durchlaufen. Dreht man bei "L" einen Knob, der kein Bank-Knob
  ist, zeigt die Web-UI einen Hinweis: die Zuordnung gilt dann in allen Bänken.
* **MIDI-Monitor**: unter "Controller einrichten" stehen die letzten 40 eingehenden Nachrichten
  (mit Kanal 1–16). Damit sieht man, was Pads und Tasten wirklich senden.
* **Einrichten**: Web-UI → "Controller einrichten" → **Einrichten**, dann Knob 1 bis 8 jeweils
  ein Stück drehen und Pad 1 bis 4 drücken. Funktioniert egal ob der Controller CCs, Noten
  oder Program Changes sendet. Solange die Pads nicht eingerichtet sind, spielen sie einfach Töne.
  Leicht zitternde Potis werden beim Anlernen ignoriert (ein Knob braucht ≥ 4 Schritte Bewegung,
  ein Pad als CC einen Sprung auf ≥ 64, schon belegte Knobs zählen nicht als Pad).
* **Belegung ändern**: im Kasten "Controller-Knobs" pro Knob einen Regler auswählen.
* **Knobs nach Bankwechsel** (umstellbar unter "Controller einrichten"):
  *sofort greifen* (Standard): der Knob setzt direkt seinen Wert, voller Weg 0–100 %, kann
  nach einem Bankwechsel springen. *Erst abholen* (Soft-Takeover): der Knob greift erst, wenn
  er den aktuellen Wert überstreicht ("○ abholen" → "● greift"), dadurch springt nichts.
* Ein Eingang ist immer nur einmal belegt: wird ein Knob als Controller-Knob gelernt, fällt
  seine direkte "L"-Zuordnung weg und umgekehrt.
* **Farben**: orange umrandet mit K1–K8 = Regler der aktiven Bank. Orange Zahl statt "L" =
  Regler direkt (ohne Bank) einem CC zugeordnet.
* **Live-Ansicht** (Knopf „Live-Ansicht“ oben in der Web-UI): zeigt nur die 8 Knobs der aktiven
  Bank, groß fürs Tablet, mit Regler-Name und aktuellem Wert. Wechselt mit, wenn man per Pad die
  Bank umschaltet. Freie Knobs sind gestrichelt. „Detail-Ansicht“ führt zurück; der Browser merkt
  sich die zuletzt gewählte Ansicht.
  Mit **„✋ Touch an“** lassen sich die Werte auch am Tablet ändern: auf dem Wert (unterer, leicht
  hinterlegter Teil der Kachel) hoch/runter wischen, bei Auswahl-Reglern (z.B. Wellenform) die Option
  antippen, Doppeltipp = Standardwert. Wischen auf dem oberen Teil (Name) scrollt die Seite. Standard
  ist „Touch aus“, damit beim Spielen nichts aus Versehen verstellt wird.
  **Ohne Adressleiste:** „⛶“ in der Live-Ansicht schaltet auf Vollbild (Android, iPad, Desktop).
  Auf dem iPhone geht das nicht, dort in Safari „Teilen → Zum Home-Bildschirm“: vom Home-Bildschirm
  gestartet läuft Pynth ohne Browser-Leisten. (Unter Android legt Chrome über http nur eine
  Verknüpfung an, die im Browser öffnet; dort also besser „⛶“ nehmen.)
  Solange die Live-Ansicht so maximiert ist, bleibt das Display an (Wake-Lock bzw. über http
  ein stilles Video in Schleife); in der Detail-Ansicht geht es wie gewohnt aus.
  **„🎛 Encoder“** zeigt je Encoder-Einheit eine Reihe mit 8 Kacheln, so wie die Knöpfe liegen
  (grüne bzw. rote Seite je nach Schalter, siehe „Encoder-Einheit“ unten); ohne Einheit die 8 Knobs
  der aktiven Bank in einer Reihe. **„⌨ Tastatur“** blendet die
  Klaviatur in der Live-Ansicht ein. Beides merkt sich der Browser.
* **Bänke benennen**: unter den Bank-Tasten in „Controller-Knobs“ (z.B. „Filter“, „FX“); der Name
  steht dann in der Bank-Anzeige und groß in der Live-Ansicht.
* **Mod-Rad** (CC 1) steuert standardmäßig die LFO-Tiefe, umstellbar in der Web-UI.
* Gespeichert in `controller.json` (Nutzerdaten, nicht im Repo).
* Eingehende MIDI-Nachrichten anzeigen: `~/pynth_venv/bin/python -m pynth --midi-monitor`
  (oder `aseqdump -l` / `aseqdump -p <port>`). Die Web-UI zeigt die letzte Nachricht ebenfalls.

### Encoder-Einheit am I2C-Bus (M5Stack 8-Encoder, U153)

Acht Drehgeber mit Taste und ein Schalter, direkt am Pi (Adresse `0x41`, am besten auf einem eigenen
I2C-Bus, siehe unten).
Die Drehgeber sind relativ: sie springen nie, Abholen ist nicht nötig.

Jeder Knopf kann dreierlei: **drehen**, **drücken** und **gedrückt drehen**, und das je nach
Schalter auf zwei Seiten: **grün** (Schalter 1, zum Spielen) und **rot** (Schalter 0, Global, Arp,
Presets). Jeder Regler liegt an genau einer Stelle (Issue #139, `LAYOUT` in `pynth/encoders.py`).
Mit zwei Einheiten hat jede ihre eigene Belegung (Encoder 1, Encoder 2); mit nur einer hat sie die
von Encoder 1.

* **Drehen**: langsam immer fein (eine Raste = 0,5 % des Bereichs), schnell gedreht bis zu 6-mal
  größere Schritte. Auswahl-Regler und Stufen (Wellenform, Oktave): eine Raste = eine Stufe.
* **Drücken**: „Standard“ = zurück auf den Standardwert, „an/aus“ = Regler auf 0 und wieder zurück
  auf den letzten Wert. Auf Knöpfen mit „gedrückt drehen“ zählt das Drücken erst beim Loslassen
  (und nur, wenn dazwischen nicht gedreht wurde), sonst sofort beim Drücken (Stop/Play/Rec, Panic).

**Encoder 1, grün: Oszillatoren + Hüllkurve + Looper**

| Knopf | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| drehen | Osc 1 Mix | Osc 2 Mix | Verstimmung | Noise Mix | Attack | Decay | Sustain | Release |
| gedrückt drehen | Osc 1 Welle | Osc 2 Welle | Osc 1 Oktave | Osc 2 Oktave | Takte −/+ | – | – | – |
| drücken | Standard | Standard | Standard | Standard | – | Stop | Play | Rec |

**Encoder 2, grün: Filter + LFO + Effekte**

| Knopf | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| drehen | Cutoff | Resonanz | Env Amount | Drive | LFO Rate | LFO Tiefe | Delay Mix | Hall Mix |
| gedrückt drehen | – | – | – | – | LFO Welle | LFO Ziel | Delay Zeit | Hall Größe |
| drücken | Standard | Standard | Standard | Standard | Standard | LFO an/aus | Delay an/aus | Hall an/aus |

**Encoder 1, rot: Global + Looper**

| Knopf | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| drehen | Master | Stimmen | Glide | Transponieren | Pitchbend | BPM | Click Lautst. | Quantisierung |
| drücken | Panic | Poly → Mono → Legato | Glide an/aus | auf 0 | Standard | Standard | Click an/aus | Standard |

**Encoder 2, rot: Arp + Rest**

| Knopf | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| drehen | Arp aus/an/Hold | Arp Muster | Arp Teilung | Arp Oktaven | Analog | Noise Farbe | Sync | Preset blättern |
| drücken | Arp an/aus | Standard | Standard | Standard | Standard | Standard | – | Preset laden |

**Preset speichern (Encoder 2, rot, Knopf 8)**: Hinter dem letzten Preset kommt „+ Save“. Drücken öffnet
die Namenseingabe mit einem freien Vorschlag („my sound 1“, „my sound 2“, …).

* **Lang drücken** (0,7 s): speichern. Gibt es den Namen schon, fragt das Display nach; nochmal lang
  drücken überschreibt, drehen oder kurz drücken geht zurück zur Eingabe.
* **Drehen**: Zeichen wählen (Leerzeichen, a–z, 0–9, -). Das erste Drehen überschreibt den Vorschlag.
* **Kurz drücken**: nächste Stelle. Ohne vorher zu drehen: hinten an den Vorschlag anhängen.
* **Löschen**: „←“ liegt eine Raste links vom Leerzeichen, drücken löscht das letzte Zeichen.
* **Abbrechen**: „←“ bei leerem Namen drücken (direkt nach dem Öffnen: eine Raste nach links, drücken)
  oder die Seite umschalten.

* **Kippschalter statt Schiebeschalter**: Der Schalter auf der Einheit ist winzig und unter einer
  Platte kaum zu erreichen. Darum wählt je Einheit ein Kippschalter am GPIO die Seite: **Encoder 1:
  GPIO 4 (Pin 7) gegen GND (Pin 9)**, **Encoder 2: GPIO 17 (Pin 11) gegen GND (Pin 14)**. Schalter zu =
  grün, offen = rot. pynth schaltet den internen Pull-up selbst ein (kein Widerstand nötig) und
  entprellt. Der Dienst-Benutzer braucht das Recht auf `/dev/gpiochip*`: `sudo usermod -aG gpio pynth`.
  Andere Pins: `--page-switches 4,17` (GPIO-Nummern, Encoder 1, 2); nur Encoder 2: `--page-switches x,17`;
  wieder der Schalter auf der Einheit: `--page-switches off`. Ohne GPIO (oder ohne Recht, Hinweis im Log)
  gilt der Schalter auf der Einheit. Prüfen: `pinctrl get 4` zeigt `lo` bei geschlossenem Schalter.
* **LEDs**: grüne Seite je 4 Knöpfe in einer Farbe (Encoder 1: orange | blau, Encoder 2:
  grün | pink, dieselben Farben wie die Bänke), Schalter-LED grün. Rote Seite: Knöpfe weiß, heller wenn etwas an ist, Schalter-LED rot.
  Gedimmt auf 20 % (WS2812 voll hell ziehen viel Strom am 5-V-Pin).
* **Encoder-Ansicht** (Live-Ansicht, „🎛 Encoder“): je Einheit eine Reihe mit 8 Kacheln in den
  Farben der LEDs; Knopf gedrückt halten zeigt, was gedrückt drehen dort tut. Ohne Einheit zeigt
  sie die aktive Knob-Bank. Die Knob-Bänke gelten nur noch für den MIDI-Controller.
* **Busse**: jede Einheit an ihrem eigenen Bus, beide mit der Adresse `0x41` (kein Umstellen
  nötig). Standard: Encoder 1 an Bus 3 (sonst Bus 1), Encoder 2 an Bus 4, wenn es ihn gibt. Selbst
  festlegen: `--encoders 3:0x41,4:0x41` (Bus:Adresse, in der Reihenfolge Encoder 1, Encoder 2).
* **Aus**: `--encoders off`. Ohne Einheit oder ohne I2C-Bus läuft pynth normal
  (nur ein Hinweis im Log). Die Einheit darf auch später eingesteckt werden.
* **Einrichtung am Pi**: I2C an (`raspi-config`), in `/boot/firmware/config.txt`
  `dtparam=i2c_arm_baudrate=50000` (bei 100 kHz laufen Abfragen der Einheit in Timeouts),
  `sudo usermod -aG i2c pynth` (Dienst-Benutzer darf an den Bus). Kein Zusatzpaket: pynth liest
  `/dev/i2c-N` direkt, ohne `smbus2` (dessen Zugriff hält den GIL, bei Timeouts bis zu 1 s lang).
* Die Einheit ist empfindlich: gelesen wird in einem eigenen Thread, immer „Register schreiben,
  5 ms warten, lesen“ und 20 ms Pause nach jedem Zugriff, jeder Zähler und jede Taste einzeln
  (Lesen am Stück hängt die Einheit auf). Eine Runde über alles dauert an Bus 1 etwa 0,4 s, am eigenen
  Bus (unten) mit kurzen Pausen etwa 0,1 s; gibt es dort einen Fehler, liest pynth wieder langsam. Nach einem
  Fehler wartet pynth immer länger (2 s bis 30 s) und liest danach neu ein, ohne dass ein Regler springt. Hängt die
  Einheit nach vielen Timeouts ganz, hilft nur Aus- und Einstecken.
* **Eigener I2C-Bus (empfohlen)**: Der DAC-HAT hängt an Bus 1 (GPIO 2/3, Adresse `0x4C`). Hängt die
  Einheit dort, hält sie den Bus fest; der DAC kann dann seinen Codec nicht wecken
  (`dmesg`: `pcm512x ... ASoC error (-22)`, pynth findet keine Soundkarte) bis zum Neustart.
  Darum die Einheit an einen eigenen Software-I2C-Bus auf zwei freien Pins hängen. In
  `/boot/firmware/config.txt`:

  ```
  dtoverlay=i2c-gpio,bus=3,i2c_gpio_sda=5,i2c_gpio_scl=6,i2c_gpio_delay_us=5
  ```

  Encoder 2 kommt an Bus 4 auf **Pin 32 (GPIO 12, SDA)** und **Pin 33 (GPIO 13, SCL)**, 5V an Pin 4:

  ```
  dtoverlay=i2c-gpio,bus=4,i2c_gpio_sda=12,i2c_gpio_scl=13,i2c_gpio_delay_us=5
  ```

  Kabel Encoder 1: SDA von Pin 3 auf **Pin 29 (GPIO 5)**, SCL von Pin 5 auf **Pin 31 (GPIO 6)**; 5V und GND
  bleiben, wo sie sind. Die Pins stören weder den DAC (GPIO 2/3, 18–21) noch ein späteres SPI-Display
  (GPIO 8–11, 23–25). `i2c_gpio_delay_us=5` ergibt etwa 50 kHz wie bisher. Nach dem Neustart gibt es
  `/dev/i2c-3`, pynth nimmt ihn von selbst (sonst Bus 1; fest wählen mit `--i2c-bus`). Prüfen:
  `i2cdetect -y 3` zeigt `41`. Bleibt die Tabelle leer, fehlen Pull-ups an SDA/SCL: je 4,7 kΩ nach
  3,3 V (Pin 1).

### Displays über den Encodern (2× SH1106 OLED, 128×64)

Über jeder Encoder-Einheit ein 1,3"-OLED (Chip **SH1106**, nicht SSD1306: damit gibt es nur Schnee),
Adresse `0x3C` fest, darum jedes an einem eigenen Software-I2C-Bus (Issue #141, `pynth/oled.py`).
Display 1 gehört zu Encoder 1, Display 2 zu Encoder 2.

* **Normal**: oben die Seite (z.B. „E1 Osc Env“, rechts „Pg 1“ für grün, „Pg 2“ für rot), darunter 8 Spalten in der
  Reihenfolge der Knöpfe: Balken mit dem Wert (Auswahl-Regler als Stufe), darunter ein Kürzel
  (englisch: OS1, CUT, REV, …). Ist ein Regler „an“ (LFO, Delay, Hall, Click, Arp), ist sein Kürzel invertiert.
* **Knopf gedrückt halten**: die „gedrückt drehen“-Belegung, oben steht „Hold“.
* **Gerade gedreht**: 1,5 s lang der Regler groß mit Namen, Wert (z.B. „2.5K HZ“) und Balken; am
  Preset-Knopf das gewählte Preset („Press: load“).
* **Preset-Name eingeben**: der Name groß mit Strich unter der Schreibstelle, unten was der Knopf gerade tut.
* Ohne Einheit: „Encoder 2 not connected“. Texte auf Englisch (Standardsprache der UI, Übersetzung aus `pynth/i18n.py`). Nach 10 min ohne Änderung geht das Display aus (OLEDs
  brennen ein), die nächste Änderung weckt es. Beim Beenden geht es aus.
* **Startbild beim Booten**: Solange der Pi und pynth hochfahren, zeigt Display 1 „pynth“ (von links
  aufgedeckt, darunter ein Punkt auf einer Sinuswelle), Display 2 acht Knöpfe und eine Tastatur, auf
  der ein Arpeggio läuft. Das macht ein eigener kleiner Dienst (`deploy/pynth-splash.service`,
  `pynth/splash.py`, nur Python ohne Zusatzpakete), der früh startet. pynth beendet ihn, sobald es
  die Displays übernimmt. Er braucht wenig CPU (6 Bilder/s, nur geänderte Spalten, nice 10).
  Einrichten: `sudo bash /home/pynth/pynth/deploy/install-system.sh`; aus:
  `sudo systemctl disable pynth-splash`. Früher als nach etwa 5–8 s geht es nicht: vorher laufen
  Firmware und Kernel, die Busse 5/6 entstehen erst mit dem Kernel (i2c-gpio). Wann das Bild kam,
  steht im Log: `journalctl -b -u pynth-splash` („Startbild sichtbar, … s nach dem Einschalten“).
* **Logo noch früher (freiwillig)**: `sudo bash /home/pynth/pynth/deploy/install-bootlogo.sh` zeigt
  das pynth-Logo als Standbild schon etwa 1 s nach dem Kernel (rund 8 s nach dem Einschalten statt
  ~16 s), noch bevor systemd läuft: Der Kernel startet zuerst `deploy/pynth-bootlogo.sh` (`init=` in
  `cmdline.txt`), das zeichnet mit `i2ctransfer` (Paket `i2c-tools`) im Hintergrund und startet sofort
  systemd wie sonst. Danach geht die Animation ohne neues Aufdecken weiter. Rückgängig: `--undo`.
  Startet der Pi danach nicht, am PC in `cmdline.txt` auf der Boot-Partition
  ` init=/usr/local/lib/pynth/bootlogo.sh` löschen (Sicherung daneben: `cmdline.txt.vor-bootlogo`).
  Nach einem Update, das das Startbild ändert, nochmal ausführen.
* **Verkabelung** (3,3 V, nicht 5 V):

  | Gerät | SDA / SCL | Pins | Strom | Bus |
  |---|---|---|---|---|
  | Display 1 | GPIO16 / GPIO26 | 36 / 37 | 3,3V Pin 1 | 5 |
  | Display 2 | GPIO24 / GPIO25 | 18 / 22 | 3,3V Pin 17 | 6 |

  GND jeweils auf einen freien GND-Pin. In `/boot/firmware/config.txt`:

  ```
  dtoverlay=i2c-gpio,bus=5,i2c_gpio_sda=16,i2c_gpio_scl=26,i2c_gpio_delay_us=5
  dtoverlay=i2c-gpio,bus=6,i2c_gpio_sda=24,i2c_gpio_scl=25,i2c_gpio_delay_us=5
  ```

  Prüfen: `i2cdetect -y 5` und `-y 6` zeigen je `3c`.
* pynth nimmt Bus 5 und 6 von selbst, wenn es sie gibt; selbst festlegen: `--displays 5,6`, aus:
  `--displays off`. Kein Zusatzpaket (kein luma.oled): pynth schreibt `/dev/i2c-N` direkt mit
  `os.write`, im eigenen Thread, nur die geänderten Zeilen. Fehlt ein Display, läuft pynth normal
  weiter und versucht es später wieder (2 s bis 30 s).

### Akku (PiSugar 3 / 3 Plus)

Steckt ein PiSugar 3 unter dem Pi, zeigt pynth seinen Ladestand (`pynth/battery.py`). Er hängt über
Federkontakte an I2C-Bus 1 (Adresse `0x57`, der DAC-HAT daneben stört nicht). Die PiSugar-Software ist nicht
nötig: pynth liest die Register selbst, alle 5 s, im eigenen Thread.

* **Web-UI**: oben in der Kopfzeile, auch in der Live-Ansicht (`🔋 82 %`, `⚡` = Netzteil steckt); unter
  **System** dazu die Spannung. Ab 15 % ohne Netzteil rot.
* **Display**: Akku-Symbol mit Prozentzahl oben rechts auf dem rechten Display, `+` = lädt. Bei 15 % kurz eine
  große Meldung.
* **Fast leer** (30 s lang höchstens 5 % und unter 3,6 V, kein Netzteil): pynth sichert den Sound und fährt den
  Pi herunter wie „⏻ Ausschalten“. Netzteil einstecken bricht das ab. Braucht die sudo-Regel aus
  `install-system.sh`.
* **Strom aus nach dem Herunterfahren**: Ohne das liefert der PiSugar weiter 5 V, der Akku leert sich.
  `deploy/pynth-poweroff.sh` (von `install-system.sh` nach `/usr/lib/systemd/system-shutdown/` kopiert,
  braucht `i2c-tools`) läuft ganz am Ende des Herunterfahrens, wenn die Dateisysteme schon ausgehängt oder nur noch
  lesbar sind, und lässt den PiSugar 10 s später abschalten. Gilt für jedes Ausschalten, auch
  `sudo poweroff`, nicht für einen Neustart. Wieder an: PWR kurz, dann lang drücken.
* Prüfen: `i2cdetect -y 1` zeigt `57`. Aus: `--battery off`. Andere PiSugar-Modelle (2, S) haben andere
  Register und werden nicht erkannt.

## WLAN: Hotspot und WLAN-Wechsel

Damit die Web-UI auch ohne Router/Internet erreichbar ist:

* **Bekanntes WLAN in Reichweite** → der Pi verbindet sich wie gewohnt, UI unter **http://pynth.local:8080**.
* **Kein bekanntes WLAN** (ca. 60 s nach dem Start oder nach Verbindungsverlust) → der Pi macht den
  Hotspot **„pynth“** auf (Passwort siehe unten: „Hotspot-Passwort“).
  Handy damit verbinden, dann **http://pynth.home** (oder http://10.42.0.1). Port 80 wird auf 8080
  weitergeleitet, `:8080` braucht man also nicht mehr (geht aber weiter).
* **Im Hotspot**: alle 5 Minuten, wenn gerade kein Gerät verbunden ist, schaut der Pi kurz,
  ob ein bekanntes WLAN wieder da ist, und wechselt dorthin.
* **Im Hotspot, Kasten „WLAN“**: „Ins bekannte WLAN wechseln“ schaltet den Hotspot aus und verbindet ein
  gespeichertes WLAN in Reichweite (sonst ist der Hotspot nach ca. 1 Minute wieder da). Gespeicherte WLANs
  sind in der Liste markiert: antippen, Passwort leer lassen, „Verbinden“. „Neu suchen“ schaltet den Hotspot
  ca. 20 s aus, um die Liste zu aktualisieren.
* **Web-UI → Kasten „WLAN“**: WLANs suchen, auswählen, Passwort eingeben, verbinden. Neue Netze
  werden gespeichert. Klappt die Verbindung nicht, wird ein falsches Passwort zurückgenommen und
  der Pi geht zurück ins vorige WLAN bzw. in den Hotspot. Im Hotspot zeigt die Liste den letzten Scan
  von vorher (der WLAN-Chip kann nicht gleichzeitig Hotspot sein und suchen), ein Netz kann man
  auch per Namen eintippen.
* **Hotspot-Passwort** (Web-UI → Kasten „WLAN“ → „Hotspot-Passwort“): steht dort zum Ablesen und
  lässt sich ändern (8 bis 63 Zeichen, keine Umlaute). Am besten einmal im Heim-WLAN nachschauen
  oder ein eigenes setzen. Ohne eigenes Passwort erzeugt der Pi bei der Installation einmal ein
  zufälliges (z.B. `k7m-qx3-dfa-9pt`, 12 Zeichen aus `/dev/urandom`) und behält es. Gespeichert ist es
  nur auf dem Pi in `/var/lib/pynth-wifi/hotspot-psk` (nur root), nicht im Repo. Ändert man es,
  während man über den Hotspot verbunden ist, startet der Hotspot neu: Tablet danach mit dem neuen
  Passwort verbinden. Vergessen? Im Heim-WLAN in der Web-UI ablesen, oder am Pi
  `sudo /usr/local/sbin/pynth-wifi psk`.
* Hotspot und WLAN-Client gleichzeitig kann der Onboard-Chip des Pi nicht zuverlässig, deshalb
  wird umgeschaltet. Mit einem zweiten USB-WLAN-Stick ginge beides parallel.

Technik: `deploy/pynth-wifi` (läuft als root) mit NetworkManager/`nmcli`. Als Dienst
`pynth-wifi.service` überwacht es das WLAN. Die Web-UI (Benutzer `pynth`) darf per sudo nur
`pynth-wifi scan|connect|hotspot|known|rescan|psk|setpsk` aufrufen (`/etc/sudoers.d/pynth-wifi`). Das Skript liegt
nach der Installation in `/usr/local/sbin`, also nicht im Repo-Ordner, den `pynth` ändern kann.

**Einmalig einrichten** (als `pi`):

```bash
sudo -u pynth git -C /home/pynth/pynth pull
sudo bash /home/pynth/pynth/deploy/install-wifi.sh
sudo systemctl restart pynth
```

Das installiert avahi (pynth.local) und iw, setzt den Hostnamen auf `pynth`, legt das
Hotspot-Profil an und startet den Wächter. Das Heim-WLAN bleibt unverändert. Ändert ein späteres
Update `deploy/pynth-wifi`, das Installationsskript einfach erneut ausführen.

**Wenn etwas schiefgeht:**

* Logs: `journalctl -u pynth-wifi -f`
* Wächter aus (Hotspot startet nicht mehr): `sudo systemctl disable --now pynth-wifi`
* Hotspot sofort beenden: `sudo nmcli con down pynth-hotspot`
* Alles entfernen: `sudo bash /home/pynth/pynth/deploy/install-wifi.sh --uninstall`
* Kein Zugang per WLAN mehr: per Hotspot „pynth“ verbinden und `ssh pi@10.42.0.1`, oder LAN-Kabel,
  oder Tastatur/Bildschirm am Pi. Gespeicherte WLANs: `nmcli con show`, WLAN neu verbinden:
  `sudo nmcli dev wifi connect "<SSID>" password "<Passwort>"`.

## Ausschalten, Neustart und Update aus der Web-UI

In der Detail-Ansicht unter **System** stehen der laufende Stand (Commit, Datum, PR) und die
IP-Adressen des Pi. „⏻ Ausschalten“ sichert den aktuellen Sound, schaltet alle
Noten aus und fährt den Pi sauber herunter (statt Stecker ziehen, schont die SD-Karte). Wenn die
grüne LED aus ist (ca. 20 s), Stecker ziehen (mit PiSugar-Akku geht der Strom von selbst aus, siehe „Akku“). „Pi neu starten“ geht genauso, die Seite lädt danach
von selbst neu.

Einmal am Pi einrichten (als `pi`, auch nach Updates, die `deploy/pynth.service` ändern):

```bash
sudo bash /home/pynth/pynth/deploy/install-system.sh
sudo systemctl restart pynth
```

Das Skript kopiert die Dienst-Datei, legt eine sudo-Regel an, die dem Benutzer `pynth` genau
`systemctl --no-block poweroff`, `... reboot` und `... restart pynth.service` erlaubt, sonst nichts
(`deploy/pynth-system.sudoers`), und fragt beim ersten Mal nach einer **PIN** für das Update.
Rückgängig: `... install-system.sh --uninstall`. Neue PIN: `... install-system.sh --pin`.
Achtung: Ausschalten kann jeder im selben WLAN (oder im Hotspot), es gibt keine Anmeldung.

**Update per Knopf** (System → Update): PIN eingeben, „Update holen + neu starten“. Pynth macht
`git pull --ff-only origin main` (als `pynth`, ohne sudo), zeigt die neuen Änderungen, übersetzt
einen geänderten C-Kern gleich mit und startet sich dann neu; die Seite lädt von selbst neu.
Ist nichts Neues da, startet nichts neu. Klappt der Pull nicht (kein Internet, lokale Änderungen,
Pi nicht auf `main`), steht der Fehler in der UI und es wird nicht neu gestartet. Ist
`requirements.txt` anders als bei der letzten Installation, installiert Pynth vor dem Probelauf
die Pakete selbst (`pip install -r requirements.txt` in der venv, als `pynth`; schon passende
Pakete bleiben, wie sie sind). Klappt das nicht (z.B. kein Internet), geht das Repo zurück wie bei
einem kaputten Probelauf. Ändert ein Update die Dienst-Datei, die sudo-Regel oder das WLAN-Skript,
steht dabei, was man per SSH noch ausführen muss. Die PIN ist nur als Hash in `pin.json` gespeichert (nicht im Repo); nach
5 falschen Versuchen ist das Update 5 Minuten gesperrt. Das sudo-Passwort geht nie über den Browser.

**Rückweg, wenn ein Update kaputt ist** (#62), in zwei Stufen:
1. Vor dem Neustart rendert der neue Stand einmal eine kurze Demo (`python -m pynth --render`).
   Klappt das nicht (Importfehler, C-Kern lässt sich nicht übersetzen, Absturz) oder schon vorher
   die Installation neuer Python-Pakete nicht, geht das Repo
   sofort zurück auf den alten Commit, Pynth läuft ohne Neustart weiter, der Fehler steht in der UI.
2. Nach dem Neustart muss der neue Stand „spielbereit“ melden (wie die Status-LED, an systemd per
   `Type=notify`). Stürzt er zweimal ab oder hängt länger als 180 s, setzt
   `/usr/local/lib/pynth/update_guard.py` (aus `deploy/update_guard.py`, läuft vor jedem Start,
   liegt außerhalb des Repos) das Repo auf den alten Commit zurück. Die UI meldet das beim nächsten
   Öffnen von System → Update. Dafür braucht es keine weiteren sudo-Rechte.

Wer per SSH auf einen Commit **vor** diesem Rückweg zurückgeht, muss die alte Dienst-Datei
nehmen (ohne `Type=notify`), sonst beendet systemd Pynth nach 180 s.

**Schutz gegen fremde Webseiten:** Die Web-UI hat keine Anmeldung. Damit eine beliebige Webseite,
die auf einem Handy im selben WLAN offen ist, den Pi nicht ausschalten oder ins falsche WLAN hängen
kann, nimmt Pynth Befehle (POST) nur als JSON und nur von der eigenen Seite an, und antwortet nur
unter bekannten Namen: jede IP-Adresse, `localhost`, `pynth.local`, `pynth.home` und der Rechnername
mit üblichen Heimnetz-Endungen (z.B. `pynth.fritz.box`, `pynth.lan`). Ein anderer Name ergibt
„403 unbekannter Name“; dann mit `--allow-host <name>` starten (in `deploy/pynth.service` an
`ExecStart` anhängen).

## Diagnose: Web-UI langsam?

In der Web-UI unten die Karte **System** aufklappen, Abschnitt **Diagnose** (alle 2 s neu):

- **Python-Verzögerung** hoch (max über ~50 ms): der Pi ist zu beschäftigt, der Web-Server kommt
  nicht dran. Meist zusammen mit hoher Audio-Last (z.B. viele Stimmen, Analog, Hall).
- **Hänger** im Browser hoch, Pi-Werte normal: das Handy/Tablet ist überlastet, nicht der Pi.
- **GEDROSSELT / UNTERSPANNUNG**: Pi zu heiß bzw. Netzteil zu schwach.
- **Offene Browser-Verbindungen** mehr als 2: alte Tabs auf anderen Geräten schließen.
- **Ping** im WLAN deutlich über 30 ms bei normaler Python-Verzögerung: Netz. Das WLAN-Stromsparen am Pi
  schaltet `deploy/pynth.service` ab (einmal `sudo bash deploy/install-system.sh`), dauerhaft für alle
  WLANs `sudo bash deploy/install-wifi.sh`.

Dieselben Werte gibt es als JSON unter `http://pynth.local:8080/api/diag` und jede Minute als
Zeile im Log, Warnungen sofort, wenn die Web-UI spürbar warten muss:

```bash
journalctl -u pynth --since "10 min ago" | grep -i -E "diagnose|langsam|underrun"
journalctl -u pynth -f          # live mitlesen (Strg+C beendet)
top -H -p $(pgrep -f "python -m pynth")   # CPU pro Thread (Audio, web, diag ...)
```

## Looper (Takte, BPM, Click)

Der Looper nimmt auf, **was** du spielst (Noten, Anschlag, Sustain-Pedal), nicht den Klang.
Beim Abspielen laufen die Noten wieder durch die Engine, daher wirken alle Regler live auf
die Schleife (Filter, Hüllkurve, LFO, Effekte …). Kostet praktisch keine CPU.

Die Schleife ist immer eine feste Anzahl **Takte** (4/4) lang, im Tempo **BPM**.

| Taste | leer / gestoppt | wartet auf Ton | Aufnahme | Wiedergabe | Overdub |
|---|---|---|---|---|---|
| **Record** | wartet auf den ersten Ton, mit ihm startet die Aufnahme (alte Schleife wird dann ersetzt) | abbrechen | weiter aufnehmen (Overdub) | Overdub: dazuspielen | Overdub fertig |
| **Stop** | – | abbrechen | fertig (Schleife bleibt) | aus | aus |
| **Play** | Schleife von vorn (leer: nur Click) | abbrechen + abspielen | fertig, läuft im Takt weiter | von vorn | Overdub fertig |
| **Vor / Zurück** | Takt dazu / weg (1–32) | | | | |

* Kein Vorzähler: nach Record wartet der Looper, bis du den ersten Ton spielst (auch vom Arp).
  Dieser Ton ist die Eins von Takt 1. Die Aufnahme läuft genau über alle Takte, danach spielt
  die Schleife von selbst weiter. Overdub startet wie bisher sofort im laufenden Takt.
* **Ohne Vorzähler**: Play bei leerem Looper startet nur den Click, Record nimmt dann sofort im
  Takt auf (Overdub).
* **Takte** (Vor/Zurück am Controller, „Takt −/+“ in der Web-UI): auch während die Schleife läuft.
  Weniger Takte löschen nichts: die Noten dahinter sind stumm und kommen mit mehr Takten wieder.
* **BPM** (Regler „Looper → BPM“, per „L“ auf einen Knob legbar): ändert das Tempo, auch während
  die Schleife läuft, die Noten bleiben auf ihren Schlägen und die Tonhöhe gleich. Der Bereich
  des Reglers ist in der Looper-Karte einstellbar („BPM-Regler von … bis …“, 30–300, Standard
  60–180: am Knob etwa 1 BPM pro Schritt) und wird in `state.json` gespeichert. Ein Knob, der
  vorher auf dem alten „Tempo“ (×) lag, steuert jetzt BPM.
* **Sync mit MIDI-Clock** (Looper → Sync: intern / MIDI-Clock / Master): Tempo kommt von einer
  Drum-Machine o.ä., die MIDI-Clock schickt (z.B. an den MIDI-In der Soundkarte; pynth hört auf
  allen MIDI-Eingängen). Das Tempo wird über zwei Schläge geglättet, der BPM-Regler zeigt es
  gerundet. Start/Continue der Drum-Machine = Looper Play, Stop = Looper Stop. Der Looper bleibt
  im Takt: Play springt an die passende Stelle im Takt, kleine Abweichungen werden sanft
  nachgezogen. Record wartet auch hier auf den ersten Ton, die Schleife beginnt aber auf der
  Eins des Takts der Drum-Machine, in dem der Ton liegt (der Ton bleibt an seiner Stelle).
  Kommt er bis eine Sechzehntel vor der nächsten Eins, zählt er als „auf der Eins“ und die
  Aufnahme startet dort. Kommt keine Clock mehr, läuft er mit dem BPM-Regler weiter.
* **Pi als Master** (Sync: Master): pynth schickt selbst MIDI-Clock im Tempo des BPM-Reglers an
  die MIDI-Ausgänge, auch übers Netzwerk (alle oder einen, „MIDI-Clock senden an“ in der Looper-Karte, gemerkt in
  `midi_out.json`). Looper Play bzw. der erste Ton nach Record = Start, Stop = Stop; die Clock
  läuft auch bei gestopptem Looper weiter. Die Ticks hängen am Looper (inkl. Latenz der
  Soundkarte), damit Drum-Machine und Schleife auf derselben Eins bleiben. Noten werden (noch)
  nicht weitergeschickt.
* **Click** (Metronom): Klick auf jeden Schlag, die Eins höher und lauter. An/Aus und Lautstärke
  im Bereich „Looper“, beides per „L“ auf einen Knob legbar. Bis zum ersten Ton klickt nichts.
* **Quantisierung** (aus / 1/4 / 1/8 / 1/16) wirkt auf die ganze Schleife, auch auf schon
  Aufgenommenes, und lässt sich jederzeit ändern: gespeichert wird das Original-Timing, gespielt
  wird eine aufs Raster gerückte Fassung. Der Anschlag rückt aufs Raster, das Loslassen um
  denselben Betrag (die Notenlänge bleibt). „aus“ bringt das Original zurück. Live hört man
  sofort, was man spielt. Auf einem Knob ist das ein Stufenregler: ganz links = aus, dann 1/4,
  1/8, 1/16.
* BPM, Takte, Click und Quantisierung gehören nicht zum Klang: Preset laden/speichern lässt sie in Ruhe.
* Schleifen-Noten und Click werden sample-genau gesetzt (nicht nur am Anfang eines Audio-Blocks).
* Live gespielte und geloopte Noten haben getrennte Stimmen, gleiche Töne stören sich nicht.
  Alle teilen sich die 8 Stimmen.
* **Tasten am Controller**: Web-UI → Looper → "Tasten am Controller anlernen" (Record, Stop, Play,
  Takt +, Takt −): Feld anklicken, Taste drücken. Eine Taste, die vorher als Pad die Bank
  umgeschaltet hat, wird dabei als Pad entfernt. Tasten, die MIDI Machine Control (MMC-Sysex)
  senden, funktionieren ohne Anlernen (Vor = Takt +, Zurück = Takt −).
  Ein angeklicktes Feld wartet höchstens 60 s auf eine Taste, danach ist es wieder aus (sonst
  würde später eine Keyboard-Note angelernt). Ist eine Keyboard-Taste aus Versehen belegt, zeigt
  die MIDI-Zeile beim Drücken, wofür (z.B. „Note 62 ist als Looper-Taste „Takt +“ belegt“):
  Rechtsklick auf das Feld löst sie.
* **Live-Ansicht**: oben ein Looper-Streifen mit Record/Stop/Play, Position (Takt.Schlag), den
  vier Schlägen, einem Balken mit Takt-Strichen, Takte −/+, BPM, Click und Quantisierung
  (antippen schaltet um). Hochkant stehen die Einstellungen in einer Zeile darunter.
* Panic stoppt auch die Wiedergabe.
* Die Schleife bleibt über Neustart, Update und Ausschalten erhalten (`loop.json` in den
  Nutzerdaten, stromausfallsicher wie `state.json`). Gesichert wird, wenn sie sich ändert (alle 5 s
  geprüft und beim Ausschalten/Neustart); nach dem Start steht der Looper auf „bereit“, Play spielt sie.
  Wird beim Ausschalten gerade aufgenommen, bleibt die zuletzt fertige Schleife.

## Stimmen und Arpeggiator

* **Stimmen** (Detail-Ansicht): Modus poly (8 Stimmen) oder mono (eine Stimme, die zuletzt
  gedrückte Taste gewinnt, Loslassen springt zur noch gehaltenen zurück). Legato (nur mono):
  gebundene Noten schlagen die Hüllkurve nicht neu an. Glide 0–1 s: die Tonhöhe gleitet von der
  zuletzt gespielten Note, auch polyphon.
* **Arpeggiator** (Detail-Ansicht, „Arp“ auch im Looper-Streifen der Live-Ansicht): gehaltene
  Tasten laufen als Muster hoch / runter / hoch-runter / Zufall über 1–3 Oktaven, Teilung 1/4,
  1/8, 1/16 oder 1/8 triolisch, Gate 50 %. Tempo ist der BPM-Regler des Loopers; läuft der
  Looper, liegen die Schritte auf seinem Raster. Ein Regler „Arp“ mit aus / an / Hold, also
  reicht ein Knob. Hold: das Muster läuft nach dem Loslassen weiter, der nächste Akkord ersetzt
  es. Der Looper nimmt die Arp-Noten auf (was man hört). Alle Regler per „L“ auf einen Knob legbar.

## Dateien

```
pynth/__main__.py Kommandozeile (Optionen, --bench, --render, --midi-monitor), ruft app.py
pynth/app.py      baut alles zusammen und verdrahtet es (einziger Ort dafür), Hauptschleife
pynth/params.py   Parametermodell (einzige Quelle für Regler, IDs, Bereiche, Umbenennungen)
pynth/events.py   Event-Bus für Live-Meldungen an die Browser, alle Event-Namen
pynth/dsp.py      LFO, IIR-Filter, Hall, Bandecho (Schleifen im C-Kern)
pynth/fast.py     übersetzt pynth/_kernel.c (C-Kern) nach pynth/_build/ und lädt ihn per ctypes
pynth/engine.py   Ablauf pro Block: Events, LFO, Noise, Filter, Limiter
pynth/voices.py   Stimmen: Zuteilung, Hüllkurve, Analog-Drift, C-Kern-Aufruf
pynth/fx.py       Wärme, Lautstärke, Delay, Hall, Metronom
pynth/midi.py     MIDI-Eingang, Hotplug, MIDI-Monitor: Nachricht -> Controller / Direkt-Belegung
pynth/midiports.py MIDI-Portnamen: welche pynth öffnet, Anzeige, Netzwerk-MIDI (rtpmidid)
pynth/btmidi.py   Bluetooth-MIDI: suchen, koppeln, verbinden, vergessen (BlueZ per busctl/bluetoothctl)
pynth/midimap.py  Direkt-Belegung CC -> Regler (midi_map.json) und deren Learn („L“)
pynth/controller.py Knob-Bänke, Pads, Soft-Takeover, Mod-Rad, Looper-Tasten, Controller-Learn
pynth/ctrlconfig.py controller.json: Aufbau, Standardwerte, Laden
pynth/encoders.py Drehgeber-Einheiten (M5Stack 8-Encoder), je Einheit ein I2C-Bus: Abfrage-Thread, Belegung LAYOUT
pynth/nameentry.py Preset-Namen mit einem Drehknopf eingeben (Zeichen wählen, Vorschlag, Nachfrage)
pynth/buttons.py  Tasten: neuer Druck oder Loslassen? (momentary/toggle)
pynth/arp.py      Arpeggiator (Muster im Looper-Tempo)
pynth/looper.py   MIDI-Looper (Takte, Vorzähler, Overdub, Quantisierung, Click-Raster)
pynth/midiclock.py MIDI-Clock empfangen: Looper-Tempo und Start/Stop von der Drum-Machine
pynth/clockout.py Pi als Clock-Master: MIDI-Clock und Start/Stop an die MIDI-Ausgänge
pynth/recorder.py Mehrspur-Aufnahme (WAV pro Spur, Ringpuffer im Audio-Callback)
pynth/loopfile.py Looper-Schleife in loop.json sichern und beim Start laden
pynth/audiodev.py Audio-Ausgang: Soundkarte per Name wählen, merken (audio.json), umschalten
pynth/web.py      HTTP-API + SSE, liefert web/ aus
pynth/i18n.py     englische Texte der Web-UI (als /js/texts.js)
pynth/storage.py  stromausfallsicheres Speichern (Temp-Datei, .bak, backups/)
pynth/diag.py     Diagnose (Python-Verzögerung, Drosselung, Verbindungen)
pynth/battery.py  Akku (PiSugar 3): Ladestand, Warnung, Herunterfahren bei leerem Akku
pynth/leds.py     Status-LED (startet / spielbereit / Fehler)
pynth/system.py   Ausschalten / Neustart, IP-Adressen (sudo-Regel: deploy/install-system.sh)
pynth/update.py   Update aus der Web-UI: PIN, git pull, Probelauf, Rückweg, laufender Stand
pynth/wifi.py     WLAN-Status, Scan, Verbinden (für die Web-UI)
deploy/pynth-wifi Fallback-Hotspot + WLAN-Wechsel (root), install-wifi.sh richtet alles ein
deploy/update_guard.py Rückweg nach kaputtem Update (läuft vor jedem Start)
deploy/pynth-poweroff.sh PiSugar-Akku nach dem Herunterfahren abschalten (systemd-Shutdown-Hook, root)
deploy/install-fastboot.sh Pi schneller hochfahren (cloud-init und unnötige Dienste aus, --undo)
deploy/install-netmidi.sh Netzwerk-MIDI: rtpmidid installieren, deploy/rtpmidid.ini als Einstellung
                  (rtpmidid_asset.py wählt das passende Paket)
deploy/install-bluetooth.sh Bluetooth-MIDI: Funk an, kurzes Verbindungsintervall (btconf.py), --undo
pynth/presets.py  Preset-Format (JSON), Start-Presets + eigene Presets
pynth/datadir.py  Ordner für Nutzerdaten (~/pynth-data), einmaliger Umzug aus dem Repo
pynth/gitutil.py  git im Checkout aufrufen (Update, Presets wiederherstellen)
tests/            pytest (siehe Tests)
docs/reviews/     Wartbarkeits-Checks (Reports und Refactoring-Plan)
web/index.html    Web-UI: Seite (Markup), app.css, js/*.js (klassische Skripte, ohne Build)
presets/*.json    Start-Presets
```

## Tests

```bash
pip install -r requirements-dev.txt     # numpy + pytest, mehr braucht es nicht
python -m pytest -q
```

Läuft ohne Soundkarte und MIDI, auch auf GitHub bei jedem PR (`.github/workflows/tests.yml`).
Abgedeckt: Looper-Szenarien (Aufnahme, Overdub, Quantisierung, Takte, Pedal, keine hängenden
Noten), Looper-Datei, Arpeggiator, Stimmen (Mono/Legato/Glide), Controller-Learn und
Soft-Takeover, Presets und alte Formate, stromausfallsicheres Speichern, Umzug der Nutzerdaten,
Web-API (Schutz, Routen, Keep-Alive), Web-JS, Übersetzungen, WLAN, Update-Rückweg, Threads
und Locks, C-Kern, und ein **Golden-Render**: ein fester
Demo-Klang, dessen Lautheitsverlauf sich nicht ändern darf. Klang absichtlich geändert:
`PYNTH_UPDATE_GOLDEN=1 python -m pytest tests/test_engine.py` und die neue
`tests/golden_render.json` mit committen.

## Ideen für später

Pro-Stimme-Filter mit Filter-Hüllkurve · Keytracking · zweiter LFO / Mod-Matrix ·
Feedback an LED-Ring-Controller beim Preset-Wechsel · Mistral-Agent für Presets
(braucht nur `POST /api/param` bzw. ein Preset-JSON).
