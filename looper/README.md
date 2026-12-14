# Looper fuers iPad (Prototyp)

Kleiner Looper als Webseite, gebaut fuer ein altes iPad Air 1 (iOS 12, Safari).
Unabhaengig von pynth: nur drei Dateien (`index.html`, `looper.js`, `looper.css`)
und ein winziger Server (`serve.py`, nur Python-Standardbibliothek).

## Bedienung (fuer Kinder)

| Knopf | was passiert |
|---|---|
| grosser roter Knopf **Aufnehmen** | wartet auf den ersten Ton, dann laeuft die Aufnahme von selbst los |
| derselbe Knopf **Schleife** | Aufnahme beenden, Schleife spielt sofort |
| derselbe Knopf **Dazu spielen** / **Fertig** | neue Ebene drueber spielen (Overdub) und wieder beenden |
| **Stopp** / **Abspielen** | Schleife anhalten oder von vorn starten |
| **Zurueck** | letzte Ebene entfernen |
| **Loeschen** (1 s halten) | alles weg, von vorn |

Die Punkte unten zeigen die Ebenen. Das Zahnrad oben rechts: Startschwelle
(weisser Strich im Pegel), Verzoegerungsausgleich fuer Overdubs, Mithoeren.

Ton: am besten ein Headset/TRRS-Kabel in die Kopfhoererbuchse (Mono-Mikrofoneingang),
dann hoert man die Schleife im Kopfhoerer/Lautsprecher daran. Mit dem eingebauten
Mikrofon und Lautsprecher nimmt das Mikrofon die Schleife mit auf (Echo beim Overdub).

## Auf dem Laptop starten

Safari gibt das Mikrofon nur ueber **https** frei. `http://192.168.x.y:8000` laedt die
Seite, aber das Mikrofon bleibt aus (die Seite sagt das dann auch). Zwei Wege:

### A) Cloudflare-Tunnel (am einfachsten, kein Zertifikat)

```sh
cd looper
python3 serve.py                                # Terminal 1: http://localhost:8000
cloudflared tunnel --url http://localhost:8000  # Terminal 2
```

`cloudflared` gibt eine Adresse wie `https://irgendwas-zufaellig.trycloudflare.com` aus.
Die im iPad-Safari oeffnen, **Los geht's** tippen, Mikrofon erlauben. Fertig.

`cloudflared` installieren: macOS `brew install cloudflared`, Windows
`winget install --id Cloudflare.cloudflared`, Linux siehe
<https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/>.
Kein Konto noetig. Die Adresse ist oeffentlich, aber zufaellig, und aendert sich bei jedem Start.
Der Ton geht nicht durch den Tunnel, nur die Webseite: aufgenommen und gespielt wird im iPad.

Falls das iPad die Seite nicht oeffnet (Zertifikatsfehler auf sehr altem iOS), Weg B nehmen.

### B) Im WLAN mit mkcert (ohne Internet)

Einmal einrichten:

```sh
brew install mkcert                    # oder: https://github.com/FiloSottile/mkcert
mkcert -install                        # eigene kleine Zertifizierungsstelle (CA) anlegen
cd looper
mkcert -cert-file cert.pem -key-file key.pem 192.168.1.23 localhost   # IP des Laptops eintragen
mkcert -CAROOT                         # zeigt den Ordner mit rootCA.pem
```

Die CA dem iPad beibringen (einmalig):

1. `rootCA.pem` aus dem `mkcert -CAROOT`-Ordner aufs iPad bringen (AirDrop oder per Mail,
   in Safari oeffnen, nicht in einer anderen App). iOS fragt nach dem Profil: **Zulassen**.
2. **Einstellungen > Allgemein > Profile** > Profil **Installieren**.
3. **Einstellungen > Allgemein > Info > Zertifikatsvertrauenseinstellungen**: den Schalter
   fuer die mkcert-CA **einschalten**. Ohne diesen Schritt geht es nicht.

Dann:

```sh
python3 serve.py --https               # https://192.168.1.23:8443/
```

Aendert sich die IP des Laptops, Schritt `mkcert -cert-file ...` mit der neuen IP wiederholen.
`cert.pem` und `key.pem` liegen nur lokal (`.gitignore`).

Ein selbst signiertes Zertifikat ohne CA (nur "Trotzdem fortfahren") reicht in iOS-Safari
meist nicht fuer das Mikrofon. Darum die CA wie oben.

### Spaeter: auf dem Hetzner-Server

Die drei Dateien einfach statisch ausliefern, z. B. mit Caddy (holt das Zertifikat selbst):

```
looper.example.org {
    root * /srv/looper
    file_server
}
```

## Technik (warum es auf iOS 12 laeuft)

- `webkitAudioContext` als Rueckfall, **ScriptProcessorNode** statt AudioWorklet.
- Ein einziger ScriptProcessor liest das Mikrofon und spielt die Schleife: Aufnahme und
  Wiedergabe zaehlen dieselben Samples, Ebenen liegen genau uebereinander.
- Audio startet im `touchend` des Start-Knopfs (iOS gibt Audio nur bei einem Tipp frei).
- Kein `?.`, `??`, keine Module, nur `var`/`function`.
- Overdub-Ausgleich: was im Eingang ankommt, wird um die Umlaufverzoegerung frueher in die
  Schleife geschrieben (Standard: 2 Bloecke + 30 ms, im Zahnrad einstellbar). Klingt eine
  neue Ebene zu spaet, den Wert erhoehen; zu frueh, verringern.
- Hoechstens 45 s Schleife, 8 Ebenen (danach werden die zwei aeltesten zusammengelegt),
  damit das iPad Air 1 mit 1 GB Speicher nicht in Not kommt.
- Bekannter iOS-Fehler (Kontext 48 kHz, Hardware 44,1 kHz, Ton verzerrt): wird beim Start
  abgefangen. Klingt es trotzdem komisch, Seite neu laden. Die Abtastrate steht im Zahnrad.
