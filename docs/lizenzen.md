# Lizenzen und Quellen

## Eigener Code

`dronesim`/`dronebridge`: MIT-Lizenz (siehe `pyproject.toml`).

## Abhängigkeiten

| Komponente | Wofür | Lizenz | Version | Offline beschaffbar | Mitgeliefert |
|---|---|---|---|---|---|
| Python | Laufzeit | PSF License | ≥ 3.10 (getestet 3.13) | ja (Installer/Embeddable) | ab Phase 2 im Windows-Paket |
| NumPy | Rechnen | BSD-3-Clause | ≥ 1.24 | ja (Wheel) | ab Phase 2 |
| Pillow | Bilder | MIT-CMU (HPND) | ≥ 10.1 | ja (Wheel) | ab Phase 2 |
| moderngl (optional, `[geo]`) | 3D-Szene (OpenGL) | MIT | ≥ 5.8 | ja (Wheel) | ab Phase 2 |
| FFmpeg (`ffmpeg`, `ffprobe`) | H.264-Kodierung, SRT, RTMP | LGPL 2.1+; mit libx264 **GPL 2+** | entwickelt mit 6.1.1 | ja (statische Builds) | ab Phase 2 `ffmpeg.exe` im Windows-Paket, Lizenztexte beilegen |
| tomli (nur Python < 3.11) | `config.toml` lesen | MIT | ≥ 2.0 | ja (Wheel) | ab Python 3.11 nicht nötig (`tomllib`) |
| Tkinter | Anwendung (GUI) | PSF License (Teil von Python) | – | ja | mit Python |

Neue Ausgabe-Module in Phase 1 (`rtsp_h264`, `rtmp_video`, `cot`) brauchen **keine neue
Abhängigkeit**: RTSP/H.264 und CoT sind in Python geschrieben (nur Standardbibliothek), RTMP nutzt
das ohnehin vorhandene FFmpeg.

## Nicht genutzt, als Alternative vermerkt

| Komponente | Wofür | Lizenz | Hinweis |
|---|---|---|---|
| MediaMTX | RTSP-/RTMP-/SRT-Server | MIT | Einzelne ausführbare Datei, offline nutzbar. Derzeit nicht nötig, weil der eingebaute RTSP-Server und FFmpeg (RTMP-Listen-Modus) reichen. Nur einsetzen, falls SitaWare HQ einen eigenen Server verlangt (siehe `offene-punkte.md` Nr. 11). Dann Version festlegen und Lizenztext beilegen. |

## Geodaten (Szenario `havelberg`)

Luftbilder (DOP20), Geländemodell (DGM1) und 3D-Gebäudemodell (LoD2) des Landes Sachsen-Anhalt.

> © GeoBasis-DE / LVermGeo ST, Datenlizenz Deutschland – Namensnennung – Version 2.0
> (dl-de/by-2.0, https://www.govdata.de/dl-de/by-2-0)

Vermerk im Programm: `© GeoBasis-DE / LVermGeo ST, dl-de/by-2-0 (Daten verändert)`.
Die Daten werden beim ersten Start geladen (ca. 45 MB) und zwischengespeichert. Für den
Offline-Betrieb wird der Zwischenspeicher mitgeliefert (Phase 2). Der Quellenvermerk muss erhalten
bleiben (er wird auch im Videobild eingeblendet).

Die Versionen sind derzeit als Mindestversion angegeben. Die genauen Versionen für das
Offline-Paket werden in Phase 2 festgelegt (`wheels/`, Build-Skript).
