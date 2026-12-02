"""``dronebridge selftest``: start the selected outputs in parallel, each on its own local address,
check every one of them technically (video decodable? KLV present and valid? KLV PTS = video PTS?
position plausible?) and write the result sheet ``selftest-ergebnis.md`` with empty columns for the
manual test in SitaWare HQ.

The technical test runs on this computer over 127.0.0.1 with free ports, so it never collides with
a running instance and needs no network. The result sheet additionally lists the addresses from
``config.toml`` to enter in SitaWare HQ.
"""

from __future__ import annotations

import copy
import json
import platform
import queue
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .config import BridgeConfig
from .klv import KLVError, decode_uas_local_set
from .modules import MODULES, build_modules
from .modules.base import ModuleContext
from .mpegts import STREAM_TYPE_METADATA, TsDemuxer
from .outputs import child_process_kwargs

RESULT_FILE = "selftest-ergebnis.md"


def self_command() -> list[str]:
    """argv prefix that starts this program again (console interpreter, also when frozen)."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        exe = exe.parent / "python.exe"
    return [str(exe), "-m", "dronesim"]


# -- results ------------------------------------------------------------------------------


@dataclass
class Check:
    label: str
    ok: bool | None  # None = does not apply to this output
    detail: str


@dataclass
class ModuleResult:
    name: str
    title: str
    carries: str
    test_address: str = ""
    address: str = ""  # address from config.toml (for SitaWare HQ)
    checks: list[Check] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and any(c.ok for c in self.checks) and all(c.ok is not False for c in self.checks)

    def check(self, label: str) -> Check | None:
        return next((c for c in self.checks if c.label == label), None)


# -- helpers ------------------------------------------------------------------------------


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def udp_receiver() -> tuple[socket.socket, int]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    s.bind(("127.0.0.1", 0))
    return s, s.getsockname()[1]


def collect_udp(sock: socket.socket, seconds: float) -> list[bytes]:
    out = []
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        sock.settimeout(min(left, 0.5))
        try:
            out.append(sock.recv(65536))
        except socket.timeout:
            continue
        except OSError:
            break
    return out


def read_process(cmd: list[str], seconds: float, timeout: float) -> tuple[bytes, str]:
    """Run ``cmd`` (writing to stdout) and collect its output for ``seconds`` once data flows."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **child_process_kwargs())
    chunks: queue.Queue[bytes] = queue.Queue()
    err: list[bytes] = []

    def pump() -> None:
        assert proc.stdout is not None
        while data := proc.stdout.read1(65536):
            chunks.put(data)
        chunks.put(b"")

    threading.Thread(target=pump, daemon=True).start()
    threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True).start()
    buf = bytearray()
    start = time.monotonic()
    first = None
    while True:
        now = time.monotonic()
        if first is not None and now - first >= seconds:
            break
        if first is None and now - start >= timeout:
            break
        try:
            data = chunks.get(timeout=0.2)
        except queue.Empty:
            continue
        if not data:
            break
        if first is None:
            first = time.monotonic()
        buf += data
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    time.sleep(0.05)
    return bytes(buf), (err[0] if err else b"").decode("utf-8", "replace").strip()


def ffprobe_streams(ffprobe: str, url: str, extra: list[str] | None = None, timeout: float = 30.0) -> tuple[list[dict], str]:
    cmd = [ffprobe, "-v", "error", *(extra or []), "-show_entries", "stream=codec_type,codec_name,width,height",
           "-of", "json", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **child_process_kwargs())
    except subprocess.TimeoutExpired:
        return [], "ffprobe: Zeitüberschreitung"
    try:
        return json.loads(r.stdout or "{}").get("streams", []), r.stderr.strip()
    except json.JSONDecodeError:
        return [], r.stderr.strip()


def count_decoded_frames(ffmpeg: str, src: str, extra: list[str] | None = None, frames: int | None = None,
                         timeout: float = 40.0) -> tuple[int, str]:
    cmd = [ffmpeg, "-v", "error", *(extra or []), "-i", src, "-map", "0:v:0"]
    if frames:
        cmd += ["-frames:v", str(frames)]
    cmd += ["-f", "framemd5", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **child_process_kwargs())
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return sum(1 for line in out.splitlines() if line.startswith("0,")), "Zeitüberschreitung"
    n = sum(1 for line in r.stdout.splitlines() if line.startswith("0,"))
    errors = [line for line in r.stderr.splitlines() if line.strip()]
    return n, errors[-1] if errors else ""


def _video_desc(streams: list[dict]) -> str:
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v is None:
        return "kein Videostrom"
    size = f" {v['width']}x{v['height']}" if v.get("width") else ""
    return f"{v.get('codec_name', '?')}{size}"


def _fmt_pos(lat: float, lon: float, alt: float | None = None) -> str:
    return f"{lat:.5f}, {lon:.5f}" + (f", {alt:.0f} m" if alt is not None else "")


def _plausible(lat, lon) -> bool:
    return isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and -90 <= lat <= 90 and -180 <= lon <= 180 \
        and not (lat == 0 and lon == 0)


def analyze_ts(data: bytes, ffmpeg: str | None, tmpdir: Path, name: str, *, klv_expected: bool = True) -> list[Check]:
    """Video / KLV / PTS / position checks for a captured transport stream."""
    checks: list[Check] = []
    demux = TsDemuxer()
    pes = demux.feed(data) + demux.flush()
    video = [p for p in pes if p.pid in demux.streams and demux.streams[p.pid].is_video]
    klv_pes = [p for p in pes if p.pid in demux.streams and demux.streams[p.pid].is_klv]
    if not data:
        return [Check("Video", False, "keine Daten empfangen")]
    if ffmpeg:
        path = tmpdir / f"{name}.ts"
        path.write_bytes(data)
        n, err = count_decoded_frames(ffmpeg, str(path))
        checks.append(Check("Video", n > 0, f"{n} Bilder dekodiert ({len(data) // 1024} KiB empfangen)"
                            + (f"; {err}" if err and n == 0 else "")))
    else:
        checks.append(Check("Video", bool(video), f"{len(video)} Video-PES (nicht dekodiert: ffmpeg fehlt)"))
    if not klv_expected:
        return checks
    valid, first = 0, None
    for p in klv_pes:
        for pkt in p.klv_packets():
            try:
                values = decode_uas_local_set(pkt)
            except (KLVError, ValueError):
                continue
            valid += 1
            if first is None:
                first = values
    sync = bool(klv_pes) and all(demux.streams[p.pid].stream_type == STREAM_TYPE_METADATA for p in klv_pes)
    total = sum(len(p.klv_packets()) for p in klv_pes)
    checks.append(Check("KLV", valid > 0 and valid == total,
                        f"{valid} von {total} Paketen gültig (ST 0601, Prüfsumme), "
                        + ("synchron (ST 1402)" if sync else "asynchron" if klv_pes else "kein KLV-Strom")))
    video_pts = {p.pts for p in video if p.pts is not None}
    # A capture starts and ends at arbitrary points: a KLV packet right at the edge may belong to a
    # video frame that was cut off. Only KLV inside the captured video time range is judged.
    if video_pts:
        lo, hi = min(video_pts), max(video_pts)
        inner = [p for p in klv_pes if p.pts is not None and lo <= p.pts <= hi]
    else:
        inner = []
    edge = len(klv_pes) - len(inner)
    matched = sum(1 for p in inner if p.pts in video_pts)
    checks.append(Check("PTS gleich", bool(inner) and matched == len(inner),
                        f"{matched} von {len(inner)} KLV-PTS = Video-PTS"
                        + (f" ({edge} am Rand der Aufnahme nicht gewertet)" if edge else "")))
    if first is not None:
        lat, lon = first.get("sensor_latitude"), first.get("sensor_longitude")
        checks.append(Check("Position", _plausible(lat, lon),
                            _fmt_pos(lat, lon, first.get("sensor_true_altitude")) if _plausible(lat, lon) else "unplausibel"))
    else:
        checks.append(Check("Position", False, "keine Position im KLV"))
    return checks


def _na(*labels: str, why: str = "entfällt (nur Video)") -> list[Check]:
    return [Check(label, None, why) for label in labels]


# -- minimal RTSP client (MP2T over TCP-interleaved RTP) ----------------------------------


def rtsp_capture_mp2t(url: str, seconds: float, timeout: float = 30.0) -> bytes:
    """Receive the transport stream of an RTSP MP2T stream (RTP payload type 33) via TCP."""
    rest = url[len("rtsp://"):]
    hostport, _, path = rest.partition("/")
    host, _, port = hostport.partition(":")
    sock = socket.create_connection((host, int(port or 554)), timeout=timeout)
    buf = bytearray()
    cseq = 0

    def request(method: str, target: str, headers: dict[str, str]) -> dict[str, str]:
        nonlocal cseq, buf
        cseq += 1
        lines = [f"{method} {target} RTSP/1.0", f"CSeq: {cseq}", *(f"{k}: {v}" for k, v in headers.items())]
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        while b"\r\n\r\n" not in buf:
            data = sock.recv(65536)
            if not data:
                raise ConnectionError("RTSP-Verbindung geschlossen")
            buf += data
        head, _, tail = bytes(buf).partition(b"\r\n\r\n")
        text = head.decode("utf-8", "replace")
        status = int(text.split()[1])
        hdrs = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in text.split("\r\n")[1:])}
        n = int(hdrs.get("content-length", 0))
        while len(tail) < n:
            tail += sock.recv(65536)
        buf = bytearray(tail[n:])
        if status != 200:
            raise ConnectionError(f"RTSP {method}: {status}")
        return hdrs

    try:
        request("DESCRIBE", url, {"Accept": "application/sdp"})
        h = request("SETUP", url.rstrip("/") + "/trackID=0", {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
        session = h.get("session", "").split(";")[0]
        request("PLAY", url, {"Session": session, "Range": "npt=0.000-"})
        ts = bytearray()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while len(buf) < 4 or len(buf) < 4 + struct.unpack("!H", bytes(buf[2:4]))[0]:
                sock.settimeout(max(0.1, end - time.monotonic() + 5))
                data = sock.recv(65536)
                if not data:
                    return bytes(ts)
                buf += data
            if buf[0] != 0x24:  # '$'
                raise ConnectionError("unerwartete Daten im RTSP-Datenstrom")
            channel, n = buf[1], struct.unpack("!H", bytes(buf[2:4]))[0]
            pkt = bytes(buf[4 : 4 + n])
            del buf[: 4 + n]
            if channel == 0 and len(pkt) > 12 and pkt[1] & 0x7F == 33:
                cc = pkt[0] & 0x0F
                ts += pkt[12 + 4 * cc :]
        try:  # the reply would be mixed with RTP data: send without waiting for it
            sock.sendall(f"TEARDOWN {url} RTSP/1.0\r\nCSeq: {cseq + 1}\r\nSession: {session}\r\n\r\n".encode())
        except OSError:
            pass
        return bytes(ts)
    finally:
        sock.close()


# -- probes: prepare a local test address, then check -------------------------------------


class Probe:
    """Test of one output module: ``prepare`` adapts the module options to a local test address
    (and starts receivers that must exist before the program sends), ``check`` runs the checks."""

    def __init__(self, name: str, options: dict, tools: dict[str, str | None], tmpdir: Path, seconds: float) -> None:
        self.name = name
        self.options = options
        self.ffmpeg = tools.get("ffmpeg")
        self.ffprobe = tools.get("ffprobe")
        self.tmpdir = tmpdir
        self.seconds = seconds
        #: real port -> test port, shared by all probes of one run (outputs sharing a port keep sharing it)
        self.port_map: dict[tuple[str, int], int] = {}

    def test_port(self, kind: str, real_port: int) -> int:
        key = (kind, int(real_port))
        if key not in self.port_map:
            self.port_map[key] = free_port(socket.SOCK_STREAM if kind == "tcp" else socket.SOCK_DGRAM)
        return self.port_map[key]

    def prepare(self) -> None:
        """Change ``self.options`` in place."""

    def check(self) -> list[Check]:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def need_tools(self, *names: str) -> list[Check] | None:
        missing = [n for n in names if not getattr(self, n)]
        if missing:
            return [Check("Werkzeug", False, f"{', '.join(missing)} nicht gefunden - nicht prüfbar")]
        return None


class RtspMp2tProbe(Probe):
    def prepare(self) -> None:
        self.options["port"] = self.test_port("tcp", self.options["port"])
        self.url = f"rtsp://127.0.0.1:{self.options['port']}/{str(self.options['path']).strip('/')}"

    def check(self) -> list[Check]:
        checks = []
        if self.ffprobe:
            streams, err = ffprobe_streams(self.ffprobe, self.url, ["-rtsp_transport", "tcp"])
            kinds = {(s.get("codec_type"), s.get("codec_name")) for s in streams}
            ok = ("video", "h264") in kinds and ("data", "klv") in kinds
            checks.append(Check("Verbindung", ok, f"ffprobe (RTSP/TCP): {', '.join(sorted(n for _, n in kinds if n)) or err or 'keine Streams'}"))
        try:
            data = rtsp_capture_mp2t(self.url, self.seconds)
        except (OSError, ConnectionError, ValueError) as exc:
            return checks + [Check("Video", False, f"RTSP-Empfang: {exc}")]
        return checks + analyze_ts(data, self.ffmpeg, self.tmpdir, self.name)


class RtspH264Probe(Probe):
    def prepare(self) -> None:
        self.options["port"] = self.test_port("tcp", self.options["port"])
        self.url = f"rtsp://127.0.0.1:{self.options['port']}/{str(self.options['path']).strip('/')}"

    def check(self) -> list[Check]:
        if (missing := self.need_tools("ffmpeg", "ffprobe")) is not None:
            return missing
        streams, err = ffprobe_streams(self.ffprobe, self.url, ["-rtsp_transport", "tcp"])
        names = sorted(s.get("codec_name", "?") for s in streams)
        only_video = names == ["h264"]
        checks = [Check("Verbindung", only_video,
                        f"ffprobe (RTSP/TCP): {', '.join(names) or err or 'keine Streams'}"
                        + ("" if only_video else " (erwartet: nur h264)"))]
        frames = int(round(self.seconds * 25))
        n, err = count_decoded_frames(self.ffmpeg, self.url, ["-rtsp_transport", "tcp"], frames=frames)
        checks.append(Check("Video", n > 0, f"{n} Bilder dekodiert ({_video_desc(streams)})" + (f"; {err}" if n == 0 and err else "")))
        return checks + _na("KLV", "PTS gleich", "Position")


class UdpTsProbe(Probe):
    def prepare(self) -> None:
        self.sock, port = udp_receiver()
        self.options["target"] = f"127.0.0.1:{port}"
        self.options["ttl"] = 1

    def check(self) -> list[Check]:
        packets = collect_udp(self.sock, self.seconds)
        data = b"".join(packets)
        conn = Check("Verbindung", bool(packets), f"{len(packets)} UDP-Datagramme empfangen")
        return [conn] + analyze_ts(data, self.ffmpeg, self.tmpdir, self.name) if packets else [conn]

    def close(self) -> None:
        self.sock.close()


class SrtProbe(Probe):
    def prepare(self) -> None:
        self.options.update(mode="listener", port=free_port(socket.SOCK_DGRAM))
        self.url = f"srt://127.0.0.1:{self.options['port']}?mode=caller&latency={int(self.options['latency_ms']) * 1000}"

    def check(self) -> list[Check]:
        if (missing := self.need_tools("ffmpeg")) is not None:
            return missing
        cmd = [self.ffmpeg, "-v", "error", "-f", "data", "-i", self.url, "-map", "0", "-c", "copy", "-f", "data", "pipe:1"]
        data, err = read_process(cmd, self.seconds, timeout=20)
        checks = [Check("Verbindung", bool(data), "SRT (caller) verbunden" if data else f"keine Daten: {err or 'Zeitüberschreitung'}")]
        return checks + analyze_ts(data, self.ffmpeg, self.tmpdir, self.name) if data else checks


class RtmpProbe(Probe):
    def prepare(self) -> None:
        self.mode = self.options["mode"]
        self.port = free_port()
        self.path = f"{str(self.options['app']).strip('/')}/{str(self.options['stream']).strip('/')}"
        self.url = f"rtmp://127.0.0.1:{self.port}/{self.path}"
        self.receiver = None
        if self.mode == "push" and self.ffmpeg:
            # local RTMP server that receives the published stream
            self.file = self.tmpdir / f"{self.name}.flv"
            self.receiver = subprocess.Popen(
                [self.ffmpeg, "-v", "error", "-y", "-listen", "1", "-timeout", "600", "-i", self.url, "-map", "0",
                 "-c", "copy", "-flvflags", "no_duration_filesize", str(self.file)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **child_process_kwargs())
            self.options["url"] = self.url
        else:
            self.options["port"] = self.port

    def check(self) -> list[Check]:
        if (missing := self.need_tools("ffmpeg", "ffprobe")) is not None:
            return missing
        if self.mode == "push":
            time.sleep(self.seconds)
            self.receiver.terminate()
            try:
                err = self.receiver.communicate(timeout=10)[1].decode("utf-8", "replace").strip()
            except subprocess.TimeoutExpired:
                self.receiver.kill()
                err = ""
            if not self.file.exists() or self.file.stat().st_size == 0:
                return [Check("Verbindung", False, f"nichts empfangen (push an {self.url}) {err}".strip())]
            src, extra, frames = str(self.file), [], None
            checks = [Check("Verbindung", True, f"push an lokalen RTMP-Server, {self.file.stat().st_size // 1024} KiB")]
        else:
            src, extra, frames = self.url, ["-analyzeduration", "1000000"], int(round(self.seconds * 25))
            checks = []
        streams, err = ffprobe_streams(self.ffprobe, src, extra)
        names = sorted(s.get("codec_name", "?") for s in streams)
        if self.mode != "push":
            checks.append(Check("Verbindung", names == ["h264"], f"ffprobe (RTMP): {', '.join(names) or err or 'keine Streams'}"))
        n, err = count_decoded_frames(self.ffmpeg, src, extra, frames=frames)
        checks.append(Check("Video", n > 0, f"{n} Bilder dekodiert ({_video_desc(streams)})" + (f"; {err}" if n == 0 and err else "")))
        return checks + _na("KLV", "PTS gleich", "Position", why="entfällt (RTMP kann kein KLV)")

    def close(self) -> None:
        if self.receiver is not None and self.receiver.poll() is None:
            self.receiver.kill()
            self.receiver.wait()


class CotProbe(Probe):
    def prepare(self) -> None:
        self.transport = self.options["transport"]
        self.sock = None
        self.server = None
        if self.transport == "udp":
            self.sock, port = udp_receiver()
            self.options["target"] = f"127.0.0.1:{port}"
        elif self.transport == "tcp":
            self.server = socket.create_server(("127.0.0.1", 0))
            self.options["target"] = f"127.0.0.1:{self.server.getsockname()[1]}"
        else:
            self.options["port"] = free_port()

    def _receive(self, seconds: float) -> list[bytes]:
        if self.sock is not None:
            return collect_udp(self.sock, seconds)
        if self.server is not None:
            self.server.settimeout(15)
            conn, _ = self.server.accept()
        else:
            conn = socket.create_connection(("127.0.0.1", int(self.options["port"])), timeout=15)
        data = bytearray()
        end = time.monotonic() + seconds
        with conn:
            while (left := end - time.monotonic()) > 0:
                conn.settimeout(min(left, 0.5))
                try:
                    chunk = conn.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                data += chunk
        return [b"<?xml" + part for part in bytes(data).split(b"<?xml")[1:]]

    def check(self) -> list[Check]:
        rate = float(self.options["rate_hz"])
        seconds = max(self.seconds, 2.5 / rate)
        try:
            docs = self._receive(seconds)
        except OSError as exc:
            return [Check("Verbindung", False, f"CoT über {self.transport}: {exc}")]
        events = []
        bad = 0
        for d in docs:
            try:
                events.append(ET.fromstring(d))
            except ET.ParseError:
                bad += 1
        drone = [e for e in events if e.get("uid") == self.options["uid"]]
        checks = [Check("Verbindung", bool(drone) and not bad,
                        f"{len(events)} CoT-Meldungen über {self.transport} ({len(drone)} Drohne"
                        + (f", {bad} fehlerhaft" if bad else "") + f"; {rate:g}/s eingestellt)")]
        checks += _na("Video", why="entfällt (nur Position)") + _na("KLV", "PTS gleich", why="entfällt (CoT)")
        if drone:
            pt = drone[-1].find("point")
            lat, lon = float(pt.get("lat")), float(pt.get("lon"))
            sensor = drone[-1].find("detail/sensor")
            extra = []
            if sensor is not None:
                extra.append(f"Sensor {float(sensor.get('fov')):.1f}° x {float(sensor.get('vfov')):.1f}°")
            polys = [e for e in events if e.get("type") == "u-d-f"]
            spis = [e for e in events if e.get("type") == "b-m-p-s-p-i"]
            if self.options["view_polygon"] != "off":
                extra.append(f"{len(polys)} Sichtfeld-Polygone")
            if self.options["spi"]:
                extra.append(f"{len(spis)} Bildmitte-Punkte")
            geoid = float(self.options["geoid_undulation_m"])
            hae = f"{_fmt_pos(lat, lon, float(pt.get('hae')))} HAE" + (" (Geoidhöhe 0 eingestellt = MSL)" if geoid == 0 else "")
            checks.append(Check("Position", _plausible(lat, lon) and sensor is not None, f"{hae}; " + ", ".join(extra)))
        else:
            checks.append(Check("Position", False, "keine Drohnen-Meldung"))
        return checks

    def close(self) -> None:
        for s in (self.sock, self.server):
            if s is not None:
                s.close()


class JsonUdpProbe(Probe):
    def prepare(self) -> None:
        self.sock, port = udp_receiver()
        self.options["target"] = f"127.0.0.1:{port}"

    def check(self) -> list[Check]:
        docs = []
        bad = 0
        for d in collect_udp(self.sock, self.seconds):
            try:
                docs.append(json.loads(d))
            except (json.JSONDecodeError, UnicodeDecodeError):
                bad += 1
        ok = bool(docs) and not bad and all(d.get("type") == "dronesim.telemetry" for d in docs)
        checks = [Check("Verbindung", ok, f"{len(docs)} JSON-Nachrichten" + (f", {bad} fehlerhaft" if bad else ""))]
        checks += _na("Video", why="entfällt (nur Telemetrie)") + _na("KLV", "PTS gleich", why="entfällt (JSON)")
        if docs:
            p = docs[-1].get("platform", {})
            lat, lon = p.get("latitude"), p.get("longitude")
            fp = docs[-1].get("footprint", {}).get("polygon_geojson")
            checks.append(Check("Position", _plausible(lat, lon),
                                (_fmt_pos(lat, lon, p.get("altitude_msl_m")) if _plausible(lat, lon) else "unplausibel")
                                + ("; Sichtkegel-Polygon vorhanden" if fp else "; kein Sichtkegel-Polygon")))
        else:
            checks.append(Check("Position", False, "keine Nachricht"))
        return checks

    def close(self) -> None:
        self.sock.close()


class KlvUdpProbe(JsonUdpProbe):
    def check(self) -> list[Check]:
        valid, first = 0, None
        packets = collect_udp(self.sock, self.seconds)
        for d in packets:
            try:
                values = decode_uas_local_set(d)
            except (KLVError, ValueError):
                continue
            valid += 1
            first = first or values
        checks = [Check("Verbindung", bool(packets), f"{len(packets)} Datagramme"),
                  *_na("Video", why="entfällt (nur Telemetrie)"),
                  Check("KLV", valid > 0 and valid == len(packets), f"{valid} von {len(packets)} Paketen gültig (ST 0601)"),
                  *_na("PTS gleich", why="entfällt (ohne Video)")]
        if first:
            lat, lon = first.get("sensor_latitude"), first.get("sensor_longitude")
            checks.append(Check("Position", _plausible(lat, lon), _fmt_pos(lat, lon, first.get("sensor_true_altitude"))))
        else:
            checks.append(Check("Position", False, "keine Position"))
        return checks


PROBES: dict[str, type[Probe]] = {
    "rtsp_mp2t": RtspMp2tProbe, "rtsp_h264": RtspH264Probe, "udp_ts_klv": UdpTsProbe, "srt": SrtProbe,
    "rtmp_video": RtmpProbe, "cot": CotProbe, "json_udp": JsonUdpProbe, "klv_udp": KlvUdpProbe,
}


# -- orchestration --------------------------------------------------------------------------


@dataclass
class SelftestReport:
    results: list[ModuleResult]
    started: datetime
    config_path: str
    scenario: str
    video: str
    seconds: float
    tools: dict[str, str | None]
    log_tail: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.results) and all(r.ok for r in self.results)


def _tool(name: str) -> str | None:
    from .encoder import EncoderError, find_tool

    try:
        return find_tool(name)
    except EncoderError:
        return None


def _ffmpeg_version(ffmpeg: str | None) -> str:
    if not ffmpeg:
        return "nicht gefunden"
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-version"], capture_output=True, text=True, timeout=10,
                             **child_process_kwargs()).stdout
        return out.split()[2] if out.startswith("ffmpeg version") else "?"
    except (OSError, subprocess.SubprocessError, IndexError):
        return "?"


def run_selftest(cfg: BridgeConfig, names: list[str], *, seconds: float = 5.0, run_args: list[str] | None = None,
                 log: Callable[[str], None] = lambda m: None, ready_timeout: float = 180.0,
                 command: list[str] | None = None, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> SelftestReport:
    """Run the self test for the output modules ``names`` and return the report."""
    started = datetime.now()
    tools = {"ffmpeg": _tool(ffmpeg), "ffprobe": _tool(ffprobe)}
    real_ctx = ModuleContext(bind=cfg.network.bind, log=lambda m: None)
    addresses = {m.name: ", ".join(m.addresses()) for m in build_modules(cfg, real_ctx, names)}
    report = SelftestReport([], started, str(cfg.path or "(Standardwerte)"), cfg.source.scenario,
                            f"{cfg.video.width}x{cfg.video.height} @ {cfg.video.fps:g} fps", seconds, tools)

    test_cfg = copy.deepcopy(cfg)
    test_cfg.network.bind = "127.0.0.1"
    tmp = tempfile.TemporaryDirectory(prefix="dronebridge-selftest-")
    tmpdir = Path(tmp.name)
    probes: list[Probe] = []
    proc = None
    port_map: dict[tuple[str, int], int] = {}
    try:
        for name in names:
            opts = {**test_cfg.outputs[name], "enabled": True}
            probe = PROBES[name](name, opts, tools, tmpdir, seconds)
            probe.port_map = port_map
            probe.prepare()
            test_cfg.outputs[name] = opts
            probes.append(probe)
        for name in test_cfg.outputs:
            if name not in names:
                test_cfg.outputs[name]["enabled"] = False
        cfg_path = test_cfg.save(tmpdir / "selftest.toml")

        cmd = [*(command or self_command()), "run", "-c", str(cfg_path), "--only", ",".join(names),
               "--status-lines", "--stop-on-stdin-close", *(run_args or [])]
        log("Starte: " + " ".join(cmd[-8:]))
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", **child_process_kwargs())
        ready = threading.Event()
        lines: list[str] = []

        def follow() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                line = line.rstrip()
                if line.startswith("[dronesim] "):
                    line = line[len("[dronesim] "):]
                if line.startswith("@@STATUS "):
                    try:
                        if json.loads(line[9:]).get("frames", 0) >= 10:
                            ready.set()
                    except json.JSONDecodeError:
                        pass
                    continue
                lines.append(line)
                log(line)
            ready.set()

        threading.Thread(target=follow, daemon=True).start()
        end = time.monotonic() + ready_timeout
        while not ready.wait(0.5):
            if time.monotonic() > end:
                break
        if proc.poll() is not None or not ready.is_set():
            report.error = ("Programm beendet, bevor die Ausgaben bereit waren" if proc.poll() is not None
                            else f"Ausgaben nach {ready_timeout:.0f} s nicht bereit")
            report.log_tail = lines[-15:]
            return report
        log(f"Ausgaben bereit, prüfe {len(probes)} Ausgabe(n) parallel je {seconds:g} s ...")

        results: dict[str, ModuleResult] = {}

        def run_probe(p: Probe) -> None:
            cls = MODULES[p.name]
            r = ModuleResult(p.name, cls.title, cls.carries, address=addresses.get(p.name, ""))
            r.test_address = ", ".join(build_modules(test_cfg, ModuleContext(bind="127.0.0.1", log=lambda m: None),
                                                     [p.name])[0].addresses())
            try:
                r.checks = p.check()
            except Exception as exc:  # noqa: BLE001 - report, do not abort the other tests
                r.error = f"{type(exc).__name__}: {exc}"
            results[p.name] = r

        threads = [threading.Thread(target=run_probe, args=(p,), daemon=True) for p in probes]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=seconds + 120)
        for p in probes:
            r = results.get(p.name)
            if r is None:
                cls = MODULES[p.name]
                r = ModuleResult(p.name, cls.title, cls.carries, address=addresses.get(p.name, ""), error="Zeitüberschreitung")
            report.results.append(r)
        report.log_tail = lines[-15:]
        return report
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.wait(timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
        for p in probes:
            try:
                p.close()
            except OSError:
                pass
        tmp.cleanup()


# -- result sheet -----------------------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _mark(c: Check | None) -> str:
    if c is None:
        return "–"
    sym = "–" if c.ok is None else ("✔" if c.ok else "✘")
    return _cell(f"{sym} {c.detail}")


def render_report(rep: SelftestReport, version: str = "") -> str:
    from . import __version__

    t = rep.started
    lines = [
        "# dronebridge – Ergebnisblatt Selbsttest",
        "",
        f"- Datum: {t:%d.%m.%Y %H:%M} (Ortszeit)",
        f"- Rechner: {platform.node() or '?'}, {platform.system()} {platform.release()} ({platform.machine()})",
        f"- dronebridge {version or __version__}, Python {platform.python_version()}, "
        f"FFmpeg {_ffmpeg_version(rep.tools.get('ffmpeg'))}, ffprobe {'vorhanden' if rep.tools.get('ffprobe') else 'nicht gefunden'}",
        f"- Konfiguration: `{rep.config_path}`",
        f"- Quelle: Simulator, Szenario `{rep.scenario}`, {rep.video}; Prüfdauer je Ausgabe: {rep.seconds:g} s",
        "",
        "## 1. Technischer Selbsttest (automatisch)",
        "",
        "Alle Ausgaben liefen gleichzeitig auf diesem Rechner, jede auf einer eigenen Adresse "
        "(127.0.0.1, freie Ports). Geprüft wurde jeweils als Empfänger: Verbindung, Video dekodierbar, "
        "KLV gültig, KLV-Zeitstempel gleich Video-Zeitstempel, Position plausibel.",
        "",
    ]
    if rep.error:
        lines += [f"**Selbsttest abgebrochen:** {rep.error}", ""]
        if rep.log_tail:
            lines += ["```", *rep.log_tail, "```", ""]
    total = len(rep.results)
    good = sum(1 for r in rep.results if r.ok)
    if rep.results:
        lines += [f"**Ergebnis: {good} von {total} Ausgaben technisch in Ordnung.**", "",
                  "| Ausgabe | Inhalt | Ergebnis | Verbindung | Video | KLV | PTS gleich | Position |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in rep.results:
            verdict = "**OK**" if r.ok else "**FEHLER**"
            if r.error:
                verdict += f" ({_cell(r.error)})"
            lines.append(f"| `{r.name}` | {r.carries} | {verdict} | {_mark(r.check('Verbindung') or r.check('Werkzeug'))} | "
                         f"{_mark(r.check('Video'))} | {_mark(r.check('KLV'))} | {_mark(r.check('PTS gleich'))} | "
                         f"{_mark(r.check('Position'))} |")
        lines += ["", "✔ = in Ordnung, ✘ = Fehler, – = entfällt für diese Ausgabe.", ""]
    lines += [
        "## 2. Test in SitaWare HQ (von Hand ausfüllen)",
        "",
        "Programm mit denselben Ausgaben starten (Anwendung „Drohnenfeed“ oder `dronebridge run`) und jede "
        "Adresse in SitaWare HQ einbinden. `<Ziel>`-Adressen: dort muss der SitaWare-Rechner stehen "
        "(in `config.toml` eintragen). Ergebnis bitte eintragen und das Blatt zurückgeben.",
        "",
        "| Ausgabe | Inhalt | Adresse für SitaWare HQ | In SitaWare HQ getestet: Bild? | Position auf Karte? | Bemerkung |",
        "|---|---|---|---|---|---|",
    ]
    names = [r.name for r in rep.results] or []
    for r in rep.results:
        hint = " ⚠ Ziel ist dieser Rechner: IP des SitaWare-Rechners in config.toml eintragen" \
            if _is_loopback_target(r.address) else ""
        lines.append(f"| `{r.name}` | {r.carries} | `{_cell(r.address)}`{hint} |  |  |  |")
    if not names:
        lines.append("| | | | | | |")
    lines += [
        "",
        "Getestet von: ____________________  Datum: ____________  SitaWare-HQ-Version: ____________",
        "",
        "Hinweise: Die Ausgaben haben keine Anmeldung, Zugriff per Firewall begrenzen. Ausgaben „nur Video“ "
        "enthalten keine Position; dafür zusätzlich `cot` testen. Offene Fragen: `docs/offene-punkte.md`.",
        "",
    ]
    return "\n".join(lines)


def _is_loopback_target(address: str) -> bool:
    """Address we send to (UDP, or TCP as client) that points to this computer itself."""
    first = address.split(",")[0].strip()
    if first.startswith("udp://"):
        host = first[6:].split()[0].rsplit(":", 1)[0]
    elif first.startswith("tcp://") and "(sendet" in first:
        host = first[6:].split()[0].rsplit(":", 1)[0]
    else:
        return False
    return host.startswith("127.") or host == "localhost"


def default_result_path(cfg: BridgeConfig) -> Path:
    base = Path(cfg.path).parent if cfg.path else Path.cwd()
    return base / RESULT_FILE


def write_report(rep: SelftestReport, path: Path) -> Path:
    path = Path(path)
    try:
        path.write_text(render_report(rep), encoding="utf-8")
    except OSError:
        path = Path.home() / RESULT_FILE
        path.write_text(render_report(rep), encoding="utf-8")
    return path


def report_dict(rep: SelftestReport, result_file: Path | None = None) -> dict:
    """Machine-readable result (used by the desktop app)."""
    return {
        "ok": rep.ok, "error": rep.error, "result_file": str(result_file) if result_file else "",
        "results": [{"name": r.name, "title": r.title, "carries": r.carries, "ok": r.ok, "error": r.error,
                     "address": r.address, "test_address": r.test_address,
                     "checks": [{"label": c.label, "ok": c.ok, "detail": c.detail} for c in r.checks]}
                    for r in rep.results],
    }


def summary(rep: SelftestReport) -> str:
    rows = []
    for r in rep.results:
        bad = [c for c in r.checks if c.ok is False]
        rows.append(f"  {'OK    ' if r.ok else 'FEHLER'}  {r.name:11s} {r.carries:18s}"
                    + (f"  {r.error}" if r.error else "") + "".join(f"\n            {c.label}: {c.detail}" for c in bad))
    return "\n".join(rows)


__all__ = ["Check", "ModuleResult", "PROBES", "RESULT_FILE", "SelftestReport", "default_result_path",
           "render_report", "run_selftest", "self_command", "summary", "write_report"]
