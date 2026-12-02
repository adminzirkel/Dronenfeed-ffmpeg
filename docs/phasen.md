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
| 1.4 | GUI: Häkchen je Ausgabe, Adresse mit „Kopieren“, Status je Ausgabe (aus `@@STATUS`), Selbsttest-Knopf, Ergebnisblatt öffnen, `config.toml` öffnen; Einstellungen in `config.toml` (Kommentare bleiben erhalten) statt `gui.json` | erledigt; unter Linux getestet (Logik, Feed-Steuerung, Fenstertest unter Xvfb mit Python 3.12/Tk). Unter Windows nicht getestet |

**Abnahme Phase 1:** `dronebridge selftest --all` läuft unter Linux grün (8 von 8 Ausgaben), das
Ergebnisblatt wird erzeugt. Offen ist der Test in SitaWare HQ (Teil 2 des Ergebnisblatts, durch den
Nutzer) und die Rückmeldung, welche Ausgaben SitaWare HQ annimmt (`offene-punkte.md`).

Hinweis: Die Anwendung speichert ihre Einstellungen jetzt in `config.toml`. Die alte Datei `gui.json`
(Version 0.2.0) wird nicht mehr gelesen; Szenario, Auflösung und Port bei Bedarf einmal neu wählen.

## Entscheidungen nach den Antworten des Nutzers (2. Dezember 2026)

- SitaWare HQ nimmt Feeds per RTSP (554), RTMP (1935) und UDP-Feed-Driver (12345) an. Diese vier
  Ausgaben stehen vorn und sind (bis auf UDP, das eine Ziel-IP braucht) standardmäßig aktiv. CoT,
  SRT, JSON und KLV bleiben verfügbar, eingeklappt; Entfernen erst nach Rückfrage (Phase 5).
- Beide RTSP-Varianten über Port 554 (ein Server, Pfade `/drone` und `/drone-h264`), weil nur 554
  freigegeben ist.
- Ein einzelner Stream-Rechner (Windows 11 oder Linux). Drohnen: zuerst DJI Mini. Keine Geodaten:
  Standardszenario `orbit`; der Geodaten-Zwischenspeicher entfällt im Offline-Paket.
- Offene Punkte dazu: `offene-punkte.md` (Nr. 7, 11, 13–17).

## Zwischenschritt: Oberfläche überarbeitet (auf Wunsch des Nutzers)

Anwendung im Stil von Führungsinformationssystemen: Kopfleiste mit Zustand und Start/Stopp,
Navigationsleiste (Ausgaben, Quelle, Selbsttest, Protokoll, Hilfe), Karten je Ausgabe mit Schalter,
Statusanzeige, Kopier-Knopf und Einstellungsdialog, Tag/Nacht-Darstellung. Integrierte Hilfe:
Tooltips an allen Elementen, Hinweis „Erste Schritte“, Hilfe-Bereich mit Kurzanleitung und
Erklärungen, F1. Keine neue Abhängigkeit (Tkinter/ttk, Symbole mit Pillow gezeichnet). Unter Linux
getestet (Logik, Fenstertest unter Xvfb mit Python 3.12/Tk); unter Windows nicht getestet.

## Phase 2–5

Noch nicht begonnen.
