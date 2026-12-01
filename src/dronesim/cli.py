"""Command line interface: ``dronesim stream | decode | snapshot | scenarios``."""

from __future__ import annotations

import argparse
import json
import sys
import threading
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

from . import __version__
from .encoder import EncoderError, EncoderSettings, TsEncoder, find_tool
from .feed import Feed
from .mpegts import KLV_MODES
from .outputs import (JsonlFileSink, JsonUdpSink, KlvUdpSink, TelemetrySink, is_live_output,
                      open_output, parse_host_port)
from .config import BridgeConfig, ConfigError
from .scenario import ScenarioError, load_preset, load_scenario, preset_names
from .sim import Simulator

DEFAULT_OUTPUT = "rtsp://0.0.0.0/drone"
DEFAULT_SCENARIO = "havelberg"
FALLBACK_SCENARIO = "orbit"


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
    g.add_argument("-s", "--scenario", default=None,
                   help=f"Preset ({', '.join(preset_names())}) oder Pfad zu einer TOML-Datei "
                        f"(Standard: {DEFAULT_SCENARIO}; falls dessen 3D-Szene nicht verfügbar ist: {FALLBACK_SCENARIO})")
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
    g = p.add_argument_group("Reale 3D-Szene (Szenarien mit [scene] type = \"geo\", z. B. havelberg)")
    g.add_argument("--msaa", type=int, default=4, help="Kantenglättung (Multisampling, 0 = aus, Standard: 4)")
    g.add_argument("--geodata-cache", metavar="ORDNER",
                   help="Zwischenspeicher für heruntergeladene Geodaten (Standard: Benutzer-Cache, "
                        "oder Umgebungsvariable DRONESIM_CACHE)")
    g.add_argument("--no-buildings", action="store_true", help="Keine 3D-Gebäude laden (nur Gelände + Luftbild)")


def build_scenario(args: argparse.Namespace):
    scenario = load_scenario(args.scenario or DEFAULT_SCENARIO)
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


def load_scene(args: argparse.Namespace, scenario):
    """Download/build the real-world 3D scene for ``[scene] type = "geo"`` (else ``None``)."""
    if scenario.scene.type != "geo":
        return None
    from .geoscene import build_geo_scene

    sp = scenario.scene
    _log(f"Lade Geodaten ({sp.provider}, {2 * sp.extent_m:.0f} x {2 * sp.extent_m:.0f} m). "
         "Beim ersten Start dauert das etwas, danach kommen sie aus dem Zwischenspeicher.")
    return build_geo_scene(
        scenario.origin.lat, scenario.origin.lon, scenario.origin.ground_altitude_msl, provider=sp.provider,
        extent_m=sp.extent_m, ortho_fine_extent_m=sp.ortho_fine_extent_m, ortho_fine_mpp=sp.ortho_fine_mpp,
        ortho_coarse_mpp=sp.ortho_coarse_mpp, terrain_mesh_m=sp.terrain_mesh_m,
        buildings=sp.buildings and not getattr(args, "no_buildings", False),
        cache_dir=args.geodata_cache, log=_log)


def build_renderer(args: argparse.Namespace, sim: Simulator, scene=None):
    if scene is None:
        from .render import GroundTexture, Renderer

        texture = GroundTexture(args.texture_size, args.texture_resolution, seed=args.seed,
                                grid_spacing_m=None if args.no_grid else 100.0)
        return Renderer(args.width, args.height, texture, hud=not args.no_hud, minimap=not args.no_minimap,
                        path_ne=sim.path.polyline(400), poi_ne=sim.poi[:2], threads=args.threads)

    from .geoscene import sample_ortho
    from .overlay import Overlay

    try:
        from .render3d import GeoRenderer
    except ImportError as exc:  # pragma: no cover - depends on installation
        raise EncoderError("Für reale 3D-Szenen wird moderngl benötigt: pip install -e \".[geo]\"") from exc
    overlay = Overlay(args.width, args.height, hud=not args.no_hud, minimap=not args.no_minimap,
                      path_ne=sim.path.polyline(400), poi_ne=sim.poi[:2], attribution=scene.attribution,
                      minimap_background=lambda n, e: sample_ortho(scene, n, e))
    sp = sim.scenario.scene
    try:
        renderer = GeoRenderer(args.width, args.height, scene, overlay, samples=args.msaa,
                               visibility_m=sp.visibility_m, sun_azimuth_deg=sp.sun_azimuth_deg,
                               sun_elevation_deg=sp.sun_elevation_deg)
    except ImportError as exc:  # pragma: no cover
        raise EncoderError("Für reale 3D-Szenen wird moderngl benötigt: pip install -e \".[geo]\"") from exc
    except RuntimeError as exc:
        raise EncoderError(f"OpenGL nicht verfügbar: {exc}") from exc
    _log(f"3D-Renderer: OpenGL ({renderer.renderer_name}), Kantenglättung {renderer.samples}x")
    if any(k in renderer.renderer_name.lower() for k in ("llvmpipe", "softpipe", "swiftshader", "software")):
        _log("Hinweis: Es läuft Software-OpenGL ohne Grafikkarte (ca. 7-11 Bilder/s). Für 25 Bilder/s einen "
             "Grafiktreiber verwenden oder entlasten mit --msaa 0 --width 960 --height 540.")
    return renderer


def prepare_world(args: argparse.Namespace):
    """Scenario, optional real-world scene, simulator and renderer.

    If the default scenario's 3D scene is not available (no internet on the very first
    start, OpenGL missing ...), fall back to the synthetic landscape instead of failing.
    An explicitly chosen scenario is not replaced.
    """
    explicit = args.scenario is not None and not getattr(args, "scenario_from_config", False)
    scenario = build_scenario(args)
    try:
        scene = load_scene(args, scenario)
        sim = Simulator(scenario, args.width, args.height, float(args.fps), args.start_time,
                        terrain=scene.terrain if scene is not None else None)
        renderer = build_renderer(args, sim, scene)
        return scenario, scene, sim, renderer
    except Exception as exc:  # noqa: BLE001 - network, data, OpenGL ...
        if explicit or scenario.scene.type != "geo":
            raise
        _log(f"Die 3D-Szene '{scenario.name}' ist nicht verfügbar ({exc}).")
        _log(f"Ersatzweise läuft die synthetische Landschaft (Szenario '{FALLBACK_SCENARIO}').")
    args.scenario = FALLBACK_SCENARIO
    scenario = build_scenario(args)
    sim = Simulator(scenario, args.width, args.height, float(args.fps), args.start_time)
    return scenario, None, sim, build_renderer(args, sim, None)


def _watch_stdin(stop: threading.Event) -> None:
    """Stop when stdin is closed (used by the desktop app to end the feed cleanly)."""
    def run() -> None:
        try:
            while sys.stdin.buffer.read(1024):
                pass
        except (OSError, ValueError, AttributeError):
            pass
        stop.set()

    threading.Thread(target=run, name="stdin-watch", daemon=True).start()


# ---------------------------------------------------------------------------
# stream
# ---------------------------------------------------------------------------


def cmd_stream(args: argparse.Namespace) -> int:
    stop = threading.Event()
    if args.stop_on_stdin_close:
        _watch_stdin(stop)
    specs = args.output or [DEFAULT_OUTPUT]
    realtime = args.realtime if args.realtime is not None else any(is_live_output(s) for s in specs)
    try:
        args.ffmpeg = find_tool(args.ffmpeg)
        scenario, scene, sim, renderer = prepare_world(args)
    except ScenarioError:
        raise
    except Exception as exc:  # noqa: BLE001 - network, data, OpenGL, missing ffmpeg ...
        _log(f"Fehler: {exc}")
        return 1
    if stop.is_set():
        renderer.close()
        return 0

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
    encoder = None
    try:
        for spec in args.telemetry_udp or []:
            sinks.append(JsonUdpSink(*parse_host_port(spec)))
        for spec in args.klv_udp or []:
            sinks.append(KlvUdpSink(*parse_host_port(spec)))
        if args.telemetry_file:
            sinks.append(JsonlFileSink(args.telemetry_file))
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
                    stats_interval_s=args.stats_interval, stop_event=stop)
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
        renderer.close()
    inj = encoder.injector if encoder else None
    _log(f"Fertig: {stats.frames} Frames in {stats.elapsed_s:.1f} s, Rendern Ø {stats.render_ms_avg:.1f} ms"
         + (f", KLV eingefügt {inj.klv_inserted}" if inj else "")
         + (f", fehlend {inj.klv_missing}" if inj and inj.klv_missing else ""))
    return 0



# ---------------------------------------------------------------------------
# run (dronebridge: output modules from config.toml)
# ---------------------------------------------------------------------------


def configure_args(args: argparse.Namespace, cfg) -> None:
    """Fill everything the user did not give on the command line from the configuration."""
    if cfg.source.type != "sim":
        raise ConfigError(f"Quelle '{cfg.source.type}' ist noch nicht verfügbar (geplant ab Phase 3). "
                          "In [source] type = \"sim\" verwenden.")
    if args.scenario is None:
        args.scenario = cfg.source.scenario
        args.scenario_from_config = True
    if args.width is None:
        args.width = int(cfg.video.width)
    if args.height is None:
        args.height = int(cfg.video.height)
    if args.fps is None:
        args.fps = parse_fps(str(cfg.video.fps))
    if args.msaa is None:
        args.msaa = int(cfg.video.msaa)
    if not args.no_hud:
        args.no_hud = not cfg.video.hud


def _status_line(hub, frames: int = 0) -> str:
    return "@@STATUS " + json.dumps({"frames": frames, "modules": [s.to_dict() for s in hub.statuses()]},
                                    ensure_ascii=False)


def run_bridge(args: argparse.Namespace, cfg, *, stop: threading.Event, names: list[str] | None = None,
               status_lines: bool = False, on_ready=None) -> int:
    """Run the simulator with the configured output modules until ``stop`` is set (or the length is reached)."""
    from .modules import build_modules
    from .modules.base import ModuleContext, ModuleHub

    configure_args(args, cfg)
    try:
        args.ffmpeg = find_tool(args.ffmpeg)
        ctx = ModuleContext(bind=cfg.network.bind, ffmpeg=args.ffmpeg, log=_log)
        modules = build_modules(cfg, ctx, names)
    except (EncoderError, ValueError) as exc:
        _log(f"Fehler: {exc}")
        return 1
    if not modules:
        _log("Keine Ausgabe aktiviert. In config.toml bei mindestens einer [outputs.*] enabled = true setzen.")
        return 1
    hub = ModuleHub(modules, _log)
    try:
        scenario, scene, sim, renderer = prepare_world(args)
    except ScenarioError:
        raise
    except Exception as exc:  # noqa: BLE001
        _log(f"Fehler: {exc}")
        return 1

    max_frames = args.frames
    if args.duration is not None:
        max_frames = int(round(args.duration * float(args.fps)))
    settings = EncoderSettings(ffmpeg=args.ffmpeg, bitrate=str(cfg.video.bitrate), loglevel=args.ffmpeg_loglevel)
    encoder = None
    done = threading.Event()
    stats = None
    feed_box: list[Feed] = []

    def frames() -> int:
        return feed_box[0].stats.frames if feed_box else 0

    try:
        hub.start_all()
        if hub.needs_video:
            encoder = TsEncoder(args.width, args.height, args.fps, [hub], settings=settings, klv_mode="sync")
            encoder.start()
        _log(f"Szenario '{scenario.name}': {scenario.description}")
        _log(f"Quelle: Simulator, {args.width}x{args.height} @ {float(args.fps):g} fps, "
             f"Ausgaben: {', '.join(m.name for m in modules)}")
        if status_lines:
            def report() -> None:
                while not done.wait(2.0):
                    print(_status_line(hub, frames()), file=sys.stderr, flush=True)

            print(_status_line(hub), file=sys.stderr, flush=True)
            threading.Thread(target=report, name="status", daemon=True).start()
        if on_ready is not None:
            on_ready(hub)
        feed = Feed(sim, renderer, encoder, [hub], realtime=True, max_frames=max_frames,
                    stats_interval_s=args.stats_interval, stop_event=stop)
        feed_box.append(feed)
        stats = feed.run()
    except (EncoderError, OSError, ValueError) as exc:
        _log(f"Fehler: {exc}")
        return 1
    finally:
        done.set()
        if encoder is not None:
            encoder.close()  # also closes the hub (it is the encoder's output)
        else:
            hub.close()
        renderer.close()
        if status_lines:
            print(_status_line(hub, frames()), file=sys.stderr, flush=True)
    _log(f"Fertig: {stats.frames} Frames in {stats.elapsed_s:.1f} s")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    stop = threading.Event()
    if args.stop_on_stdin_close:
        _watch_stdin(stop)
    try:
        cfg = BridgeConfig.load(args.config)
        names = [n.strip() for n in args.only.split(",") if n.strip()] if args.only else None
        return run_bridge(args, cfg, stop=stop, names=names, status_lines=args.status_lines)
    except ConfigError as exc:
        _log(f"Konfiguration: {exc}")
        return 2


def cmd_selftest(args: argparse.Namespace) -> int:
    from .modules import MODULES
    from .selftest import default_result_path, run_selftest, summary, write_report

    try:
        cfg = BridgeConfig.load(args.config)
    except ConfigError as exc:
        _log(f"Konfiguration: {exc}")
        return 2
    if args.only:
        names = [n.strip() for n in args.only.split(",") if n.strip()]
    elif args.all:
        names = list(MODULES)
    else:
        names = cfg.enabled_outputs()
    unknown = [n for n in names if n not in MODULES]
    if unknown:
        _log(f"Unbekannte Ausgabe: {', '.join(unknown)} (verfügbar: {', '.join(MODULES)})")
        return 2
    if not names:
        _log("Keine Ausgabe aktiviert. In config.toml enabled = true setzen, oder --all / --only verwenden.")
        return 1
    # test-only overrides (config.toml is not changed)
    if args.scenario:
        cfg.source.scenario = args.scenario
    for key in ("width", "height", "fps", "msaa"):
        if getattr(args, key) is not None:
            setattr(cfg.video, key, getattr(args, key))
    run_args = ["--ffmpeg", args.ffmpeg]
    if args.texture_size:
        run_args += ["--texture-size", str(args.texture_size)]
    if args.threads:
        run_args += ["--threads", str(args.threads)]
    _log(f"Selbsttest: {', '.join(names)} (je {args.seconds:g} s, Szenario {cfg.source.scenario})")
    ffprobe = "ffprobe"
    ff = Path(args.ffmpeg)
    if ff.parent != Path(".") and (cand := ff.with_name(ff.name.replace("ffmpeg", "ffprobe"))).is_file():
        ffprobe = str(cand)
    report = run_selftest(cfg, names, seconds=args.seconds, run_args=run_args, log=_log,
                          ready_timeout=args.ready_timeout, ffmpeg=args.ffmpeg, ffprobe=ffprobe)
    path = write_report(report, Path(args.output) if args.output else default_result_path(cfg))
    if args.json:
        from .selftest import report_dict

        Path(args.json).write_text(json.dumps(report_dict(report, path), ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    if report.error:
        print(f"Selbsttest abgebrochen: {report.error}")
    print(summary(report))
    print(f"Ergebnisblatt: {path}")
    return 0 if report.ok else 1


def cmd_outputs(args: argparse.Namespace) -> int:
    from .modules import MODULES, build_modules
    from .modules.base import ModuleContext

    try:
        cfg = BridgeConfig.load(args.config)
    except ConfigError as exc:
        _log(f"Konfiguration: {exc}")
        return 2
    print(f"Konfiguration: {cfg.path}" + ("" if cfg.path and cfg.path.is_file() else " (nicht vorhanden, Standardwerte)"))
    ctx = ModuleContext(bind=cfg.network.bind)
    for name, cls in MODULES.items():
        enabled = bool(cfg.outputs[name].get("enabled"))
        (module,) = build_modules(cfg, ctx, [name])
        print(f"  [{'x' if enabled else ' '}] {name:12s} {cls.carries:18s} {', '.join(module.addresses())}")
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

    try:
        scenario, scene, sim, renderer = prepare_world(args)
    except ScenarioError:
        raise
    except Exception as exc:  # noqa: BLE001
        _log(f"Fehler: {exc}")
        return 1
    frame = args.frame if args.time is None else int(round(args.time * float(args.fps)))
    state = sim.state(frame)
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
    invoked = Path(sys.argv[0]).stem.lower() if sys.argv and sys.argv[0] else ""
    parser = argparse.ArgumentParser(
        prog="dronebridge" if invoked.startswith("dronebridge") else "dronesim",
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
    g.add_argument("--stop-on-stdin-close", action="store_true", help=argparse.SUPPRESS)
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

    p = sub.add_parser("run", help="Feed mit den in config.toml aktivierten Ausgabe-Modulen starten (dronebridge)")
    p.add_argument("-c", "--config", help="Konfigurationsdatei (Standard: config.toml im Programmordner)")
    p.add_argument("--only", metavar="NAMEN", help="nur diese Ausgaben (Komma-Liste), unabhängig von enabled")
    _scenario_args(p)
    _render_args(p)
    p.set_defaults(width=None, height=None, fps=None, msaa=None)
    g = p.add_argument_group("Laufzeit")
    lim = g.add_mutually_exclusive_group()
    lim.add_argument("--duration", type=float, help="Laufzeit in Sekunden (Standard: endlos)")
    lim.add_argument("--frames", type=int, help="Anzahl Frames")
    g.add_argument("--ffmpeg", default="ffmpeg", help="Pfad zu ffmpeg")
    g.add_argument("--ffmpeg-loglevel", default="warning", help="FFmpeg-Loglevel (Standard: warning)")
    g.add_argument("--stats-interval", type=float, default=30.0, help="Statusmeldung alle N Sekunden")
    g.add_argument("--stop-on-stdin-close", action="store_true", help=argparse.SUPPRESS)
    g.add_argument("--status-lines", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("selftest", help="Ausgaben gleichzeitig starten, technisch prüfen und Ergebnisblatt schreiben")
    p.add_argument("-c", "--config", help="Konfigurationsdatei (Standard: config.toml im Programmordner)")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--all", action="store_true", help="alle Ausgabe-Module prüfen (Standard: die aktivierten)")
    which.add_argument("--only", metavar="NAMEN", help="nur diese Ausgaben (Komma-Liste)")
    p.add_argument("--seconds", type=float, default=5.0, help="Prüfdauer je Ausgabe in s (Standard: 5)")
    p.add_argument("-o", "--output", help="Ergebnisblatt (Standard: selftest-ergebnis.md neben config.toml)")
    p.add_argument("--json", metavar="DATEI", help=argparse.SUPPRESS)  # machine-readable result for the app
    p.add_argument("-s", "--scenario", help="Szenario nur für den Test (Standard: aus config.toml)")
    p.add_argument("--width", type=int, help="Bildbreite nur für den Test")
    p.add_argument("--height", type=int, help="Bildhöhe nur für den Test")
    p.add_argument("--fps", type=float, help="Bildrate nur für den Test")
    p.add_argument("--msaa", type=int, help="Kantenglättung nur für den Test (0 = aus)")
    p.add_argument("--texture-size", type=int, help=argparse.SUPPRESS)
    p.add_argument("--threads", type=int, help=argparse.SUPPRESS)
    p.add_argument("--ffmpeg", default="ffmpeg", help="Pfad zu ffmpeg (ffprobe wird daneben gesucht)")
    p.add_argument("--ready-timeout", type=float, default=180.0,
                   help="so lange auf den Start warten (s, Standard: 180; havelberg lädt beim ersten Mal Geodaten)")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("outputs", help="Ausgabe-Module und ihre Adressen laut config.toml anzeigen")
    p.add_argument("-c", "--config", help="Konfigurationsdatei")
    p.set_defaults(func=cmd_outputs)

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

    p = sub.add_parser("gui", help="Desktop-Anwendung mit Fenster öffnen (Start/Stopp per Klick)")
    p.set_defaults(func=lambda a: __import__("dronesim.gui", fromlist=["main"]).main())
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
