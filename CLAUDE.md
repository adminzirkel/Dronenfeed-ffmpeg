# CLAUDE.md – dronebridge (Weiterentwicklung von dronesim)

Arbeitsanweisung für Claude Code. Sprache im Projekt: Deutsch (Doku, Oberfläche, Commit-Texte),
Code-Bezeichner Englisch. Das bestehende `README.md` (dronesim) bleibt die Referenz für alles, was
schon existiert. Zuerst lesen, dann `pytest -q` laufen lassen und das Ergebnis als Ausgangsstand notieren.

## Ziel

Ein Programm, das Video und Positionsdaten einer Drohne (DJI Matrice 30T, DJI Matrice 4D, DJI Mini,
Parrot ANAFI) übernimmt und beides so ausgibt, dass **SitaWare HQ** es als Video mit Position auf der
Karte anzeigen kann. Ob und über welche Schnittstelle SitaWare HQ Video/Position annimmt, ist
**unbekannt** und wird erst durch Tests ermittelt (siehe Phase 1). Deshalb zuerst mehrere
Ausgabewege bauen, testen, danach die unbrauchbaren abschalten und später den Code entfernen.

## Harte Randbedingungen

- **Offline-fähig.** Installation und Betrieb ohne Internet. Kein winget, kein pip/npm zur Laufzeit,
  kein Download beim Start, keine automatischen Updates, keine Telemetrie an Dritte, keine
  Netzwerkzugriffe außer den konfigurierten Ein- und Ausgängen.
- **Zielsystem Windows 11 (Arbeits-Client).** Annahme: keine Administratorrechte, keine
  Internetverbindung, kein vorinstalliertes Python. Linux (Mint/Ubuntu) bleibt Entwicklungsumgebung.
- **Einfache Installation:** entpacken oder ein Installer, danach Start per Doppelklick.
- Entwicklung läuft unter Linux. **Nichts als „getestet" melden, was nur auf Linux, nur im Simulator
  oder gar nicht lief.** Windows, echte Drohnen und SitaWare HQ testet der Nutzer. Dafür Checklisten
  und einen Selbsttest liefern (siehe unten).
- Keine neue Abhängigkeit ohne Vermerk: Lizenz, offline beschaffbar, Version festgelegt.
- RTSP-Server und Telemetrie-Ausgaben haben keine Authentifizierung. Standard-Bindeadresse
  konfigurierbar halten, in der Doku auf Firewall hinweisen.

## Bestehende Bausteine (wiederverwenden, nicht neu schreiben)

`klv.py` (ST 0601), `mpegts.py` (synchrones KLV nach ST 1402, TS-Demuxer), `rtsp.py` (RTSP-Server,
MP2T über RTP), `outputs.py` (UDP/Datei/stdout/RTSP/FFmpeg), `encoder.py`, `decode.py`, `sim.py`
(Simulator), `gui.py` (Tkinter). Wichtige Erkenntnisse aus dem README:

- Synchrones KLV (stream_type 0x15) ist Standard. FFmpeg 6.x liest asynchrones KLV falsch.
- FFmpeg kann synchrones KLV nicht erzeugen, daher der eigene Injector.
- RTMP/FLV kann kein KLV: über RTMP kommt nur Video.
- RTSP mit MP2T über RTP: Software, die per RTSP nur H.264-RTP akzeptiert, bekommt keine Metadaten.
- Das Szenario `havelberg` lädt beim ersten Start ca. 45 MB Geodaten (Internet). Für Offline-Betrieb
  muss der Zwischenspeicher mitgeliefert werden (Quellenvermerk dl-de/by-2.0 beibehalten).

## Architektur (Zielbild)

```
Quelle (Adapter) ──TelemetrySample + Video-URL──► Kern ──► Ausgabe-Module (einzeln schaltbar)
  sim | replay | dji_cloud                         Verzögerungs-     udp_ts_klv | rtsp_mp2t | srt |
  dji_mini_relay | parrot                          puffer (Sync)     rtsp_h264 | rtmp_video |
                                                                     json_udp | klv_udp | cot
```

- **TelemetrySample** (ein gemeinsames Modell): Zeit (UTC), lat/lon/Höhe MSL und AGL, Heading/Pitch/
  Roll, Gimbal (relativ und absolut), HFOV/VFOV, optional Bildmitte/Eckpunkte, Quelle, Drohnen-ID.
  Das bestehende JSON-Schema aus `sim.py` ist die Vorlage.
- **Quellen-Adapter** liefern Samples (und wenn nötig die Video-URL). Auswahl per Konfiguration oder
  `--source <name>`. `--source auto` probiert die Adapter nacheinander kurz an (Daten da?) und ist nur
  eine Heuristik. Die manuelle Wahl bleibt der Standard.
- **Verzögerungspuffer:** Video kommt meist 1–3 s später als Telemetrie. Verzögerung je Quelle
  konfigurierbar, damit KLV/Track zum Bild passt.
- **Ausgabe-Module** haben eine gemeinsame Schnittstelle (start, stop, status) und werden in
  `config.toml` mit `enabled = true/false` geschaltet. Entfernen = abschalten, Code erst nach
  bestätigtem Test löschen (Phase 5).

## Phasen (in dieser Reihenfolge, jede mit Tests und Commit)

### Phase 1 – Ausgabe-Module und Selbsttest (Quelle bleibt der Simulator)
1. Ausgabe-Schnittstelle und Konfigdatei einführen, vorhandene Ausgaben als Module kapseln.
2. Neue Module: `rtsp_h264` (RTSP, nur H.264-RTP, ohne Metadaten), `rtmp_video` (nur Video;
   Varianten prüfen: FFmpeg im Listen-Modus oder ein mitgelieferter RTSP/RTMP-Server wie MediaMTX,
   dann Lizenz und Offline-Beschaffung vermerken), `cot` (Cursor-on-Target-XML über UDP/TCP: Position
   der Drohne, optional Sichtkegel als Polygon).
3. `dronebridge selftest`: startet alle aktiven Ausgaben parallel auf je eigener Adresse, prüft jede
   technisch selbst (ffprobe/`decode`: Video da? KLV da? PTS gleich?) und schreibt ein
   **Ergebnisblatt** (`selftest-ergebnis.md`) mit einer leeren Spalte „In SitaWare HQ getestet:
   Bild? Position auf Karte? Bemerkung", die der Nutzer von Hand ausfüllt.
4. GUI: Häkchen pro Ausgabe, Adresse zum Kopieren, Status, Selbsttest-Knopf.
Abnahme: Selbsttest läuft unter Linux grün. Das Ergebnisblatt wird erzeugt.

### Phase 2 – Offline-Paket für Windows
- Build-Skript (läuft auf Windows, z. B. PyInstaller im Ordnermodus) erzeugt ein Verzeichnis oder
  eine ZIP mit allem: Python-Laufzeit, Abhängigkeiten, `ffmpeg.exe` (Lizenzhinweis: GPL bei x264,
  Lizenztexte beilegen), Geodaten-Zwischenspeicher, Programmsymbol, `config.toml`.
- Ein Skript für die Firewall-Regel (Port 554/UDP-Ports) zum optionalen Ausführen. Kein Zwang zu
  Administratorrechten (Port 554 braucht unter Windows keine).
- Abhängigkeiten für den Build offline vorhalten (`wheels/`, `pip install --no-index --find-links`).
- Kein Zugriff auf winget oder das Internet im Installer oder beim Start.
- Manuelle **Windows-Testliste** (`docs/windows-test.md`): Start per Doppelklick, Selbsttest,
  Vorschau, Firewall-Abfrage, Neustart, Beenden. Der Nutzer arbeitet sie ab.
- Ohne Grafiktreiber läuft OpenGL in Software (langsam). Hinweis in der Doku, `--msaa 0` und
  kleinere Auflösung als Ausweg.

### Phase 3 – Quellen-Schnittstelle und Replay
- `TelemetrySource`-Schnittstelle und gemeinsames `TelemetrySample` einführen, `sim` als Adapter.
- Adapter `replay`: Videodatei (oder TS mit KLV) plus Telemetrie aus DJI-SRT (ca. 30 Blöcke/s), CSV
  oder KLV, in Echtzeit abspielen, Schleife möglich.
- Verzögerungspuffer und Zeitabgleich.

### Phase 4 – Drohnen-Adapter (je einzeln, je mit Simulator/Attrappe testbar)
Stand der Recherche (Dezember 2026). Offene Punkte früh klären, weil sie den Offline-Betrieb betreffen:

- **dji_cloud (Matrice 30T, 4D):** DJI Cloud API. Pilot 2 (30T mit RC Plus; 4D über Dock 3 und laut
  Release-Notes auch Pilot-to-Cloud) meldet per MQTT, u. a. `thing/product/<SN>/osd` und `/state`.
  Video über Pilot-2-Livestream (RTMP u. a.). Dafür braucht es einen **lokalen MQTT-Broker** im LAN.
  **Zu klären:** Braucht Pilot 2 für die Cloud-API-Lizenz/Anmeldung Internet? Alternative ohne Cloud
  API: Pilot-2-RTMP an den eigenen Rechner. Laut DJI-Support lassen sich bei Enterprise-Drohnen
  Positionen von Drohne und Fernsteuerung aus den Live-Videodaten auslesen (nicht dokumentiert,
  prüfen).
- **dji_mini_relay (Mini 3, 3 Pro, 4 Pro):** keine Cloud API. Nur über eine kleine **Android-App**
  mit dem DJI Mobile SDK V5, die Position per UDP/JSON an den Rechner schickt (Video: RTMP aus DJI
  Fly oder über das SDK). Nur Android. Mini 5 Pro: keine SDK-Unterstützung gefunden. **Zu klären:**
  Braucht die SDK-Registrierung (App-Key) Internet?
- **parrot (ANAFI, Thermal, USA, Ai, UKR):** Olympe (Python) liefert Frames und Metadaten, läuft
  aber auf **Linux**, nicht unter Windows. Für den Windows-Client daher ein kleiner Linux-Beistell-
  Rechner (oder WSL2/Container, falls erlaubt), der Telemetrie per UDP/JSON weiterreicht. Die Drohne
  erlaubt nur einen Video-Client (kein FreeFlight/PDrAW parallel). Parrot nutzt **kein MISB**:
  ANAFI/Thermal/USA „v3"-Format in RTP-Header-Erweiterungen, Ai/UKR Protobuf. Der Adapter rechnet in
  `TelemetrySample` um. Simulator: Parrot Sphinx.
- Gemeinsam: Sichtfeld (HFOV/VFOV) aus Zoomfaktor selbst berechnen, soweit die Quelle es nicht
  liefert. Fehlende Felder als „unbekannt" kennzeichnen, nicht erfinden.

### Phase 5 – Aufräumen
Nach Rückmeldung des Nutzers aus dem Ergebnisblatt: nicht benötigte Ausgabe-Module und ihre Tests,
Konfiguration, GUI-Elemente und Doku entfernen. Vorher Rückfrage mit Liste.

## Arbeitsweise

- Kleine Schritte, pro Schritt Tests (`pytest -q`) und ein Commit. Tests, die FFmpeg/OpenGL/Tkinter
  brauchen, werden ohne diese übersprungen (wie bisher).
- README und `docs/` mitführen: Installation offline, Konfiguration, Ergebnisblatt, Testlisten.
- Bei Unsicherheit über Verhalten von SitaWare HQ, DJI oder Parrot nicht raten. Als offenen Punkt
  in `docs/offene-punkte.md` eintragen und den Nutzer fragen.
- Quellen und Lizenzen (FFmpeg, MediaMTX falls genutzt, Geodaten dl-de/by-2.0) in `docs/lizenzen.md`.

## Offene Fragen an den Nutzer (vor/zu Beginn klären)

1. Welche Ausgaben nimmt SitaWare HQ an (UDP-TS+KLV, RTSP, RTMP, SRT, CoT)? → Ergebnis aus Phase 1.
2. Netzwerk: Gleiche Netze, Multicast erlaubt, feste IPs? Welche Ports sind frei?
3. Windows-Client: Version, Administratorrechte, Grafikkarte, darf ein Linux-Beistellrechner dazu?
4. Dürfen Android-Gerät (Mini-Relay) und ein lokaler MQTT-Broker im Netz betrieben werden?
