"""Command line interface: ``dronesim stream | decode | snapshot | scenarios``."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from fractions import Fraction

from . import __version__
from .encoder import EncoderError, EncoderSettings, TsEncoder
from .feed import Feed
from .mpegts import KLV_MODES
from .outputs import (JsonlFileSink, JsonUdpSink, KlvUdpSink, TelemetrySink, is_live_output,
                      open_output, parse_host_port)
from .scenario import ScenarioError, load_preset, load_scenario, preset_names
from .sim import Simulator

DEFAULT_OUTPUT = "udp://127.0.0.1:5000"


def _log(msg: str) -> None:
    print(f"[dronesim] {msg}", file=sys.stderr, flush=True)


def parse_fps(text: str) -> Fraction:
    try:
        fps = Fraction(text).limit_denominator(100_000)
    except (ValueError, ZeroDivisionError):
        raise argparse.ArgumentTypeError(f"invalid frame rate {text!r} (e.g. 25, 29.97, 30000/1001)") from None
    if fps <= 0 or fps > 240:
        raise argparse.ArgumentTypeError("frame rate must be within (0, 240]")
    return fps


def parse_start_time(text: str) -> int:
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid ISO 8601 time {text!r}") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(round(dt.timestamp() * 1e6))


def _scenario_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("Szenario")
    g.add_argument("-s", "--scenario", default="orbit",
                   help=f"Preset ({', '.join(preset_names())}) oder Pfad zu einer TOML-Datei (Standard: orbit)")
    g.add_argument("--lat", type=float, help="Breitengrad des Bezugspunkts (Grad)")
    g.add_argument("--lon", type=float, help="Längengrad des Bezugspunkts (Grad)")
    g.add_argument("--ground-alt", type=float, help="Geländehöhe des Bezugspunkts in m MSL")
    g.add_argument("--altitude", type=float, help="Flughöhe über Grund in m")
    g.add_argument("--speed", type=float, help="Fluggeschwindigkeit in m/s (bestimmt die Schleifendauer)")
    g.add_argument("--loop-duration", type=float, help="Schleifendauer in s (überschreibt --speed)")
    g.add_argument("--radius", type=float, help="Radius für Kreisflug (orbit) in m")
    g.add_argument("--hfov", type=float, help="Fester horizontaler Bildwinkel in Grad (deaktiviert Zoom)")
    g.add_argument("--mission-id", help="Mission ID im KLV (Tag 3)")
    g.add_argument("--width", type=int, default=1280, help="Bildbreite (Standard: 1280)")
    g.add_argument("--height", type=int, default=720, help="Bildhöhe (Standard: 720)")
    g.add_argument("--fps", type=parse_fps, default=Fraction(25), help="Bildrate, z. B. 25, 30, 30000/1001 (Standard: 25)")
    g.add_argument("--start-time", type=parse_start_time,
                   help="Zeitstempel des ersten Frames (ISO 8601, Standard: jetzt)")


def _render_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("Bild")
    g.add_argument("--no-hud", action="store_true", help="Keine eingeblendeten Telemetriedaten")
    g.add_argument("--no-minimap", action="store_true", help="Keine Minikarte mit Sichtkegel")
    g.add_argument("--no-grid", action="store_true", help="Kein 100-m-Raster auf dem Boden")
    g.add_argument("--texture-size", type=int, default=2048, help="Bodentextur in Pixeln (Zweierpotenz, Standard: 2048)")
    g.add_argument("--texture-resolution", type=float, default=0.5, help="Bodentextur in m/Pixel (Standard: 0.5)")
    g.add_argument("--seed", type=int, default=7, help="Zufallsstartwert der Bodentextur")
    g.add_argument("--threads", type=int, help="Render-Threads (Standard: min(4, CPUs))")


def build_scenario(args: argparse.Namespace):
    scenario = load_scenario(args.scenario)
    scenario = scenario.with_overrides(**{
        "origin.lat": args.lat,
        "origin.lon": args.lon,
        "origin.ground_altitude_msl": args.ground_alt,
        "path.altitude_agl": args.altitude,
        "path.radius": args.radius,
        "speed_mps": args.speed,
        "loop_duration_s": args.loop_duration,
        "lens.hfov_deg": args.hfov,
        "metadata.mission_id": args.mission_id,
    })
    if args.hfov is not None:
        scenario.lens.zoom_min_hfov_deg = scenario.lens.zoom_max_hfov_deg = None
    return scenario


def build_renderer(args: argparse.Namespace, sim: Simulator):
    from .render import GroundTexture, Renderer

    texture = GroundTexture(args.texture_size, args.texture_resolution, seed=args.seed,
                            grid_spacing_m=None if args.no_grid else 100.0)
    return Renderer(args.width, args.height, texture, hud=not args.no_hud, minimap=not args.no_minimap,
                    path_ne=sim.path.polyline(400), poi_ne=sim.poi[:2], threads=args.threads)


# ---------------------------------------------------------------------------
# stream
# ---------------------------------------------------------------------------


def cmd_stream(args: argparse.Namespace) -> int:
    scenario = build_scenario(args)
    specs = args.output or [DEFAULT_OUTPUT]
    realtime = args.realtime if args.realtime is not None else any(is_live_output(s) for s in specs)
    sim = Simulator(scenario, args.width, args.height, float(args.fps), args.start_time)

    max_frames = args.frames
    if args.duration is not None:
        max_frames = int(round(args.duration * float(args.fps)))
    if args.loops is not None:
        max_frames = args.loops * sim.frames_per_loop
    if max_frames is None and not any(is_live_output(s) for s in specs):
        max_frames = sim.frames_per_loop
        _log("Nur Datei-Ausgabe ohne Längenangabe: schreibe genau eine (nahtlos wiederholbare) Schleife.")

    settings = EncoderSettings(ffmpeg=args.ffmpeg, vcodec=args.vcodec, preset=args.preset, bitrate=args.bitrate,
                               gop_seconds=args.gop, loglevel=args.ffmpeg_loglevel,
                               extra_output_args=list(args.ffmpeg_arg or []))
    sinks: list[TelemetrySink] = []
    outputs = []
    renderer = None
    encoder = None
    try:
        for spec in args.telemetry_udp or []:
            sinks.append(JsonUdpSink(*parse_host_port(spec)))
        for spec in args.klv_udp or []:
            sinks.append(KlvUdpSink(*parse_host_port(spec)))
        if args.telemetry_file:
            sinks.append(JsonlFileSink(args.telemetry_file))
        renderer = build_renderer(args, sim)
        outputs = [open_output(s, args.ffmpeg, args.ffmpeg_loglevel) for s in specs]
        encoder = TsEncoder(args.width, args.height, args.fps, outputs, settings=settings, klv_mode=args.klv_mode)
        encoder.start()

        _log(f"Szenario '{scenario.name}': {scenario.description}")
        _log(f"Schleife: {sim.loop_duration_s:.1f} s = {sim.frames_per_loop} Frames, "
             f"Pfadlänge {sim.path_length:.0f} m, {args.width}x{args.height} @ {float(args.fps):g} fps")
        _log(f"KLV: MISB ST 0601 ({args.klv_mode}), Ausgabe: {', '.join(o.name for o in outputs)}"
             + (" (Echtzeit)" if realtime else " (so schnell wie möglich)"))
        for spec, out in zip(specs, outputs):
            if spec.startswith("udp://"):
                _log(f"Ansehen: ffplay -fflags nobuffer -flags low_delay {spec.split('?')[0]}")
            server = getattr(out, "server", None)
            if server is not None:
                from .rtsp import local_ip

                lan = local_ip()
                _log(f"RTSP-Server läuft: {server.url()}"
                     + (f"  (im Netzwerk: {server.url(lan)})" if lan and server.host in ("0.0.0.0", "") else ""))
                _log(f"Ansehen: ffplay -rtsp_transport tcp {server.url()}")
        if args.klv_mode == "async":
            _log("Hinweis: FFmpeg 6.x liest asynchrones KLV fehlerhaft (5 Bytes fehlen). 'sync' ist empfohlen.")

        feed = Feed(sim, renderer, encoder, sinks, realtime=realtime, max_frames=max_frames,
                    stats_interval_s=args.stats_interval)
        stats = feed.run()
    except (EncoderError, ScenarioError, OSError, ValueError) as exc:
        _log(f"Fehler: {exc}")
        return 1
    finally:
        if encoder is not None:
            code = encoder.close()
            if encoder.error is not None:
                _log(f"Ausgabefehler: {encoder.error}")
            elif code not in (0, -1):
                _log(f"ffmpeg beendet mit Code {code}")
        else:
            for out in outputs:
                out.close()
        for sink in sinks:
            sink.close()
        if renderer is not None:
            renderer.close()
    inj = encoder.injector if encoder else None
    _log(f"Fertig: {stats.frames} Frames in {stats.elapsed_s:.1f} s, Rendern Ø {stats.render_ms_avg:.1f} ms"
         + (f", KLV eingefügt {inj.klv_inserted}" if inj else "")
         + (f", fehlend {inj.klv_missing}" if inj and inj.klv_missing else ""))
    return 0


# ---------------------------------------------------------------------------
# decode / snapshot / scenarios
# ---------------------------------------------------------------------------


def cmd_decode(args: argparse.Namespace) -> int:
    from .decode import iter_klv_records, iter_ts_chunks

    count = 0
    try:
        for record in iter_klv_records(iter_ts_chunks(args.input, args.ffmpeg)):
            if args.compact:
                v = record.values
                print(json.dumps({
                    "pts_time": None if record.pts is None else round(record.pts / 90000, 3),
                    "lat": v.get("sensor_latitude"), "lon": v.get("sensor_longitude"),
                    "alt": v.get("sensor_true_altitude"), "heading": v.get("platform_heading_angle"),
                    "az": v.get("sensor_relative_azimuth_angle"), "el": v.get("sensor_relative_elevation_angle"),
                    "hfov": v.get("sensor_horizontal_fov"), "vfov": v.get("sensor_vertical_fov"),
                    "center": [v.get("frame_center_latitude"), v.get("frame_center_longitude")],
                }), flush=True)
            else:
                print(json.dumps(record.to_dict()), flush=True)
            count += 1
            if args.count and count >= args.count:
                break
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        return 0
    if count == 0:
        _log("Keine KLV-Metadaten gefunden.")
        return 1
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    from PIL import Image

    scenario = build_scenario(args)
    sim = Simulator(scenario, args.width, args.height, float(args.fps), args.start_time)
    frame = args.frame if args.time is None else int(round(args.time * float(args.fps)))
    state = sim.state(frame)
    renderer = build_renderer(args, sim)
    try:
        Image.fromarray(renderer.render(state)).save(args.output)
    finally:
        renderer.close()
    _log(f"Frame {frame} -> {args.output}")
    if args.json:
        print(json.dumps(state.to_dict(), indent=2))
    return 0


def cmd_scenarios(args: argparse.Namespace) -> int:
    for name in preset_names():
        sc = load_preset(name)
        sim = Simulator(sc, fps=25)
        print(f"{name:10s} {sim.loop_duration_s:6.1f} s  {sim.path_length:6.0f} m  {sc.description}")
    return 0


# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dronesim",
        description="Simulierter Drohnen-Videofeed in Endlosschleife mit MISB ST 0601 KLV-Metadaten "
                    "(Position, Kamerablickwinkel, Sichtkegel) als MPEG-TS über FFmpeg.",
    )
    parser.add_argument("--version", action="version", version=f"dronesim {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="BEFEHL")

    p = sub.add_parser("stream", help="Feed erzeugen und ausgeben (UDP, Datei, stdout, SRT ...)")
    _scenario_args(p)
    _render_args(p)
    g = p.add_argument_group("Ausgabe")
    g.add_argument("-o", "--output", action="append",
                   help="Ziel, mehrfach möglich: rtsp://0.0.0.0:554/drone (eingebauter RTSP-Server, "
                        "Standardport 554), udp://HOST:PORT[?ttl=N], Dateipfad.ts, '-' (stdout) oder jede andere FFmpeg-URL "
                        f"(srt://, tcp://, rist://). Standard: {DEFAULT_OUTPUT}")
    lim = g.add_mutually_exclusive_group()
    lim.add_argument("--duration", type=float, help="Laufzeit in Sekunden")
    lim.add_argument("--loops", type=int, help="Anzahl Schleifen")
    lim.add_argument("--frames", type=int, help="Anzahl Frames")
    rt = g.add_mutually_exclusive_group()
    rt.add_argument("--realtime", dest="realtime", action="store_true", default=None,
                    help="In Echtzeit ausgeben (Standard bei Netzwerk/stdout)")
    rt.add_argument("--no-realtime", dest="realtime", action="store_false",
                    help="So schnell wie möglich (Standard bei reiner Dateiausgabe)")
    g.add_argument("--klv-mode", choices=KLV_MODES, default="sync",
                   help="KLV-Transport: sync = MISB ST 1402 synchron mit PTS (empfohlen), async = ohne PTS")
    g.add_argument("--telemetry-udp", action="append", metavar="HOST:PORT",
                   help="Zusätzlich JSON-Telemetrie (inkl. Sichtkegel) pro Frame per UDP senden")
    g.add_argument("--klv-udp", action="append", metavar="HOST:PORT",
                   help="Zusätzlich rohe KLV-Pakete pro Frame per UDP senden")
    g.add_argument("--telemetry-file", metavar="PFAD", help="JSON-Lines-Telemetrie in Datei schreiben")
    g.add_argument("--stats-interval", type=float, default=10.0, help="Statusmeldung alle N Sekunden")
    e = p.add_argument_group("Encoder (FFmpeg)")
    e.add_argument("--ffmpeg", default="ffmpeg", help="Pfad zu ffmpeg")
    e.add_argument("--vcodec", default="libx264", help="Video-Encoder (Standard: libx264)")
    e.add_argument("--preset", default="veryfast", help="Encoder-Preset (Standard: veryfast)")
    e.add_argument("--bitrate", default="4M", help="Video-Bitrate (Standard: 4M)")
    e.add_argument("--gop", type=float, default=1.0, help="Keyframe-Abstand in Sekunden (Standard: 1)")
    e.add_argument("--ffmpeg-arg", action="append", metavar="ARG",
                   help="Zusätzliches FFmpeg-Ausgabeargument (mehrfach), z. B. --ffmpeg-arg=-pcr_period --ffmpeg-arg=20")
    e.add_argument("--ffmpeg-loglevel", default="warning", help="FFmpeg-Loglevel (Standard: warning)")
    p.set_defaults(func=cmd_stream)

    p = sub.add_parser("decode", help="KLV-Metadaten aus einem Stream lesen (Datei, udp://, srt:// ...)")
    p.add_argument("input", help="TS-Datei, udp://HOST:PORT oder jede FFmpeg-Eingabe")
    p.add_argument("-n", "--count", type=int, help="Nach N Paketen beenden")
    p.add_argument("--compact", action="store_true", help="Nur die wichtigsten Werte ausgeben")
    p.add_argument("--ffmpeg", default="ffmpeg", help="Pfad zu ffmpeg (nur für Nicht-Datei/UDP-Eingaben)")
    p.set_defaults(func=cmd_decode)

    p = sub.add_parser("snapshot", help="Einzelnen Frame als PNG rendern (optional mit JSON-Telemetrie)")
    _scenario_args(p)
    _render_args(p)
    p.add_argument("-o", "--output", default="snapshot.png", help="PNG-Datei (Standard: snapshot.png)")
    p.add_argument("--frame", type=int, default=0, help="Frame-Nummer")
    p.add_argument("--time", type=float, help="Zeitpunkt in Sekunden (statt --frame)")
    p.add_argument("--json", action="store_true", help="Telemetrie des Frames als JSON auf stdout")
    p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("scenarios", help="Verfügbare Szenarien auflisten")
    p.set_defaults(func=cmd_scenarios)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except ScenarioError as exc:
        _log(f"Szenario-Fehler: {exc}")
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
