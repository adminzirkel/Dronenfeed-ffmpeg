"""Help texts of the desktop app (German): output descriptions, option labels, help topics.

Kept in one place so that the window code stays readable and tests can check that every output and
every option has a description. Nothing here claims how SitaWare HQ is operated (menu names etc.):
that is unknown and part of the user's test (see docs/offene-punkte.md).
"""

from __future__ import annotations

# -- outputs ---------------------------------------------------------------------------------

OUTPUT_HELP: dict[str, dict] = {
    "rtsp_mp2t": {
        "chips": ["VIDEO", "KLV"],
        "short": "Video mit Positionsdaten (KLV) über RTSP. Der Standardweg, zuerst testen.",
        "what": ("Eingebauter RTSP-Server. Er liefert den kompletten MPEG-Transportstrom: H.264-Video und die "
                 "Metadaten (MISB ST 0601: Position, Höhe, Lage, Kamerarichtung, Bildwinkel, Bildecken). "
                 "Mehrere Gegenstellen können gleichzeitig abrufen, per TCP oder UDP."),
        "sitaware": ("Adresse kopieren und in SitaWare HQ dort eintragen, wo eine Videoquelle als Stream-Adresse "
                     "(RTSP-URL) angegeben wird. Prüfen: Erscheint das Bild? Erscheint die Drohne bzw. der "
                     "Bildausschnitt auf der Karte?"),
        "notes": ["Port 554 (Standard für RTSP). Unter Windows sind keine Administratorrechte nötig.",
                  "Programme, die per RTSP nur reines H.264 verstehen, zeigen hier nichts an. Dann "
                  "„RTSP (nur H.264-Video)“ testen."],
        "group": "sitaware",
    },
    "rtsp_h264": {
        "chips": ["VIDEO"],
        "short": "Nur Video über RTSP, wie bei einer IP-Kamera. Ohne Positionsdaten.",
        "what": ("Derselbe RTSP-Server, aber nur das H.264-Video (RFC 6184), so wie es IP-Kameras liefern. "
                 "Keine Metadaten. Gleicher Port 554 wie der Standardweg, aber eigener Pfad: …/drone-h264."),
        "sitaware": "Testen, wenn der Standardweg kein Bild bringt. Adresse kopieren und als RTSP-Quelle eintragen.",
        "notes": ["Keine Position im Stream.", "Beide RTSP-Wege können gleichzeitig laufen (ein Port, zwei Pfade)."],
        "group": "sitaware",
    },
    "udp_ts_klv": {
        "chips": ["VIDEO", "KLV"],
        "short": "Video mit Positionsdaten per UDP, für den UDP-Feed-Driver von SitaWare HQ (Port 12345).",
        "what": ("Der Transportstrom (Video + KLV) wird per UDP an die eingetragene Adresse gesendet: an einen "
                 "einzelnen Rechner (Unicast) oder an eine Multicast-Gruppe, z. B. 239.1.1.1:12345. Das ist der "
                 "klassische Weg nach STANAG 4609."),
        "sitaware": ("In den Einstellungen (Zahnrad) als Ziel die IP-Adresse des SitaWare-Rechners und Port 12345 "
                     "eintragen. In SitaWare HQ den UDP-Feed-Driver auf diesen Port einstellen."),
        "notes": ["Wir senden, SitaWare empfängt: Auf dem SitaWare-Rechner muss Port 12345 (UDP) frei sein.",
                  "Welches Format der UDP-Feed-Driver genau erwartet, zeigt der Test (offener Punkt)."],
        "group": "sitaware",
    },
    "srt": {
        "chips": ["VIDEO", "KLV"],
        "short": "Video mit Positionsdaten über SRT (verlustarm über unsichere Netze).",
        "what": ("SRT überträgt den Transportstrom mit Fehlerkorrektur. Standard: Die Gegenstelle verbindet sich "
                 "hierher (Listener). Alternativ verbindet sich dronebridge zur Gegenstelle (Caller)."),
        "sitaware": "Laut Rückmeldung nimmt SitaWare HQ für Feeds RTSP, RTMP und UDP an, nicht SRT.",
        "notes": ["Im Listener-Modus kann sich genau eine Gegenstelle verbinden.", "Port 9000 (UDP)."],
        "group": "weitere",
    },
    "rtmp_video": {
        "chips": ["VIDEO"],
        "short": "Nur Video über RTMP. RTMP kann keine Positionsdaten transportieren.",
        "what": ("FFmpeg stellt das Video als RTMP-Stream bereit (ohne Neukodierung). Standard: Die Gegenstelle "
                 "holt den Stream ab. Alternativ sendet dronebridge an einen RTMP-Server („push“)."),
        "sitaware": "Adresse kopieren und in SitaWare HQ als RTMP-Quelle eintragen. Bild erscheint nach 1–2 Sekunden.",
        "notes": ["Keine Position im Stream.", "Port 1935."],
        "group": "sitaware",
    },
    "cot": {
        "chips": ["POSITION"],
        "short": "Position, Kamerarichtung und Sichtfeld als Cursor-on-Target-Meldungen (CoT).",
        "what": ("Sendet regelmäßig CoT-Meldungen (XML): die Drohne als Symbol mit Kurs und Geschwindigkeit, die "
                 "Kamerarichtung mit Bildwinkel, das Sichtfeld am Boden als Fläche und die Bildmitte als Punkt."),
        "sitaware": ("In den Einstellungen (Zahnrad) die Adresse eintragen, an der SitaWare HQ CoT empfängt. "
                     "Prüfen: Erscheint das Symbol der Drohne? Wird das Sichtfeld gezeichnet?"),
        "notes": ["Kein Video. Für Video zusätzlich einen Videoweg einschalten.",
                  "Höhe: CoT erwartet Höhe über dem Ellipsoid. Geoidhöhe für das Einsatzgebiet eintragen "
                  "(Deutschland etwa 36–50 m)."],
        "group": "weitere",
    },
    "json_udp": {
        "chips": ["TELEMETRIE"],
        "short": "Telemetrie als JSON per UDP (für eigene Auswertungen, nicht für SitaWare gedacht).",
        "what": ("Eine JSON-Nachricht pro Videobild mit Position, Lage, Kamerawinkeln, Sichtkegel und "
                 "Bildausschnitt als GeoJSON."),
        "sitaware": "Für SitaWare HQ voraussichtlich nicht nötig. Hilfreich zum Prüfen und für eigene Programme.",
        "notes": [],
        "group": "weitere",
    },
    "klv_udp": {
        "chips": ["KLV"],
        "short": "Rohe KLV-Metadaten (MISB ST 0601) per UDP, ohne Video.",
        "what": "Ein KLV-Paket pro Videobild als UDP-Datagramm, ohne Video.",
        "sitaware": "Nur testen, wenn SitaWare HQ Metadaten getrennt vom Video annehmen kann.",
        "notes": [],
        "group": "weitere",
    },
}

CHIP_COLORS = {"VIDEO": "accent", "KLV": "ok", "POSITION": "warn", "TELEMETRIE": "dim"}

# -- options (settings dialog per output) ---------------------------------------------------

OPTION_INFO: dict[str, dict] = {
    "port": {"label": "Port", "help": "Netzwerk-Port dieses Ausgangs (1–65535)."},
    "path": {"label": "Pfad", "help": "Pfad in der Adresse, z. B. /drone."},
    "target": {"label": "Ziel (IP:Port)",
               "help": "Wohin gesendet wird: IP-Adresse des SitaWare-Rechners und Port, z. B. 192.168.1.20:12345. "
                       "Multicast z. B. 239.1.1.1:12345."},
    "ttl": {"label": "Multicast-TTL", "help": "Bei Multicast: wie viele Router das Paket passieren darf.",
            "advanced": True},
    "pkt_size": {"label": "Paketgröße (Bytes)", "help": "UDP-Nutzlast, Vielfaches von 188. Standard 1316.",
                 "advanced": True},
    "mode": {"label": "Modus", "help": "Wer die Verbindung aufbaut."},
    "latency_ms": {"label": "Latenz (ms)", "help": "SRT-Puffer. Größer = robuster, aber mehr Verzögerung.",
                   "advanced": True},
    "app": {"label": "Anwendung", "help": "Erster Teil des RTMP-Pfads, z. B. live.", "advanced": True},
    "stream": {"label": "Stream-Name", "help": "Zweiter Teil des RTMP-Pfads, z. B. drone."},
    "url": {"label": "Ziel-URL (push)", "help": "Nur bei „push“: RTMP-Server, z. B. rtmp://server:1935/live/drone."},
    "transport": {"label": "Übertragung", "help": "Wie die Meldungen übertragen werden."},
    "rate_hz": {"label": "Meldungen pro Sekunde", "help": "Wie oft die Position gesendet wird, z. B. 1."},
    "uid": {"label": "Kennung (UID)", "help": "Eindeutige Kennung der Drohne in CoT.", "advanced": True},
    "callsign": {"label": "Rufname", "help": "Name, der am Symbol angezeigt wird."},
    "type": {"label": "CoT-Typ (Symbol)",
             "help": "Bestimmt das Symbol, Standard a-f-A-M-F-Q (befreundet, Luft, militärisch, UAV).",
             "advanced": True},
    "stale_s": {"label": "Gültigkeit (s)", "help": "So lange gilt eine Meldung, danach wird das Symbol als veraltet "
                                                   "angezeigt oder entfernt.", "advanced": True},
    "view_polygon": {"label": "Sichtfeld zeichnen", "help": "Welche Fläche als Sichtfeld gesendet wird."},
    "spi": {"label": "Bildmitte als Punkt", "help": "Den Punkt in der Bildmitte zusätzlich als eigenen Punkt senden."},
    "geoid_undulation_m": {"label": "Geoidhöhe N (m)",
                           "help": "CoT erwartet die Höhe über dem Ellipsoid = Höhe über Meer + N. "
                                   "Deutschland etwa 36–50 m. 0 = Höhe über Meer unverändert senden."},
    "video_url": {"label": "Video-Adresse (optional)",
                  "help": "Wird in der Meldung mitgeschickt. Manche Programme verknüpfen damit Symbol und Video.",
                  "advanced": True},
}

CHOICES: dict[tuple[str, str], list[tuple[str, str]]] = {
    ("srt", "mode"): [("listener", "Gegenstelle verbindet sich hierher (Listener)"),
                      ("caller", "dronebridge verbindet sich zum Ziel (Caller)")],
    ("rtmp_video", "mode"): [("listen", "Gegenstelle holt den Stream ab (listen)"),
                             ("push", "an einen RTMP-Server senden (push)")],
    ("cot", "transport"): [("udp", "UDP an Ziel senden"), ("tcp", "TCP: zum Ziel verbinden"),
                           ("tcp_listen", "TCP: Gegenstelle verbindet sich auf Port")],
    ("cot", "view_polygon"): [("footprint", "Bildausschnitt am Boden"), ("cone", "Sichtkegel von oben"),
                              ("off", "keins")],
}


def option_info(output: str, key: str) -> dict:
    info = dict(OPTION_INFO.get(key, {"label": key, "help": ""}))
    if (output, key) in CHOICES:
        info["choices"] = CHOICES[(output, key)]
    if output == "srt" and key == "target":
        info["help"] = "Nur im Modus Caller: Gegenstelle als IP:Port."
    if output == "srt" and key == "port":
        info["help"] = "Nur im Modus Listener: Port, auf dem dronebridge wartet (UDP)."
    if output == "cot" and key == "port":
        info["help"] = "Nur bei „TCP: Gegenstelle verbindet sich“: Port, auf dem dronebridge wartet."
    if output == "cot" and key == "target":
        info["help"] = "Bei UDP/TCP: Empfänger der Meldungen als IP:Port, z. B. 192.168.1.20:6969."
    if output == "rtmp_video" and key == "port":
        info["help"] = "Nur im Modus listen: Port des RTMP-Servers (Standard 1935)."
    return info


def option_relevant(output: str, key: str, values: dict) -> bool:
    """Whether a setting matters for the currently chosen mode (others are hidden in the dialog)."""
    if output == "srt":
        if key == "target":
            return values.get("mode") == "caller"
        if key == "port":
            return values.get("mode") != "caller"
    if output == "rtmp_video":
        if key == "url":
            return values.get("mode") == "push"
        if key in ("port", "app", "stream"):
            return values.get("mode") != "push"
    if output == "cot":
        if key == "target":
            return values.get("transport") in ("udp", "tcp")
        if key == "port":
            return values.get("transport") == "tcp_listen"
    return True


def convert_option(default, text):
    """Convert user input to the type of the default value (raises ValueError with a German message)."""
    if isinstance(default, bool):
        return bool(text)
    if isinstance(default, int):
        try:
            return int(str(text).strip())
        except ValueError:
            raise ValueError("ganze Zahl erwartet") from None
    if isinstance(default, float):
        try:
            return float(str(text).strip().replace(",", "."))
        except ValueError:
            raise ValueError("Zahl erwartet") from None
    return str(text).strip()


def validate_options(output: str, values: dict) -> dict[str, str]:
    """Plausibility checks; returns {key: error message} (empty = all fine)."""
    from .outputs import parse_host_port

    errors: dict[str, str] = {}
    for key in ("port", "ttl", "pkt_size", "latency_ms"):
        if key in values:
            v = values[key]
            lo, hi = {"port": (1, 65535), "ttl": (1, 255), "pkt_size": (188, 65424), "latency_ms": (0, 10000)}[key]
            if not lo <= v <= hi:
                errors[key] = f"erlaubt: {lo} bis {hi}"
    if "pkt_size" in values and "pkt_size" not in errors and values["pkt_size"] % 188:
        errors["pkt_size"] = "muss ein Vielfaches von 188 sein"
    needs_target = (output in ("udp_ts_klv", "json_udp", "klv_udp")
                    or (output == "cot" and values.get("transport") in ("udp", "tcp"))
                    or (output == "srt" and values.get("mode") == "caller"))
    if "target" in values and (needs_target or values["target"]):
        try:
            host, port = parse_host_port(values["target"])
            if not host or not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            errors["target"] = "Format IP:Port, z. B. 192.168.1.20:12345"
    if output == "rtmp_video" and values.get("mode") == "push" and not str(values.get("url", "")).startswith(
            ("rtmp://", "rtmps://")):
        errors["url"] = "bei „push“ nötig, beginnt mit rtmp://"
    if output == "cot":
        if values.get("rate_hz", 1) <= 0:
            errors["rate_hz"] = "muss größer als 0 sein"
        if values.get("stale_s", 1) <= 0:
            errors["stale_s"] = "muss größer als 0 sein"
    if "path" in values and not str(values["path"]).strip("/"):
        errors["path"] = "darf nicht leer sein"
    return errors


# -- help topics -----------------------------------------------------------------------------
# Blocks: ("h", text) heading, ("p", text) paragraph, ("steps", [..]) numbered, ("bullets", [..]),
# ("note", text) highlighted hint, ("code", text) address/command.

QUICKSTART_STEPS = [
    "Ausgaben wählen: In „Ausgaben“ die Wege einschalten, die getestet werden sollen. SitaWare HQ nimmt "
    "RTSP, RTMP und UDP an; beide RTSP-Wege und RTMP sind schon eingeschaltet.",
    "Ziel eintragen: Für UDP über das Zahnrad die IP-Adresse des SitaWare-Rechners eintragen (Port 12345).",
    "Selbsttest: Im Bereich „Selbsttest“ prüfen lassen, ob jeder Weg technisch funktioniert.",
    "Start: Oben rechts auf „Start“. Der Status jeder Ausgabe wird grün, sobald Daten fließen bzw. jemand verbunden ist.",
    "In SitaWare HQ einbinden: Adresse mit dem Kopier-Knopf übernehmen und in SitaWare HQ als Quelle eintragen.",
    "Ergebnis notieren: Im Ergebnisblatt (Teil 2) je Weg eintragen: Bild? Position auf Karte? Bemerkung.",
]


def topics() -> list[tuple[str, str, list]]:
    from .modules import MODULES

    out: list[tuple[str, str, list]] = [
        ("start", "Erste Schritte", [
            ("h", "Erste Schritte"),
            ("p", "Diese Anwendung erzeugt einen simulierten Drohnen-Videofeed mit Positionsdaten und gibt ihn "
                  "auf mehreren Wegen gleichzeitig aus. Ziel ist herauszufinden, welchen Weg SitaWare HQ annimmt."),
            ("steps", QUICKSTART_STEPS),
            ("note", "Tipp: Mit der Maus auf einem Bedienelement verweilen zeigt eine kurze Erklärung. "
                     "F1 öffnet diese Hilfe von überall."),
        ]),
        ("ausgaben", "Ausgabewege im Überblick", [
            ("h", "Ausgabewege im Überblick"),
            ("p", "Jeder Weg transportiert etwas anderes. VIDEO = Bild, KLV = Positionsdaten im Videostrom, "
                  "POSITION = Position als eigene Meldung (CoT)."),
            ("bullets", [f"{MODULES[n].title}: {OUTPUT_HELP[n]['short']}" for n in MODULES]),
            ("h2", "Empfohlene Reihenfolge für den Test"),
            ("steps", ["RTSP (MPEG-TS mit KLV): Bild und Position in einem Stream.",
                       "UDP (MPEG-TS mit KLV) an den UDP-Feed-Driver: derselbe Inhalt, von uns an SitaWare gesendet.",
                       "RTSP (nur H.264-Video) und RTMP: nur Bild, falls die Wege mit KLV kein Bild bringen."]),
            ("note", "Laut Rückmeldung nimmt SitaWare HQ Feeds per RTSP (Port 554), RTMP (Port 1935) und "
                     "UDP-Feed-Driver (Port 12345) an. Die übrigen Ausgaben stehen unter „Weitere Ausgaben“."),
        ]),
    ]
    for name, cls in MODULES.items():
        h = OUTPUT_HELP[name]
        blocks: list = [("h", cls.title), ("chips", h["chips"]), ("p", h["what"]),
                        ("h2", "In SitaWare HQ testen"), ("p", h["sitaware"])]
        if h["notes"]:
            blocks += [("h2", "Hinweise"), ("bullets", h["notes"])]
        out.append((f"out:{name}", f"   {cls.title}", blocks))
    out += [
        ("selbsttest", "Selbsttest und Ergebnisblatt", [
            ("h", "Selbsttest und Ergebnisblatt"),
            ("p", "Der Selbsttest startet alle eingeschalteten Ausgaben gleichzeitig auf eigenen Testadressen dieses "
                  "Rechners und prüft jede wie ein Empfänger. Ein laufender Feed wird dabei nicht gestört."),
            ("bullets", ["Verbindung: Kommt eine Verbindung zustande?",
                         "Video: Lässt sich das Bild dekodieren?",
                         "KLV: Sind die Positionsdaten gültig (Prüfsumme)?",
                         "PTS gleich: Passen Positionsdaten und Bild zeitlich genau zusammen?",
                         "Position: Ist die gemeldete Position plausibel?"]),
            ("p", "Danach entsteht das Ergebnisblatt (selftest-ergebnis.md). Teil 1 enthält den automatischen Test, "
                  "Teil 2 eine Tabelle mit den Adressen für SitaWare HQ und leeren Spalten zum Ausfüllen."),
            ("note", "Der Selbsttest zeigt nur, dass dronebridge richtig sendet. Ob SitaWare HQ den Weg annimmt, "
                     "zeigt erst der Test in SitaWare HQ (Teil 2)."),
        ]),
        ("netzwerk", "Netzwerk und Firewall", [
            ("h", "Netzwerk und Firewall"),
            ("p", "Es gibt zwei Arten von Ausgaben:"),
            ("bullets", ["Abholen (RTSP, RTMP): SitaWare verbindet sich zu diesem Rechner. Die angezeigte Adresse "
                         "enthält die IP dieses Rechners.",
                         "Senden (UDP): dronebridge sendet an die eingetragene Ziel-Adresse. Dort muss der "
                         "SitaWare-Rechner stehen (Port 12345). Multicast ist möglich, z. B. 239.1.1.1:12345."]),
            ("h2", "Firewall"),
            ("p", "Beim ersten Start fragt Windows eventuell nach dem Netzwerkzugriff: „Zugriff zulassen“ wählen. "
                  "Benötigte Ports auf diesem Rechner: RTSP 554 (TCP, beide RTSP-Wege), RTMP 1935 (TCP). "
                  "UDP 12345 muss auf dem SitaWare-Rechner frei sein. Weitere Ausgaben: SRT 9000 (UDP), "
                  "CoT 8087 (TCP, nur bei tcp_listen)."),
            ("note", "Die Ausgaben haben keine Anmeldung und keine Verschlüsselung. Zugriff über die Firewall "
                     "begrenzen."),
            ("h2", "Bindeadresse"),
            ("p", "Unter „Quelle“ → Netzwerk: 0.0.0.0 bedeutet alle Netzwerkkarten. Eine bestimmte IP begrenzt die "
                  "Server-Ausgaben auf diese Netzwerkkarte."),
        ]),
        ("probleme", "Probleme lösen", [
            ("h", "Probleme lösen"),
            ("h2", "Kein Bild in SitaWare HQ"),
            ("bullets", ["Läuft der Feed (Status oben grün)? Steht bei der Ausgabe „läuft“ oder „bereit“?",
                         "Adresse genau so übernommen (Kopier-Knopf)? IP dieses Rechners aus Sicht von SitaWare erreichbar?",
                         "Firewall auf beiden Rechnern prüfen.",
                         "Anderen Weg testen, z. B. „RTSP (nur H.264-Video)“."]),
            ("h2", "Ausgabe zeigt „Fehler“"),
            ("bullets", ["Text neben „Fehler“ lesen, im Protokoll stehen Einzelheiten.",
                         "„Port belegt“: anderes Programm nutzt den Port. Über das Zahnrad einen anderen Port wählen.",
                         "Port 554 unter Linux: Installationsskript erneut ausführen oder Port 8554 verwenden."]),
            ("h2", "Erster Start dauert lange"),
            ("p", "Das Szenario Havelberger Dom lädt beim ersten Start Geodaten (ca. 45 MB, etwa 1 Minute). Ohne "
                  "Internet startet ersatzweise die künstliche Landschaft."),
            ("h2", "Bild ruckelt"),
            ("p", "Ohne Grafikkarte wird die 3D-Szene in Software berechnet. Kleinere Auflösung wählen oder ein "
                  "Szenario mit künstlicher Landschaft."),
        ]),
        ("bedienung", "Bedienung und Tastenkürzel", [
            ("h", "Bedienung und Tastenkürzel"),
            ("bullets", ["F1: Hilfe öffnen", "F5: Feed starten oder stoppen", "Strg+1 bis Strg+5: Bereiche wechseln",
                         "Schalter in „Ausgaben“: nur im gestoppten Zustand änderbar, gilt beim nächsten Start",
                         "Zahnrad: Einstellungen einer Ausgabe (Ziel-IP, Port, Modus)",
                         "Fragezeichen: Erklärung zu einer Ausgabe",
                         "Sonne/Mond oben rechts: helle oder dunkle Darstellung"]),
            ("p", "Alle Einstellungen stehen in der Datei config.toml im Programmordner. Die Anwendung ändert dort nur "
                  "einzelne Werte, Kommentare bleiben erhalten."),
        ]),
    ]
    return out
