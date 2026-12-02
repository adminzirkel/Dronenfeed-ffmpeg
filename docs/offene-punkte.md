# Offene Punkte

Fragen, die sich nicht durch Entwicklung unter Linux beantworten lassen. Wer klärt: **N** = Nutzer,
**T** = Test mit SitaWare HQ (Ergebnisblatt).

## Antworten des Nutzers (2. Dezember 2026)

| # | Frage | Antwort | Folge im Programm |
|---|---|---|---|
| 1 | Welche Ausgaben nimmt SitaWare HQ an? | Feeds per **RTMP**, **RTSP** und **UDP-Feed-Driver** | Diese vier Ausgaben stehen in der Anwendung oben (`rtsp_mp2t`, `rtsp_h264`, `rtmp_video`, `udp_ts_klv`); CoT, SRT, JSON, KLV unter „Weitere Ausgaben“ (eingeklappt, nicht entfernt) |
| 2 | Netzwerk | ein Netz, feste Adressen, Multicast erlaubt. Ports: UDP **12345**, RTMP **1935**, RTSP **554** (frei) | UDP-Standardport 12345; beide RTSP-Varianten laufen jetzt über Port 554 (Pfade `/drone` und `/drone-h264`), kein Port 8554 mehr nötig |
| 3 | Rechner | SitaWare HQ auf Windows 11 oder Windows Server 2025; Administratorrechte vorhanden; Grafikkarte vermutlich ja; Linux möglich, dann aber **ein einzelner Rechner für den Stream** | Zielbild: ein eigener Stream-Rechner (Windows 11 oder Linux), siehe Frage 17 |
| 4 | Android-Gerät, MQTT-Broker | optimal nur ein Rechner; sonst erst einmal nur **DJI Mini** und **ohne Geodaten** | Standardszenario `orbit` (künstliche Landschaft, offline); Phase 4 beginnt mit dem Mini-Adapter |
| 5 | Höhenbezug | unbekannt; Einsatz grundsätzlich in Deutschland | KLV (ST 0601) meldet die Höhe über dem Meeresspiegel (MSL) wie vom Standard vorgesehen. Die Geoidhöhe betrifft nur CoT, das SitaWare HQ laut Antwort 1 nicht für Feeds nutzt. Bleibt offen (Nr. 10) |

## SitaWare HQ (Test)

| # | Punkt | Wer |
|---|---|---|
| 5 | Zeigt SitaWare HQ bei RTSP mit MPEG-TS (`rtsp://<IP>/drone`) Bild **und** Position (KLV)? Oder nur bei reinem H.264 (`/drone-h264`) ein Bild? | T |
| 6 | Erwartet SitaWare HQ synchrones KLV (ST 1402, stream_type 0x15, Standard hier) oder asynchrones (0x06)? Falls nur asynchron: Option nachrüsten (der Injector kann beides). | T |
| 7 | **UDP-Feed-Driver:** Welches Format erwartet er (MPEG-TS mit H.264 + KLV nach STANAG 4609, wie `udp_ts_klv` sendet)? Unicast an die IP des SitaWare-Rechners oder eine Multicast-Gruppe (welche)? | T |
| 8 | Wird die Position aus dem KLV auf der Karte gezeigt (Drohne, Bildmitte, Bildausschnitt)? | T |
| 9 | CoT: Nimmt SitaWare HQ zusätzlich Positionen als CoT an (für Wege ohne KLV, z. B. RTMP)? Wenn nein, kann `cot` entfallen. | N/T |
| 10 | Höhenbezug bei CoT (HAE oder MSL) und Geoidhöhe im Einsatzgebiet. Nur relevant, falls CoT genutzt wird. | N/T |
| 11 | **RTMP:** Holt SitaWare HQ den Stream ab (`rtmp://<IP>/live/drone`, Modus listen, Standard) oder braucht es einen Server, an den gesendet wird (Modus push)? | T |
| 12 | Braucht SitaWare HQ eine Anmeldung am Stream (Benutzer/Passwort)? Derzeit gibt es keine. | T |
| 13 | IP-Adresse des SitaWare-Rechners (Ziel für UDP). In der Anwendung über das Zahnrad bei „UDP“ eintragen. | N |

## Drohnen (Phase 4: zuerst DJI Mini)

| # | Punkt | Wer |
|---|---|---|
| 14 | Welche Mini-Modelle genau (Mini 3, Mini 3 Pro, Mini 4 Pro, Mini 5 Pro)? Für die Mini 5 Pro wurde bisher keine SDK-Unterstützung gefunden. | N |
| 15 | Welche Fernsteuerung: RC-N1/RC-N2/RC-N3 mit Smartphone oder DJI RC/RC 2 mit eingebautem Bildschirm? Nach bisheriger Recherche laufen eigene Apps (DJI Mobile SDK) nur auf einem Smartphone an einer RC-N-Fernsteuerung; das ist zu prüfen. Das Smartphone wäre Teil der Drohnenausrüstung, kein zusätzlicher Rechner. | N |
| 16 | DJI Mobile SDK: Für die eigene App ist ein DJI-Entwicklerkonto mit App-Key nötig. Braucht die Registrierung der App Internet (einmalig oder bei jedem Start)? | N |
| 17 | Stream-Rechner: Windows 11 oder Linux? (Bestimmt das Offline-Paket in Phase 2. Für den Mini reicht beides; Parrot bräuchte Linux.) | N |

## Erledigt / nicht mehr nötig

- DJI Pilot 2 / Cloud API, MQTT-Broker (Matrice 30T/4D): zurückgestellt, erst Mini (Antwort 4).
- Parrot und Linux-Beistellrechner: zurückgestellt (Antwort 4: ein einzelner Rechner).
- Geodaten-Zwischenspeicher im Offline-Paket: entfällt vorerst (Antwort 4: ohne Geodaten).
