# Offene Punkte

Fragen, die sich nicht durch Entwicklung unter Linux beantworten lassen. Bitte beantworten oder
im Test klären. Wer klärt: **N** = Nutzer, **T** = Test mit SitaWare HQ (Ergebnisblatt).

## Fragen an den Nutzer (aus CLAUDE.md)

| # | Frage | Wer | Stand |
|---|---|---|---|
| 1 | Welche Ausgaben nimmt SitaWare HQ an (UDP-TS+KLV, RTSP MP2T, RTSP H.264, RTMP, SRT, CoT)? | T | offen, Ergebnisblatt aus `dronebridge selftest` |
| 2 | Netzwerk: gleiche Netze? Multicast erlaubt? Feste IPs? Welche Ports sind frei (554, 8554, 1935, 9000, 6969, 8087)? | N | offen |
| 3 | Windows-Client: Version, Administratorrechte, Grafikkarte? Darf ein Linux-Beistellrechner dazu (für Parrot)? | N | offen |
| 4 | Dürfen ein Android-Gerät (Mini-Relay) und ein lokaler MQTT-Broker im Netz betrieben werden? | N | offen |

## SitaWare HQ

| # | Punkt | Wer |
|---|---|---|
| 5 | Erwartet SitaWare HQ bei RTSP MPEG-TS über RTP (MP2T) oder nur H.264-RTP? Werden KLV-Daten aus RTSP/UDP gelesen und auf der Karte gezeigt? | T |
| 6 | Erwartet SitaWare HQ synchrones KLV (ST 1402, stream_type 0x15, Standard hier) oder asynchrones (0x06)? Falls nur asynchron: Option nachrüsten (der Injector kann beides). | T |
| 7 | CoT: Über welchen Weg nimmt SitaWare HQ CoT an (UDP-Unicast, Multicast, TCP als Client oder Server)? Welcher Port? | T |
| 8 | CoT: Welches Symbol erscheint für `type = "a-f-A-M-F-Q"`? Werden das Sichtfeld-Polygon (`u-d-f`), der SPI-Punkt (`b-m-p-s-p-i`) und `<sensor>` angezeigt? | T |
| 9 | CoT: Wird `<__video url=…>` ausgewertet (Video am Symbol)? | T |
| 10 | Höhenbezug: Erwartet SitaWare HQ HAE (CoT-Standard) oder MSL? Welche Geoidhöhe gilt im Einsatzgebiet (`geoid_undulation_m`)? | N/T |
| 11 | RTMP: Holt SitaWare HQ RTMP ab (dann `listen`) oder braucht es einen Server, an den gesendet wird (`push`, z. B. MediaMTX)? | T |
| 12 | Muss die RTSP-Adresse einen bestimmten Pfad oder Port haben? Braucht SitaWare eine Anmeldung am Stream (Benutzer/Passwort)? Derzeit gibt es keine. | T |

## Drohnen (Phase 4, früh klären)

| # | Punkt | Wer |
|---|---|---|
| 13 | DJI Pilot 2 / Cloud API: Braucht die Lizenz oder Anmeldung Internet? Alternative: Pilot-2-RTMP an diesen Rechner. | N |
| 14 | DJI-Support: Positionen von Drohne und Fernsteuerung aus den Live-Videodaten (Enterprise) – wie genau, Doku? | N |
| 15 | DJI Mobile SDK V5 (Mini-Relay): Braucht die App-Registrierung (App-Key) Internet? | N |
| 16 | Parrot: Ist ein Linux-Beistellrechner (oder WSL2/Container) erlaubt? | N |
