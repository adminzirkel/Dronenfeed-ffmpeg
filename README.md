# Dronenfeed-ffmpeg (`dronesim`)

Simulierter **Drohnen-Videofeed in Endlosschleife** mit eingebetteten Metadaten zu **Position,
Fluglage, Kamerablickwinkel und Sichtkegel**. Der Feed wird als standardkonformer
**MPEG-TS-Stream (H.264 + KLV nach MISB ST 0601 / ST 1402)** ausgegeben und lässt sich überall
dort einbinden, wo FFmpeg einen Stream öffnen kann (`ffmpeg -i udp://…`, `ffplay`, OpenCV,
GStreamer, eigene Software).

- Video: synthetische Luftbildansicht (Felder, Wald, Wasser, Straßen, Ortschaft, Zielmarke,
  100-m-Raster), die mit **demselben Kameramodell** gerendert wird wie die Metadaten. Was die KLV
  als Bildmitte oder Bildecke meldet, ist im Bild genau dort zu sehen.
- **Realistische 3D-Szene** aus amtlichen Geodaten: echte Luftbilder, Geländemodell und
  3D-Gebäudemodell, z. B. ein Kreisflug um den **Havelberger Dom** (`-s havelberg`).
- Metadaten pro Frame: Sensorposition (WGS84), Höhe, Heading/Pitch/Roll, relative
  Gimbal-Winkel, horizontaler und vertikaler Bildwinkel, Bildmittelpunkt am Boden, Schrägentfernung
  und die **vier Eckpunkte des Sichtkegels am Boden**.
- **Framegenau:** Jedes KLV-Paket trägt exakt den PTS seines Videoframes (synchrones KLV nach
  ST 1402).
- **Nahtlose Schleife:** Flugbahn, Gimbal-Schwenk und Zoom sind periodisch, und die Schleife hat
  eine ganze Zahl von Frames. Zeitstempel laufen weiter.
- Zusätzlich optional: JSON-Telemetrie per UDP oder als Datei (mit expliziten
  Sichtkegel-Strahlen und GeoJSON-Polygon) sowie rohe KLV-Pakete per UDP.
- **Eingebauter RTSP-Server** (`rtsp://…:554/drone`): Video und Metadaten zusammen, für mehrere
  Clients gleichzeitig, per TCP oder UDP. Ein externer RTSP-Server ist nicht nötig.
- Weitere Ausgaben: UDP (Unicast/Multicast), Datei, stdout und über FFmpeg nach SRT, TCP, RIST usw.

![Szenario havelberg: Kreisflug um den Havelberger Dom aus echten Geodaten](docs/beispiel_havelberg.jpg)

![Szenario orbit: synthetische Landschaft mit HUD und Minikarte (Sichtkegel in Cyan)](docs/beispiel_orbit.jpg)

## dronebridge: Ausgaben für SitaWare HQ (in Arbeit)

`dronebridge` ist die Weiterentwicklung (Arbeitsplan in `CLAUDE.md`, Stand in
[docs/phasen.md](docs/phasen.md)). Ziel: Video und Position einer Drohne so ausgeben, dass SitaWare HQ
beides anzeigt. Welche Schnittstelle SitaWare HQ annimmt, ist noch offen. Deshalb gibt es mehrere
Ausgabe-Module, die in `config.toml` einzeln mit `enabled = true/false` geschaltet werden und
parallel laufen. Quelle ist vorerst der Simulator.

| Modul | Inhalt | Standard-Adresse |
|---|---|---|
| `rtsp_mp2t` (an) | RTSP, MPEG-TS mit H.264 + KLV | `rtsp://<IP>/drone` |
| `rtsp_h264` (an) | RTSP, nur H.264-Video (wie eine IP-Kamera), gleicher Port 554 | `rtsp://<IP>/drone-h264` |
| `rtmp_video` (an) | RTMP, nur Video | `rtmp://<IP>/live/drone` |
| `udp_ts_klv` | MPEG-TS mit KLV per UDP (UDP-Feed-Driver, Unicast/Multicast) | `udp://<Ziel>:12345` |
| `cot` | Cursor on Target (XML): Position, Kamerarichtung, Sichtfeld-Polygon | `udp://<Ziel>:6969` |
| `srt` | MPEG-TS mit KLV über SRT | `srt://<IP>:9000` |
| `json_udp` / `klv_udp` | Telemetrie als JSON bzw. rohes KLV per UDP | `udp://<Ziel>:6000` / `:6001` |

SitaWare HQ nimmt laut Rückmeldung Feeds per RTSP (554), RTMP (1935) und UDP-Feed-Driver (12345) an;
das sind die ersten vier Zeilen. Standardszenario ist `orbit` (künstliche Landschaft, ohne Geodaten,
offline).

```
dronebridge outputs          # aktive Ausgaben und Adressen
dronebridge run              # startet alle aktiven Ausgaben laut config.toml
dronebridge selftest --all   # alle Ausgaben gleichzeitig starten, prüfen, Ergebnisblatt schreiben
```

Der Selbsttest prüft jede Ausgabe als Empfänger (Video dekodierbar, KLV gültig, KLV-Zeitstempel =
Video-Zeitstempel, Position plausibel) und schreibt `selftest-ergebnis.md`. Darin sind leere Spalten
für den Test in SitaWare HQ („Bild? / Position auf Karte? / Bemerkung“), die von Hand ausgefüllt
werden.

Keine Ausgabe hat eine Anmeldung: Zugriff per Firewall begrenzen. Einzelheiten zu jedem Modul, zu
Ports und zum Empfang mit ffplay/VLC: [docs/ausgaben.md](docs/ausgaben.md). Offene Fragen:
[docs/offene-punkte.md](docs/offene-punkte.md). Lizenzen: [docs/lizenzen.md](docs/lizenzen.md).

## Als Anwendung starten (ohne Befehle)

Für Windows 11 und Linux Mint gibt es ein Installationsskript, das alles einrichtet und die
Anwendung **„Drohnenfeed“** ins Startmenü und auf den Desktop legt. Danach startet man den Feed wie
jedes andere Programm per Doppelklick.

![Die Anwendung Drohnenfeed](docs/anwendung.png)

**1. Herunterladen:** Unter [Releases](https://github.com/adminzirkel/Dronenfeed-ffmpeg/releases/latest)
die Datei `Drohnenfeed-<Version>.zip` herunterladen und an einen dauerhaften Ort entpacken, z. B.
`Dokumente\Drohnenfeed` bzw. `~/Drohnenfeed`. Der Ordner muss bleiben, die Anwendung läuft von dort.

**2. Einmalig installieren:**

| | Windows 11 | Linux Mint |
|---|---|---|
| Starten | Doppelklick auf **`install-windows.bat`** | Doppelklick auf **`install-linux.sh`** und **„Im Terminal ausführen“** wählen |
| Was passiert | installiert bei Bedarf Python und FFmpeg (über winget), richtet die Python-Umgebung ein | installiert bei Bedarf `ffmpeg`, `python3-venv` und `python3-tk` (fragt dein Passwort ab), richtet die Python-Umgebung ein |
| Port 554 | ohne Zusatzschritt | wird nur für die Drohnenfeed-Umgebung freigegeben (eigene Kopie des Python-Interpreters, `setcap`) |
| Ergebnis | „Drohnenfeed“ im Startmenü und auf dem Desktop | „Drohnenfeed“ im Startmenü (Multimedia) und auf dem Schreibtisch |

Unter Linux Mint steht „Im Terminal ausführen“ nicht zur Auswahl? Dann Rechtsklick auf die Datei →
*Eigenschaften* → *Zugriffsrechte* → „Der Datei erlauben, sie als Programm auszuführen“.

**3. Starten:** „Drohnenfeed“ im Startmenü oder auf dem Desktop öffnen. Der Feed (Szenario
Havelberger Dom) startet automatisch.

Aufbau des Fensters (dunkle Darstellung für Lagezentren, oben rechts auf hell umschaltbar):

- **Kopfleiste:** Zustand des Feeds (z. B. „LÄUFT · 1 Verbindung“), **Start/Stopp**, Tag/Nacht,
  Hilfe.
- **Ausgaben:** eine Karte je Ausgabeweg mit Schalter (ein/aus), Inhalt (VIDEO, KLV, POSITION),
  Adresse mit Kopier-Knopf, Zahnrad für Einstellungen (Ziel-IP des SitaWare-Rechners, Port, Modus),
  Fragezeichen für die Erklärung und Status (läuft, bereit, Fehler). Schalter lassen sich nur im
  gestoppten Zustand ändern und gelten beim nächsten Start. Darüber der Hinweis „Erste Schritte“.
- **Quelle:** Szenario, Auflösung, Telemetrie im Bild, Bindeadresse, automatischer Start,
  Darstellung, `config.toml` öffnen.
- **Selbsttest:** prüft die eingeschalteten Ausgaben auf eigenen Testadressen (stört den laufenden
  Feed nicht), zeigt das Ergebnis als Tabelle und öffnet das Ergebnisblatt `selftest-ergebnis.md`.
- **Protokoll:** Meldungen des Feeds, z. B. beim ersten Start „Lade Geodaten …“ (etwa 1 Minute).
- **Hilfe:** Kurzanleitung, Erklärung jeder Ausgabe („In SitaWare HQ testen“), Netzwerk und
  Firewall, Probleme lösen, Tastenkürzel.

Hilfe gibt es auch direkt am Element: Mit der Maus auf einem Bedienelement verweilen zeigt eine
kurze Erklärung. **F1** öffnet die Hilfe zum aktuellen Bereich, **F5** startet oder stoppt den Feed.

![Hilfe in der Anwendung](docs/anwendung-hilfe.png)

Alle Einstellungen stehen in `config.toml` im Programmordner. Die Anwendung ändert dort nur einzelne
Werte, Kommentare bleiben erhalten.

Fenster schließen beendet den Feed. Beim ersten Start unter Windows fragt die Firewall nach:
„Zugriff zulassen“ wählen, damit andere Rechner den Stream erreichen. Ohne Internet beim allerersten
Start läuft ersatzweise die künstliche Landschaft. Sobald die Geodaten einmal geladen sind, geht es
auch offline.

Erneutes Ausführen des Installationsskripts aktualisiert die Installation, z. B. nach einem neuen
Download.

## Schnellstart (Kommandozeile)

Voraussetzungen: Python ≥ 3.10 und `ffmpeg` im `PATH` (z. B. `sudo apt install ffmpeg` oder
`brew install ffmpeg`). FFmpeg dient nur als H.264-Encoder (siehe
[Wird FFmpeg benötigt?](#wird-ffmpeg-benötigt)).

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q

# Feed starten. Standard: Havelberger Dom (3D, braucht ".[geo]"), RTSP auf Port 554, 1280x720 @ 25 fps, endlos
dronesim stream

# In einem zweiten Terminal ansehen und die Metadaten mitlesen
ffplay -rtsp_transport tcp rtsp://127.0.0.1/drone
dronesim decode rtsp://127.0.0.1/drone --compact

# Desktop-Anwendung mit Fenster
dronesim gui
```

Oder per UDP mit der künstlichen Landschaft:

```bash
dronesim stream -s orbit -o udp://127.0.0.1:5000
ffplay -fflags nobuffer -flags low_delay udp://127.0.0.1:5000
```

Beenden mit `Strg+C`. FFmpeg wird dabei sauber abgeschlossen.

## Windows (Kommandozeile)

Am einfachsten geht es mit `install-windows.bat`, siehe [Als Anwendung starten](#als-anwendung-starten-ohne-befehle).
Hier die Variante von Hand. Nicht selbst unter Windows getestet (die Entwicklung lief unter Linux).
Der Code ist plattformneutral, und die Windows-Besonderheiten sind berücksichtigt (Strg+C,
Port-Sperre, Schriftart, keine Konsolenfenster aus der Anwendung).

**1. Einmalig installieren** (PowerShell oder Eingabeaufforderung, danach ein *neues* Fenster öffnen):

```powershell
winget install Python.Python.3.13
winget install Gyan.FFmpeg
winget install Git.Git
```

**2. Projekt holen:**

```powershell
git clone https://github.com/adminzirkel/Dronenfeed-ffmpeg.git
cd Dronenfeed-ffmpeg
```

Alternativ unter [Releases](https://github.com/adminzirkel/Dronenfeed-ffmpeg/releases/latest) die ZIP
herunterladen und entpacken.

**3. Starten:** Doppelklick auf **`start-windows.bat`**. Das startet den Feed ohne Fenster in der
Eingabeaufforderung. Beim ersten Start richtet das Skript die Python-Umgebung ein, danach läuft der
Feed unter `rtsp://<IP-dieses-PCs>/drone` (Port 554). Optionen hängst du einfach an, z. B.
`start-windows.bat -s patrol --width 1920 --height 1080`.

Oder von Hand (ohne Aktivieren der venv, das umgeht PowerShell-Skriptsperren):

```powershell
py -3 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\dronesim stream -o rtsp://0.0.0.0/drone
.venv\Scripts\dronesim stream -s havelberg -o rtsp://0.0.0.0/drone   # Havelberger Dom (3D)
.venv\Scripts\python -m pytest -q          # optional: Tests
```

**4. Firewall:** Beim ersten Start fragt die Windows-Firewall nach, ob Python Netzwerkzugriff
erhalten soll. Wähle „Zulassen“, mindestens für private Netzwerke. Alternativ in einer
Administrator-PowerShell:

```powershell
New-NetFirewallRule -DisplayName "dronesim RTSP" -Direction Inbound -Protocol TCP -LocalPort 554 -Action Allow
```

Diese Regel öffnet nur TCP 554. Clients sollten dann `-rtsp_transport tcp` verwenden (RTP über UDP
nutzt zusätzlich wechselnde UDP-Ports).

**5. Ansehen**, am selben PC oder von einem anderen Rechner im Netz. dronesim zeigt beim Start die
Netzwerkadresse an, sonst hilft `ipconfig`:

```powershell
ffplay -rtsp_transport tcp rtsp://127.0.0.1/drone
ffplay -rtsp_transport tcp rtsp://192.168.1.20/drone
```

Beenden mit **Strg+C**. Unter Windows braucht Port 554 keine Administratorrechte. Ist der Port
schon belegt (etwa durch eine andere Kamera- oder RTSP-Software), meldet dronesim das.

## Funktionsweise

```
 Simulator ──► Renderer ──rgb24──► ffmpeg (libx264, MPEG-TS) ──TS──► KLV-Injector ──TS+KLV──► Ausgaben
  (Flugbahn,     (Bodenansicht,                                       (fügt pro Frame          UDP / Datei /
   Gimbal,        HUD, Minikarte)                                      ST-0601-KLV mit          stdout / SRT …
   Sichtkegel) ──────────────────────── KLV (ST 0601) ───────────────► gleichem PTS ein)
```

FFmpeg übernimmt die H.264-Kodierung und das MPEG-TS-Muxing des Videos. Die KLV-Pakete werden
danach direkt in den Transportstream eingefügt: als eigener Metadaten-Stream in der PMT
(`stream_type 0x15`, Metadata-Descriptor `KLVA`) und mit jeweils dem PTS des zugehörigen
Videoframes. Warum nicht FFmpeg selbst? Siehe [FFmpeg und KLV](#ffmpeg-und-klv).

## RTSP

```bash
dronesim stream -o rtsp://0.0.0.0:554/drone
# [dronesim] RTSP-Server läuft: rtsp://127.0.0.1/drone  (im Netzwerk: rtsp://192.168.1.20/drone)
```

`-o rtsp://ADRESSE:PORT/PFAD` startet einen **eingebauten RTSP-Server**. Die Adresse ist die, auf
der dronesim lauscht: `0.0.0.0` für alle Netzwerkschnittstellen (der Feed ist dann über die IP des
Rechners erreichbar), `127.0.0.1` nur für den eigenen Rechner. Ohne Portangabe gilt der
RTSP-Standardport **554**. Clients öffnen die angezeigte URL (`rtsp://IP/drone` entspricht
`rtsp://IP:554/drone`):

| Client | Aufruf |
|---|---|
| FFmpeg / ffplay | `ffplay -rtsp_transport tcp rtsp://HOST/drone` |
| Metadaten über FFmpeg | `ffmpeg -rtsp_transport tcp -i rtsp://HOST/drone -map 0:d -c copy -f data pipe:1` |
| OpenCV | `cv2.VideoCapture("rtsp://HOST/drone", cv2.CAP_FFMPEG)` |
| dronesim | `dronesim decode rtsp://HOST/drone` |

```
$ ffprobe -rtsp_transport tcp rtsp://127.0.0.1/drone
Input #0, rtsp, from 'rtsp://127.0.0.1/drone':
  Program 1
  Stream #0:1: Video: h264 (High) ([27][0][0][0] / 0x001B), yuv420p(progressive), 640x360, 25 fps
  Stream #0:0: Data: klv (KLVA / 0x41564C4B)
```

### Port 554 unter Linux

Ports unter 1024 dürfen unter Linux nur mit besonderen Rechten geöffnet werden. Ohne diese Rechte
bricht dronesim mit einer erklärenden Meldung ab. Lösungen (eine genügt):

```bash
# a) dem Python-Interpreter der venv einmalig das Recht geben, Ports < 1024 zu öffnen
sudo setcap cap_net_bind_service=+ep "$(readlink -f .venv/bin/python)"
# b) systemweit erlauben (bis zum Neustart; dauerhaft über /etc/sysctl.d/)
sudo sysctl net.ipv4.ip_unprivileged_port_start=554
# c) als root starten (nicht empfohlen) oder per Docker/Firewall von 554 auf 8554 weiterleiten
```

Unter Windows ist das nicht nötig, unter macOS ab 10.14 in der Regel auch nicht. Die Firewall muss eingehende Verbindungen
auf TCP 554 erlauben. Für RTP über UDP zusätzlich die vom Server gewählten UDP-Ports, oder die Clients
nutzen `-rtsp_transport tcp`. Dann reicht TCP 554 allein.

### Details

- **Transport-Inhalt:** Der komplette MPEG-TS (H.264 + synchrones KLV) wird als *MP2T über RTP*
  übertragen (RFC 2250, Payload-Typ 33). Getrennte RTP-Spuren für H.264 und KLV (RFC 6597) sind keine
  Option, weil FFmpegs RTSP-Client KLV über RTP nicht entpacken kann. Mit MP2T bekommt jede
  FFmpeg-basierte Software Video *und* Metadaten, bildgenau wie über UDP.
- **Transport-Protokoll:** RTP über TCP (interleaved, `-rtsp_transport tcp`, robust bei Firewalls
  und NAT) oder über UDP (Unicast). FFmpeg probiert ohne Angabe zuerst UDP.
- Beliebig viele Clients gleichzeitig. Ein neuer Client bekommt PAT/PMT und den Stream ab dem
  nächsten Keyframe (≤ 1 s, siehe `--gop`). Er startet damit ohne Decoderfehler und ohne zusätzliche
  Latenz.
- Der Feed läuft unabhängig davon, ob Clients verbunden sind. Ein zu langsamer Client wird
  getrennt, die anderen laufen weiter.
- **Keine Authentifizierung.** Für den Einsatz außerhalb eines vertrauenswürdigen Netzes deshalb
  per Firewall absichern.
- RTSP lässt sich mit anderen Zielen kombinieren, z. B. `-o rtsp://0.0.0.0:554/drone -o mitschnitt.ts`.
- Nicht getestet habe ich bisher VLC, GStreamer und Videomanagement-Systeme. Prinzipiell
  unterstützen VLC und GStreamer MP2T über RTSP. Software, die per RTSP ausschließlich H.264-RTP
  akzeptiert, bekommt die Metadaten auf diesem Weg nicht. Für sie gibt es die JSON- oder
  KLV-Telemetrie per UDP.
- **RTMP (Port 1935) wird nicht unterstützt** (`rtmp://` wird mit einer Meldung abgelehnt): RTMP
  nutzt den Container FLV, und FLV kann keine KLV-Metadaten transportieren. Über RTMP käme nur das
  Video an.

## Wird FFmpeg benötigt?

Für die Simulation selbst nicht: Flugbahn, Kamera, Sichtkegel, Bild, Metadaten, das Einfügen der
KLV in den Transportstream und der RTSP-Server sind eigener Python-Code. FFmpeg wird nur als
**H.264-Encoder** gebraucht, also um die gerenderten Bilder zu komprimieren. Unkomprimiert hätte ein
720p-Feed mit 25 fps rund 550 Mbit/s, und RTSP-Clients erwarten ohnehin H.264.

### Stream anzeigen (Linux, z. B. Linux Mint)

| Player | Aufruf | Getestet |
|---|---|---|
| ffplay (Paket `ffmpeg`) | `ffplay -rtsp_transport tcp -fflags nobuffer -flags low_delay -framedrop rtsp://IP/drone` | ✅ |
| mpv | `mpv --profile=low-latency --rtsp-transport=tcp rtsp://IP/drone` | ✅ mpv 0.37 |
| Celluloid (Standard-Videoplayer von Linux Mint, basiert auf mpv) | Menü → *Adresse öffnen* (Strg+L) → `rtsp://IP/drone` | – |
| VLC | siehe Hinweis | ⚠️ |

**VLC-Hinweis:** Das VLC-Paket aus den Paketquellen von Ubuntu 24.04 und damit Linux Mint 22 ist ohne
RTSP-Unterstützung gebaut (`--disable-live555`). Es kann *gar keine* RTSP-Streams öffnen
(„VLC is unable to open the MRL“), das liegt nicht an dronesim. Wer VLC nutzen möchte, nimmt die
Flatpak-Version aus der Anwendungsverwaltung (nicht getestet) oder einen der Player oben.

## Einbindung in andere Software über FFmpeg

Der Stream ist ein normaler MPEG-TS mit zwei Streams:

```
$ ffprobe udp://127.0.0.1:5000
  Program 1
    Stream #0:0[0x100]: Video: h264 (High) ([27][0][0][0] / 0x001B), yuv420p, 1280x720, 25 fps
    Stream #0:1[0x101]: Data: klv (KLVA / 0x41564C4B)
```

| Zweck | Befehl |
|---|---|
| Ansehen | `ffplay -fflags nobuffer -flags low_delay udp://127.0.0.1:5000` |
| Video als Rohbilder in eigene Software | `ffmpeg -i udp://127.0.0.1:5000 -map 0:v -f rawvideo -pix_fmt bgr24 pipe:1` |
| KLV-Metadaten als Bytestrom | `ffmpeg -i udp://127.0.0.1:5000 -map 0:d -c copy -f data pipe:1` |
| KLV mit PTS anzeigen | `ffprobe -show_packets -show_data -select_streams d udp://127.0.0.1:5000` |
| Schneller Start beim Empfänger | `ffmpeg -analyzeduration 1M -fflags nobuffer -i udp://127.0.0.1:5000 …` |
| Aufzeichnen (Bytes 1:1) | `ffmpeg -f data -i udp://127.0.0.1:5000 -map 0 -c copy -f data aufnahme.ts` |
| OpenCV | `cv2.VideoCapture("udp://127.0.0.1:5000", cv2.CAP_FFMPEG)` |

Weitere Ausgabeziele (`-o` ist mehrfach möglich, alle Ziele bekommen denselben Stream):

```bash
dronesim stream -o rtsp://0.0.0.0:554/drone                # eingebauter RTSP-Server
dronesim stream -o udp://239.1.1.1:5000?ttl=4               # Multicast
dronesim stream -o "srt://0.0.0.0:9000?mode=listener"       # SRT (über FFmpeg, ohne Remux)
dronesim stream -o tcp://127.0.0.1:7000?listen=1            # jede andere FFmpeg-URL
dronesim stream -o - | ffmpeg -i pipe:0 …                   # stdout -> eigene FFmpeg-Pipeline
dronesim stream -o feed.ts --loops 1                        # eine nahtlose Schleife als Datei
dronesim stream -o udp://127.0.0.1:5000 -o mitschnitt.ts    # gleichzeitig senden und mitschneiden
```

Bei Listener-Zielen (`tcp://…?listen=1`, `srt://…?mode=listener`) startet der Feed, sobald sich der
erste Empfänger verbindet. Die Zeitstempel richten sich danach wieder nach der aktuellen Uhrzeit.

### Telemetrie ohne Videodekodierung

Für Software, die nur die Geometrie braucht (Karte, Lagebild):

```bash
dronesim stream --telemetry-udp 127.0.0.1:6000          # 1 JSON-Dokument pro Frame und UDP-Paket
dronesim stream --telemetry-file telemetrie.jsonl       # JSON Lines
dronesim stream --klv-udp 127.0.0.1:6001                # rohe ST-0601-Pakete pro Frame
```

Gekürzter Ausschnitt eines JSON-Dokuments:

```json
{
  "type": "dronesim.telemetry", "schema": 1, "frame": 100, "loop": 0, "loop_frame": 100,
  "frames_per_loop": 2356, "timestamp": "2026-11-27T10:00:04.000000Z",
  "platform": {"latitude": 52.47229969, "longitude": 13.40041828, "altitude_msl_m": 150.002,
               "altitude_agl_m": 100.0, "heading_deg": 285.2801, "pitch_deg": -4.6639, "roll_deg": 3.8768,
               "ground_speed_mps": 10.0, "velocity_ned_mps": [2.635, -9.647, 0.0]},
  "sensor":   {"azimuth_deg": 15.2801, "elevation_deg": -33.6901, "roll_deg": 0.0,
               "relative_azimuth_deg": 87.0239, "relative_elevation_deg": -29.6924, "relative_roll_deg": 5.3584,
               "hfov_deg": 54.4697, "vfov_deg": 32.2934, "focal_length_px": 1243.444,
               "image_width": 1280, "image_height": 720},
  "frustum":  {"apex": {"latitude": 52.47229969, "longitude": 13.40041828, "altitude_msl_m": 150.002},
               "boresight_ned": [0.802636, 0.219277, 0.5547],
               "corner_order": ["top_left", "top_right", "bottom_right", "bottom_left"],
               "corner_rays_ned": [[0.941316, -0.202268, 0.270208], "…3 weitere…"],
               "rotation_camera_to_ned": "3x3-Matrix"},
  "footprint": {"frame_center": {"latitude": 52.4736, "longitude": 13.401, "altitude_msl_m": 50.0},
                "slant_range_m": 180.278, "target_width_m": 185.6, "corners": ["…4 Eckpunkte…"],
                "polygon_geojson": {"type": "Polygon", "coordinates": [[[13.39931656, 52.47543028], "…"]]}}
}
```

### Python-API

```python
from dronesim.decode import iter_klv_records, iter_ts_chunks

for rec in iter_klv_records(iter_ts_chunks("udp://127.0.0.1:5000")):
    v = rec.values  # dict mit ST-0601-Werten in physikalischen Einheiten
    print(rec.pts, v["sensor_latitude"], v["sensor_longitude"], v["sensor_horizontal_fov"])
```

## Metadaten (MISB ST 0601, UAS Datalink LS Version 17)

| Tag | Name | Inhalt |
|---:|---|---|
| 2 | Precision Time Stamp | Aufnahmezeit des Frames (µs seit 1970, UTC) |
| 3 | Mission ID | `DRONESIM` (änderbar, `--mission-id`) |
| 5, 6, 7 / 90, 91 | Platform Heading / Pitch / Roll | Fluglage der Drohne (90/91 = volle Wertebereiche) |
| 10, 11, 12 | Platform Designation, Image Source Sensor, Coordinate System | `DroneSim Quad`, `EO`, `Geodetic WGS84` |
| 13, 14, 15 | Sensor Latitude / Longitude / True Altitude | Kameraposition (Spitze des Sichtkegels), Höhe MSL |
| 16, 17 | Sensor Horizontal / Vertical FOV | Öffnungswinkel des Sichtkegels |
| 18, 19, 20 | Sensor Relative Azimuth / Elevation / Roll | Gimbal relativ zum Rumpf |
| 21, 22 | Slant Range, Target Width | Entfernung zur Bildmitte, Bildbreite am Boden |
| 23, 24, 25 | Frame Center Lat / Lon / Elevation | Schnittpunkt der Blickachse mit dem Boden |
| 82 – 89 | Corner Lat/Lon Point 1–4 (Full) | Bodenpunkte der Bildecken: oben links, oben rechts, unten rechts, unten links |
| 56 | Platform Ground Speed | Geschwindigkeit über Grund (m/s) |
| 65 | UAS Datalink LS Version | 17 |
| 1 | Checksum | 16-Bit-Prüfsumme nach ST 0601 |

**Sichtkegel rekonstruieren:** Die Blickrichtung ergibt sich wie in ST 0601 aus
`R = Rz(heading)·Ry(pitch)·Rx(roll) · Rz(az)·Ry(el)·Rx(roll_sensor)` (NED-System, Kamera-x =
Blickachse, y = Bild rechts, z = Bild unten). Zusammen mit HFOV/VFOV und der Sensorposition ist
der Sichtkegel vollständig beschrieben. Die Bodenpunkte (Tags 23–25, 82–89) sind bereits mitgeliefert,
falls die Software nicht selbst rechnen will. Wenn eine Bildecke über dem Horizont liegt, entfallen die
Eckpunkte. Liegt die Blickachse darüber, entfallen auch Bildmitte und Entfernung.

## Realistische 3D-Szene: Havelberger Dom

```bash
pip install -e ".[geo]"                                     # einmalig: OpenGL-Anbindung (moderngl)
dronesim stream -s havelberg -o rtsp://0.0.0.0/drone        # Kreisflug um den Dom als RTSP-Stream
dronesim snapshot -s havelberg --time 30 -o dom.png         # Einzelbild zum Prüfen
```

Das Szenario `havelberg` umkreist den Dom St. Marien in Havelberg in 110 m Höhe (Radius 200 m,
8 m/s, Schleife 157 s). Die Kamera verfolgt den Dom und zoomt langsam. Das Bild entsteht aus
**amtlichen Geodaten des Landes Sachsen-Anhalt**, die beim ersten Start automatisch geladen werden:

| Daten | Inhalt | Verwendung |
|---|---|---|
| Digitale Orthophotos DOP20 (WMS) | Luftbilder mit 20 cm Bodenauflösung | Boden- und Dachtextur |
| Digitales Geländemodell DGM1 (WCS) | Geländehöhen im 1-m-Raster | Domberg, Havelniederung |
| 3D-Gebäudemodell LoD2 (CityGML) | Gebäude mit Dachformen, 2×2-km-Kacheln | Dom, Kloster, Stadt (ca. 2800 Gebäude) |

- **Erster Start:** Etwa 45 MB werden von `geodatenportal.sachsen-anhalt.de` geladen. Das dauert
  ungefähr eine Minute. Danach kommt alles aus dem Zwischenspeicher, und der Start dauert wenige
  Sekunden. Speicherort: Linux `~/.cache/dronesim`, Windows `%LOCALAPPDATA%\dronesim\cache`, macOS
  `~/Library/Caches/dronesim`. Ändern mit `--geodata-cache ORDNER` oder der Umgebungsvariable
  `DRONESIM_CACHE`.
- **Darstellung:** OpenGL über die Grafikkarte (moderngl). Gelände und Dächer tragen das Luftbild,
  die Fassaden sind künstlich erzeugt (Backstein mit romanischen Rundbogenfenstern für Dom und
  Kloster, Putz mit Fensterreihen für Wohnhäuser). Dazu kommen Sonnenlicht, Himmel, Dunst und
  4-fache Kantenglättung.
- **Leistung:** Mit Grafikkarte, auch einer integrierten, sind 25 Bilder/s bei 1280×720 kein
  Problem. Ohne Grafiktreiber läuft Software-OpenGL mit etwa 7 bis 11 Bildern/s. dronesim weist
  darauf hin, wiederholt dann Bilder und hält Zeitstempel und Metadaten trotzdem exakt. Entlastung:
  `--msaa 0 --width 960 --height 540`.
- **Metadaten:** Der Sichtkegel wird mit dem echten Gelände (DGM1) geschnitten. Bildmitte und
  Eckpunkte liegen damit auf der tatsächlichen Geländehöhe, also z. B. 47 m über NHN auf dem
  Domberg und 24 m an der Havel. Gebäude werden dabei nicht berücksichtigt, wie bei
  FMV-Systemen mit Geländemodell üblich: Zielt die Kamera auf den Turm, liegt der gemeldete
  Bodenpunkt hinter ihm.
- **Grenzen:** Fassaden sind keine Fotos (LoD2 enthält keine Fassadentexturen). Bäume sind nur
  im Luftbild enthalten, also flach. Hohe Dächer können im Luftbild um einige Meter versetzt sein,
  weil normale Orthophotos keine „True Orthophotos“ sind.
- **Andere Orte:** Jeder Ort in Sachsen-Anhalt funktioniert mit einem eigenen Szenario mit
  `[scene] type = "geo"` und dem Bezugspunkt unter `[origin]` (Vorlage:
  `src/dronesim/scenarios/havelberg.toml`). Für andere Bundesländer müsste ein weiterer
  Datenanbieter ergänzt werden (`src/dronesim/geodata.py`).

**Lizenz und Quellenvermerk:** Geodaten © GeoBasis-DE / LVermGeo ST, lizenziert unter der
[Datenlizenz Deutschland – Namensnennung – Version 2.0](https://www.govdata.de/dl-de/by-2-0).
Die Daten werden für die Darstellung verändert (3D-Aufbereitung, Texturierung). Der
Quellenvermerk wird im Bild unten rechts eingeblendet. Bitte bei einer Weitergabe des Streams
oder von Aufnahmen beibehalten.

## Szenarien

```
$ dronesim scenarios
figure8      129.0 s    1548 m  Liegende Acht (600 x 200 m) in 120 m AGL, Kamera starr 35 Grad nach vorne unten
havelberg    157.1 s    1257 m  Kreisflug um den Havelberger Dom: echte Luftbilder, Gelände und 3D-Gebäudemodell (Geodaten Sachsen-Anhalt)
orbit         94.2 s     942 m  Kreisflug (r=150 m, 100 m AGL) um einen Zielpunkt, Kamera verfolgt den Zielpunkt, langsamer Zoom
patrol       179.3 s    2690 m  Rundflug über Wegpunkte (150 m AGL), Kamera schwenkt +/-60 Grad seitlich (Überwachungs-Scan)
survey       400.4 s    3203 m  Mäander-Vermessungsflug (80 m AGL) mit senkrecht nach unten blickender Kamera (Nadir)
```

Alle Presets liegen als TOML in `src/dronesim/scenarios/` und eignen sich als Vorlage. Eigenes
Szenario (Punkte wahlweise in Metern relativ zum Bezugspunkt oder als lat/lon):

```toml
name = "werksgelaende"
description = "Patrouille über dem Werksgelände"
speed_mps = 12.0
heading = "track"                 # track | poi | Winkel in Grad

[origin]                          # Bezugspunkt = Koordinatenursprung, Boden = diese Höhe
lat = 48.1370
lon = 11.5750
ground_altitude_msl = 520.0

[path]
type = "waypoints"                # orbit | figure8 | waypoints
altitude_agl = 90.0
waypoints = [
  { lat = 48.1380, lon = 11.5750 },
  { lat = 48.1380, lon = 11.5780, altitude_agl = 110.0 },
  { north = -50.0, east = 250.0 },
]

[gimbal]
mode = "poi"                      # poi = Zielverfolgung | fixed = fester Winkel (+ optionaler Schwenk)
poi = { lat = 48.1375, lon = 11.5765 }
# mode = "fixed"; azimuth_deg = 0.0; elevation_deg = -30.0; pan_amplitude_deg = 45.0; pan_cycles = 3

[lens]
hfov_deg = 45.0
zoom_min_hfov_deg = 20.0          # optional: periodischer Zoom (zoom_cycles pro Schleife)
zoom_max_hfov_deg = 60.0

[metadata]
mission_id = "WERK-01"
```

```bash
dronesim stream -s werksgelaende.toml
dronesim stream -s orbit --lat 50.11 --lon 8.68 --ground-alt 110 --altitude 80 --speed 8 --hfov 30
dronesim snapshot -s patrol --time 42 -o bild.png --json      # Einzelbild + Telemetrie prüfen
```

## Wichtige Optionen von `dronesim stream`

| Option | Bedeutung |
|---|---|
| `-s, --scenario` | Preset-Name oder TOML-Datei (Standard: `havelberg`, ersatzweise `orbit`) |
| `-o, --output` | Ziel (mehrfach), Standard `rtsp://0.0.0.0/drone`: `udp://…`, Datei, `-`, `srt://…` … |
| `--width/--height/--fps` | Bildformat (Standard 1280x720 @ 25; auch `30000/1001`) |
| `--duration / --loops / --frames` | Laufzeit begrenzen (Standard: endlos) |
| `--realtime / --no-realtime` | Echtzeit (Standard bei Netzwerk/stdout) oder so schnell wie möglich (reine Datei) |
| `--klv-mode sync\|async` | KLV-Transport, Standard `sync` (siehe unten) |
| `--telemetry-udp`, `--telemetry-file`, `--klv-udp` | zusätzliche Telemetriekanäle |
| `--bitrate`, `--vcodec`, `--preset`, `--gop` | Encoder-Einstellungen (Standard 4M, libx264, veryfast, 1 s) |
| `--ffmpeg-arg` | zusätzliche FFmpeg-Ausgabeoptionen, z. B. `--ffmpeg-arg=-pcr_period --ffmpeg-arg=20` |
| `--start-time` | fester Startzeitpunkt (ISO 8601) für reproduzierbare Streams |
| `--no-hud`, `--no-minimap`, `--no-grid` | Bildelemente abschalten |

Leistung: Rendern 720p ≈ 15–25 ms pro Frame mit 4 Threads (Messung im Entwicklungscontainer).
Ist die CPU zu langsam, wird im Echtzeitbetrieb das letzte Bild wiederholt. Metadaten und
Zeitstempel bleiben dabei exakt, und eine Statusmeldung weist darauf hin.

## FFmpeg und KLV

Untersucht mit dem FFmpeg-Quellcode (5.1, 6.1, 7.x) und praktisch mit FFmpeg 6.1:

| | liest asynchrones KLV (0x06 / 0xBD) | liest synchrones KLV (0x15 / 0xFC + AU-Header) | schreibt KLV beim Remux |
|---|---|---|---|
| FFmpeg 5.1 | ✅ | ✅ | ohne AU-Header |
| FFmpeg 6.x (z. B. Ubuntu 24.04) | ❌ entfernt 5 Byte des Schlüssels | ✅ | ohne AU-Header |
| FFmpeg 7.x | ✅ | ✅ | ohne AU-Header |

Daraus folgt:

- `dronesim` sendet standardmäßig **synchrones KLV**. Das lesen alle aktuellen FFmpeg-Versionen
  korrekt und mit framegenauem PTS. `--klv-mode async` gibt es für Gegenstellen, die nur
  asynchrones KLV verstehen. FFmpeg 6.x liest diesen Modus aber fehlerhaft.
- FFmpeg kann synchrones KLV nicht selbst erzeugen. Deshalb fügt `dronesim` die Pakete
  nach dem Encoder in den Transportstream ein.
- **Aufzeichnen beim Empfänger:** Ein Remux mit `ffmpeg -i udp://… -c copy -f mpegts out.ts`
  schreibt KLV ohne AU-Header. FFmpeg 6.x liest solche Dateien danach fehlerhaft (5.1/7.x und
  `dronesim decode` dagegen korrekt). Wer mit 6.x weiterarbeitet, zeichnet die Bytes 1:1 auf:
  `ffmpeg -f data -i udp://… -map 0 -c copy -f data out.ts`. Alternativ gibt `dronesim` selbst
  zusätzlich eine Datei aus (`-o out.ts`).

## Modell und Konventionen

- Koordinaten: lokales NED-System (Nord, Ost, Unten) am Bezugspunkt, exakte WGS84-Umrechnung.
  Der Boden ist eine Ebene in Höhe `ground_altitude_msl`, die Erdkrümmung wird für die
  Bodenschnitte vernachlässigt (< 8 cm Fehler auf 1 km). Höhen werden als MSL ausgegeben, eine
  Geoid-Undulation wird nicht modelliert.
- Winkel nach ST 0601: Heading im Uhrzeigersinn ab Nord, Pitch positiv = Nase hoch, Roll positiv
  = rechte Fläche unten, Elevation negativ = nach unten.
- Fluglage eines Multicopters aus Bahnbeschleunigung, Luftwiderstand und Schwerkraft: in Kurven
  geneigt, bei Vorwärtsflug Nase leicht unten.
- Gimbal stabilisiert (Kamera-Roll in Weltkoordinaten = 0). Die relativen Gimbal-Winkel gleichen
  die Fluglage aus.

## Tests

```bash
pytest -q
```

Die Suite prüft unter anderem die Kodierung gegen Beispielwerte aus ST 0601, CRC/PTS/PMT im
Transportstream, die Konsistenz von KLV und Sichtkegel (Rekonstruktion wie beim Empfänger),
dass die Bildmitte tatsächlich das gemeldete Ziel zeigt, und End-to-End mit echtem FFmpeg: ffprobe-
Erkennung, KLV-Extraktion, PTS-Gleichheit von KLV und Video, Live-UDP und RTSP (TCP und UDP) mit
FFmpeg als Empfänger, stdout-Pipe. Der RTSP-Server wird zusätzlich auf Protokollebene geprüft. Für
die 3D-Szene: UTM-Umrechnung gegen PROJ-Referenzwerte, CityGML-Auswertung und Triangulierung,
Geländeschnitt, der Download-Ablauf (offline gegen einen simulierten Server) und der
OpenGL-Renderer („Bildmitte zeigt den gemeldeten Punkt“). Für die Anwendung: Steuerung des Feeds
(Start, Zuschauerzählung, sauberes Beenden über die Anwendung), Einstellungen, Ersatzszenario und
der Fensteraufbau (wenn Tkinter und eine Anzeige vorhanden sind). Tests, die FFmpeg, OpenGL oder
Tkinter brauchen, werden ohne diese übersprungen.

## Projektstruktur

```
src/dronesim/
  cli.py         Kommandozeile (stream, decode, snapshot, scenarios, gui)
  gui.py         Desktop-Anwendung „Drohnenfeed“ (Tkinter): Ausgaben wählen, Start/Stopp, Status, Selbsttest
  scenario.py    Szenario-Datenmodell, TOML-Laden, Presets (scenarios/*.toml)
  trajectory.py  geschlossene Flugbahnen: Kreis, Acht, Wegpunkte (Catmull-Rom, konstante Geschwindigkeit)
  sim.py         Zustand pro Frame: Position, Fluglage, Gimbal, Sichtkegel, Footprint, ST-0601/JSON-Export
  geo.py         WGS84 <-> lokales NED
  attitude.py    Rotationen (Luftfahrtkonvention)
  camera.py      Lochkamera, Eckstrahlen, Bodenschnitt
  render.py      synthetische Bodentextur (Mipmaps), Raycasting-Renderer
  overlay.py     Einblendungen: Telemetrie, Fadenkreuz, Minikarte mit Sichtkegel, Quellenvermerk
  render3d.py    OpenGL-Renderer für reale 3D-Szenen (moderngl)
  geoscene.py    3D-Szene aus Geodaten: Gelände, Gebäude, Luftbilder, Geländeschnitt
  geodata.py     Download und Zwischenspeicher der Geodaten Sachsen-Anhalt (WMS, WCS, LoD2)
  citygml.py     LoD2-Gebäudemodelle (CityGML) lesen und triangulieren
  utm.py         UTM-Umrechnung (ETRS89, Krüger-Reihen)
  klv.py         MISB ST 0601 Encoder/Decoder
  mpegts.py      KLV-Injector (ST 1402) und TS-Demuxer
  encoder.py     FFmpeg-Prozess und Datenfluss
  outputs.py     UDP/Datei/stdout/RTSP/FFmpeg-Ausgaben, Telemetrie-Senken
  rtsp.py        eingebauter RTSP-Server (MP2T oder H.264 über RTP, TCP/UDP, mehrere Clients)
  config.py      config.toml lesen, prüfen, einzelne Werte speichern (Kommentare bleiben)
  modules/       Ausgabe-Module (dronebridge): RTSP, UDP, SRT, RTMP, CoT, JSON, KLV
  selftest.py    dronebridge selftest: Ausgaben prüfen, Ergebnisblatt schreiben
  feed.py        Echtzeit-Schleife
  decode.py      KLV aus Datei/UDP/beliebiger FFmpeg-Eingabe lesen
  assets/        Programmsymbol (PNG/ICO)
tests/           pytest-Suite
install-windows.bat, tools/install-windows.ps1   Installation unter Windows 10/11
install-linux.sh                                 Installation unter Linux Mint/Ubuntu
config.toml                                      Einstellungen von dronebridge und der Anwendung
docs/                                            Ausgaben, Phasenstand, offene Punkte, Lizenzen
start-windows.bat                                Feed ohne Fenster starten (Kommandozeile)
tools/make_icon.py                               erzeugt das Programmsymbol
```
