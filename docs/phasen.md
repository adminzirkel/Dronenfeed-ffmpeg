# dronebridge – Stand der Phasen

Arbeitsplan siehe `CLAUDE.md`. „Getestet“ heißt hier immer: automatisch unter **Linux** (Entwicklungs-
umgebung). Windows, echte Drohnen und SitaWare HQ testet der Nutzer (Ergebnisblatt, Testlisten).

## Ausgangsstand (vor Phase 1)

- Commit `a26f9bf` (Stand nach PR #2, Version 0.2.0 von dronesim, plus `CLAUDE.md`)
- `pytest -q`: **146 bestanden, 1 übersprungen** (Fenstertest: Tkinter in der Entwicklungsumgebung nicht vorhanden)
- Umgebung: Linux x86_64, Python 3.13.18, FFmpeg 6.1.1, Software-OpenGL (llvmpipe)

## Phase 1 – Ausgabe-Module und Selbsttest

| Schritt | Inhalt | Stand |
|---|---|---|
| 1.1 | Ausgabe-Schnittstelle, `config.toml`, vorhandene Ausgaben als Module (`rtsp_mp2t`, `udp_ts_klv`, `srt`, `json_udp`, `klv_udp`), Befehle `dronebridge run` und `dronebridge outputs` | erledigt, unter Linux getestet |
| 1.2 | neue Module `rtsp_h264` (RTSP, nur H.264-RTP), `rtmp_video` (RTMP, nur Video, `listen`/`push`), `cot` (Cursor on Target über UDP/TCP, Sichtfeld-Polygon, SPI) | erledigt, unter Linux getestet (Empfang mit ffprobe/ffmpeg bzw. XML-Auswertung); nicht mit SitaWare HQ getestet |
| 1.3 | `dronebridge selftest` mit Ergebnisblatt `selftest-ergebnis.md` (alle Ausgaben parallel auf eigenen lokalen Adressen, Prüfung Verbindung/Video/KLV/PTS/Position, leere Spalten für SitaWare HQ) | erledigt; unter Linux `selftest --all` grün (8 von 8). Unter Windows nicht getestet |
| 1.4 | GUI: Häkchen je Ausgabe, Adresse, Status, Selbsttest-Knopf | offen |

## Phase 2–5

Noch nicht begonnen.
