# dronebridge – Ausgabe-Module

Welche Schnittstelle SitaWare HQ für Video und Position annimmt, ist noch **unbekannt**. Deshalb
gibt es mehrere Ausgabewege. Sie lassen sich einzeln in `config.toml` schalten und laufen parallel.
Nach dem Test in SitaWare HQ werden die unbrauchbaren abgeschaltet und später entfernt (Phase 5).

```
dronebridge outputs            # welche Ausgaben aktiv sind und unter welcher Adresse
dronebridge run                # startet alle aktiven Ausgaben (config.toml)
dronebridge run --only cot     # nur bestimmte Ausgaben, unabhängig von enabled
dronebridge run -c test.toml   # andere Konfigurationsdatei
```

`dronebridge` und `dronesim` sind dasselbe Programm (`python -m dronesim …` geht auch).

## Selbsttest und Ergebnisblatt

```
dronebridge selftest              # prüft die in config.toml aktivierten Ausgaben
dronebridge selftest --all        # prüft alle Ausgabe-Module
dronebridge selftest --only rtsp_mp2t,cot
```

Der Selbsttest startet die gewählten Ausgaben **gleichzeitig**, jede auf einer eigenen Adresse auf
diesem Rechner (127.0.0.1, freie Ports). So stört er keine laufende Instanz und braucht kein
Netzwerk. Dann prüft er jede Ausgabe als Empfänger:

| Prüfung | Wie |
|---|---|
| Verbindung | ffprobe bzw. eigener Empfänger (RTSP, SRT, RTMP, UDP, TCP) |
| Video | empfangenes Video mit FFmpeg dekodiert, Anzahl Bilder |
| KLV | jedes ST-0601-Paket dekodiert, Prüfsumme, synchron (ST 1402) oder asynchron |
| PTS gleich | jedes KLV-Paket hat den Zeitstempel eines Videobildes |
| Position | Position aus KLV/CoT/JSON plausibel; bei CoT auch Sensor, Sichtfeld-Polygon, Bildmitte |

Ergebnis ist das **Ergebnisblatt** `selftest-ergebnis.md` (neben `config.toml`, anderer Ort mit
`-o`). Teil 1 enthält den automatischen Test. Teil 2 ist eine Tabelle mit den Adressen aus
`config.toml` und leeren Spalten „In SitaWare HQ getestet: Bild? / Position auf Karte? /
Bemerkung“. Die füllt der Nutzer beim Test in SitaWare HQ von Hand aus. Rückgabewert: 0 = alles in
Ordnung, 1 = mindestens eine Ausgabe fehlerhaft.

Für den Test lassen sich Szenario und Bildgröße ändern, ohne `config.toml` zu ändern:
`-s orbit`, `--width 640 --height 360`, `--msaa 0`. `--seconds` legt die Prüfdauer je Ausgabe fest
(Standard 5). Das Szenario `havelberg` lädt beim ersten Start Geodaten; dafür wartet der
Selbsttest bis zu 180 s (`--ready-timeout`).

Wichtig: Der Selbsttest prüft nur, dass dronebridge technisch korrekt sendet. Ob SitaWare HQ die
Ausgabe annimmt, zeigt erst Teil 2 des Ergebnisblatts.

## Übersicht

| Name | Transport | Inhalt | Standard-Adresse | Richtung |
|---|---|---|---|---|
| `rtsp_mp2t` | RTSP, MPEG-TS über RTP | Video + KLV (MISB ST 0601) | `rtsp://<IP>/drone` (Port 554) | Gegenstelle holt ab |
| `rtsp_h264` | RTSP, H.264 über RTP (RFC 6184) | nur Video | `rtsp://<IP>/drone-h264` (Port 554) | Gegenstelle holt ab |
| `rtmp_video` | RTMP (FLV) | nur Video | `rtmp://<IP>/live/drone` (Port 1935) | Gegenstelle holt ab (oder `push`) |
| `udp_ts_klv` | UDP, MPEG-TS | Video + KLV | `udp://<Ziel>:12345` | wir senden (UDP-Feed-Driver) |
| `cot` | Cursor on Target (XML) über UDP/TCP | Position, Kamerarichtung, Sichtfeld | `udp://<Ziel>:6969` | wir senden (oder `tcp_listen`) |
| `srt` | SRT, MPEG-TS | Video + KLV | `srt://<IP>:9000` | Gegenstelle holt ab (oder `caller`) |
| `json_udp` | UDP, JSON | Telemetrie inkl. Sichtkegel (GeoJSON) | `udp://<Ziel>:6000` | wir senden |
| `klv_udp` | UDP, rohe KLV-Pakete | Telemetrie (ST 0601) | `udp://<Ziel>:6001` | wir senden |

SitaWare HQ nimmt laut Rückmeldung Feeds per **RTSP** (Port 554), **RTMP** (Port 1935) und
**UDP-Feed-Driver** (Port 12345) an. Diese vier Ausgaben sind die Kandidaten für den Test; die
übrigen stehen in der Anwendung eingeklappt unter „Weitere Ausgaben“. Standardmäßig aktiv: beide
RTSP-Wege und RTMP. UDP wird erst eingeschaltet, wenn die IP des SitaWare-Rechners eingetragen ist.

`<IP>` ist die Adresse dieses Rechners. Mit `bind = "0.0.0.0"` (Abschnitt `[network]`) sind die
Server auf allen Netzwerkschnittstellen erreichbar. `<Ziel>` ist der Rechner, auf dem SitaWare HQ
läuft.

> **Sicherheit:** Keine der Ausgaben hat eine Anmeldung oder Verschlüsselung. Den Zugriff über die
> Firewall begrenzen oder `bind` auf eine bestimmte Netzwerkkarte setzen.

## Video mit Metadaten

### `rtsp_mp2t` – RTSP mit MPEG-TS (Standard)

Eingebauter RTSP-Server. Es wird der fertige Transportstrom (H.264 und synchrones KLV nach ST 1402)
als MP2T über RTP verschickt, per TCP oder UDP, an mehrere Clients gleichzeitig. Ein neuer Client
beginnt immer mit PAT/PMT und einem Schlüsselbild.

```
ffplay -rtsp_transport tcp rtsp://<IP>/drone
ffprobe -rtsp_transport tcp rtsp://<IP>/drone      # zeigt h264 + klv
```

Software, die per RTSP nur H.264-RTP versteht (wie von IP-Kameras), kann mit MP2T nichts anfangen.
Dafür gibt es `rtsp_h264`.

### `udp_ts_klv` – MPEG-TS per UDP

Klassischer STANAG-4609-Weg: Der Transportstrom geht per UDP an einen Empfänger (Unicast) oder an
eine Multicast-Gruppe (z. B. `239.1.1.1:12345`, `ttl` für Router-Sprünge). Gedacht für den
UDP-Feed-Driver von SitaWare HQ auf Port 12345. Als Ziel die IP des SitaWare-Rechners eintragen
(Anwendung: Zahnrad bei „UDP“). Welches Format der Feed-Driver genau erwartet, klärt der Test
(`offene-punkte.md` Nr. 7).

```
ffplay udp://@:12345            # auf dem Empfänger
ffplay udp://239.1.1.1:12345    # Multicast
```

### `srt` – MPEG-TS über SRT

FFmpeg reicht den Transportstrom unverändert weiter. `mode = "listener"`: die Gegenstelle verbindet
sich mit `srt://<IP>:9000`. `mode = "caller"`: wir verbinden uns zu `target`. Im Listener-Modus
bedient FFmpeg genau eine Gegenstelle; nach dem Trennen wartet es auf die nächste.

```
ffplay "srt://<IP>:9000?mode=caller"
```

## Nur Video

### `rtsp_h264` – RTSP mit H.264 (wie eine IP-Kamera)

Derselbe eingebaute RTSP-Server, aber nur das Video als H.264 über RTP (RFC 6184,
packetization-mode 1, SPS/PPS im SDP). **Keine Metadaten.** Gleicher Port 554 wie `rtsp_mp2t`,
eigener Pfad `/drone-h264`: Beide RTSP-Ausgaben teilen sich einen Server und können gleichzeitig
abgerufen werden.

```
ffplay -rtsp_transport tcp rtsp://<IP>/drone-h264
vlc rtsp://<IP>/drone-h264
```

### `rtmp_video` – RTMP

RTMP/FLV kann kein KLV transportieren, deshalb nur Video. FFmpeg packt das H.264 ohne Neukodierung
in FLV um.

- `mode = "listen"` (Standard): dronebridge ist der RTMP-Server, die Gegenstelle spielt
  `rtmp://<IP>/live/drone` ab. Für jeden Zuschauer startet ein eigener FFmpeg-Prozess, der mit einem
  Schlüsselbild beginnt. Mehrere Zuschauer gleichzeitig sind möglich. Bis das Bild kommt, dauert es
  etwa 1–2 s.
- `mode = "push"`: FFmpeg sendet an einen RTMP-Server (`url = "rtmp://server:1935/live/drone"`),
  z. B. einen vorhandenen Medienserver im Netz. Bricht die Verbindung ab, versucht es FFmpeg nach
  1 s erneut.

```
ffplay -analyzeduration 1000000 rtmp://<IP>/live/drone
```

Hinweis: ffplay/ffprobe analysieren RTMP-Streams ohne `-analyzeduration` etwa 5 s lang, bevor
das Bild erscheint. Das liegt am Client.

Ein mitgelieferter Medienserver (z. B. MediaMTX) ist **nicht** nötig, weil FFmpeg selbst als
RTMP-Server arbeiten kann. MediaMTX bleibt eine Alternative, falls SitaWare HQ einen bestimmten
Server erwartet (siehe `offene-punkte.md`, `lizenzen.md`).

## Position und Telemetrie

### `cot` – Cursor on Target

XML-Meldungen nach CoT 2.0, `rate_hz` Mal pro Sekunde (Standard 1):

1. **Drohne** (`uid`, `type = "a-f-A-M-F-Q"`, Name `callsign`): Position (`point`), Kurs und
   Geschwindigkeit (`track`), Kamerarichtung, Bildwinkel und Entfernung zur Bildmitte (`sensor`).
2. **Sichtfeld** als Polygon (`u-d-f`, `view_polygon`): `footprint` = Bildausschnitt am Boden (vier
   Bildecken), `cone` = Sichtkegel von oben (Drohne und Bildecken), `off` = keins. Schaut die
   Kamera über den Horizont, wird kein Polygon gesendet.
3. **Bildmitte** als eigener Punkt (`b-m-p-s-p-i`, `spi = true`), verknüpft mit der Drohne.

Transport: `udp` (an `target`, auch Multicast), `tcp` (wir verbinden uns zu `target` und verbinden
uns nach Abbruch neu) oder `tcp_listen` (die Gegenstelle verbindet sich auf `port`, Standard 8087).

Unbekannte Genauigkeiten werden als `9999999.0` gesendet (CoT-Konvention für „unbekannt“).
**Höhe:** CoT erwartet die Höhe über dem WGS84-Ellipsoid (HAE). Die Quelle liefert die Höhe über
dem Meeresspiegel (MSL). `geoid_undulation_m` (Geoidhöhe N, HAE = MSL + N) muss für das
Einsatzgebiet eingetragen werden. In Deutschland liegt N etwa zwischen 36 und 50 m. Mit `0`
(Standard) wird die MSL-Höhe unverändert als HAE gesendet.

Optional `video_url`: Diese Adresse wird als `<__video url="…"/>` mitgeschickt. Manche
CoT-Programme verknüpfen damit Symbol und Video. Ob SitaWare HQ das auswertet, ist unbekannt.

Mitlesen zum Prüfen (Linux):

```
socat -u UDP-RECV:6969 -          # oder: nc -ul 6969
```

### `json_udp` und `klv_udp`

Eine JSON-Nachricht bzw. ein rohes ST-0601-KLV-Paket pro Videobild per UDP. Das JSON-Schema
(Position, Lage, Gimbal, Bildwinkel, Sichtkegel-Strahlen, Bildecken als GeoJSON-Polygon) steht im
README unter „Telemetrie ohne Videodekodierung“.

## Ports und Firewall

| Ausgabe | Port | Protokoll | Firewall-Freigabe auf diesem Rechner |
|---|---|---|---|
| `rtsp_mp2t`, `rtsp_h264` | 554 | TCP (RTSP) + UDP (RTP, wenn der Client UDP wählt) | eingehend |
| `srt` (listener) | 9000 | UDP | eingehend |
| `rtmp_video` (listen) | 1935 | TCP | eingehend |
| `cot` (tcp_listen) | 8087 | TCP | eingehend |
| `udp_ts_klv` | 12345 (Ziel) | UDP | ausgehend; auf dem **SitaWare-Rechner** eingehend |
| `cot` (udp), `json_udp`, `klv_udp` | Ziel-Port | UDP | ausgehend; auf dem **Empfänger** eingehend |

RTSP über TCP (`-rtsp_transport tcp`) braucht nur den einen TCP-Port. Bei RTSP über UDP nutzt
der Server pro Client zwei zufällige UDP-Ports.
