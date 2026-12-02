"""Output modules that carry video (MPEG-TS with KLV, or video only)."""

from __future__ import annotations

import socket
import threading
import time

from ..mpegts import TS_PACKET_SIZE, TsJoiner
from ..outputs import UdpOutput, parse_host_port
from .base import (STATE_READY, STATE_RUNNING, ModuleContext, OutputModule, ProcessFeeder, display_host,
                   free_local_port, tcp_listener)


_RTSP_SERVERS: dict[tuple[str, int], dict] = {}  # (bind, port) -> {"server": RtspServer, "paths": set}
_RTSP_LOCK = threading.Lock()


def acquire_rtsp(bind: str, port: int, path: str, media: str, log):
    """RTSP server for ``bind:port`` with ``path`` added; RTSP outputs on the same port share one server."""
    from ..rtsp import RtspServer, _norm_path

    path = _norm_path(path)
    if not path:
        raise ValueError("RTSP-Pfad darf nicht leer sein, z. B. /drone")
    with _RTSP_LOCK:
        entry = _RTSP_SERVERS.get((bind, port)) if port else None  # port 0 = any free port, never shared
        if entry is None:
            server = RtspServer(bind, port, path, log=log, media=media)
            server.start()
            _RTSP_SERVERS[(bind, server.port)] = {"server": server, "paths": {path}}
            return server
        if path in entry["paths"]:
            raise ValueError(f"RTSP-Pfad {path} auf Port {port} wird schon von einer anderen RTSP-Ausgabe genutzt. "
                             "Bitte einen anderen Pfad wählen.")
        entry["server"].add_mount(path, media)
        entry["paths"].add(path)
        return entry["server"]


def release_rtsp(bind: str, port: int, path: str) -> None:
    from ..rtsp import _norm_path

    path = _norm_path(path)
    with _RTSP_LOCK:
        entry = _RTSP_SERVERS.get((bind, port))
        if entry is None or path not in entry["paths"]:
            return
        entry["paths"].discard(path)
        if entry["paths"]:
            entry["server"].remove_mount(path)
        else:
            entry["server"].close()
            del _RTSP_SERVERS[(bind, port)]


class RtspMp2tModule(OutputModule):
    """Built-in RTSP server, MPEG-TS (H.264 + synchronous KLV) over RTP."""

    name = "rtsp_mp2t"
    title = "RTSP (MPEG-TS mit KLV)"
    carries = "Video + KLV"
    DEFAULTS = {"enabled": True, "port": 554, "path": "/drone"}
    wants_ts = True
    media = "mp2t"

    def __init__(self, options, ctx: ModuleContext) -> None:
        super().__init__(options, ctx)
        self.server = None
        self.path = "/" + str(self.options["path"]).strip("/")
        self._key = (ctx.bind, int(self.options["port"]))

    def start(self) -> None:
        self.server = acquire_rtsp(self.ctx.bind, int(self.options["port"]), self.path, self.media, self.ctx.log)
        self._key = (self.ctx.bind, self.server.port)
        self.state = STATE_READY

    def write_ts(self, data: bytes) -> None:
        self.server.broadcast(data, self.path)
        n = self.server.clients_for(self.path)
        self.state = STATE_RUNNING if n else STATE_READY
        self.detail = "" if n else "wartet auf Zuschauer"

    def stop(self) -> None:
        if self.server is not None:
            release_rtsp(self._key[0], self._key[1], self.path)
            self.server = None
        super().stop()

    def addresses(self) -> list[str]:
        port = int(self.options["port"])
        path = "/" + str(self.options["path"]).strip("/")
        return [f"rtsp://{display_host(self.ctx.bind)}{'' if port == 554 else f':{port}'}{path}"]

    def clients(self) -> int | None:
        return self.server.clients_for(self.path) if self.server is not None else None


class RtspH264Module(RtspMp2tModule):
    """Built-in RTSP server, video only as H.264 over RTP (RFC 6184). No metadata: for software that
    accepts only plain H.264 RTSP streams (like most IP cameras deliver). Shares the RTSP server (and
    port 554) with ``rtsp_mp2t`` under its own path."""

    name = "rtsp_h264"
    title = "RTSP (nur H.264-Video)"
    carries = "nur Video"
    DEFAULTS = {"enabled": True, "port": 554, "path": "/drone-h264"}
    media = "h264"


class UdpTsKlvModule(OutputModule):
    """MPEG-TS (H.264 + synchronous KLV) over UDP, unicast or multicast (STANAG 4609 style)."""

    name = "udp_ts_klv"
    title = "UDP (MPEG-TS mit KLV)"
    carries = "Video + KLV"
    DEFAULTS = {"enabled": False, "target": "127.0.0.1:12345", "ttl": 1, "pkt_size": 7 * TS_PACKET_SIZE}
    wants_ts = True

    def __init__(self, options, ctx: ModuleContext) -> None:
        super().__init__(options, ctx)
        self.out: UdpOutput | None = None

    def start(self) -> None:
        host, port = parse_host_port(str(self.options["target"]))
        self.out = UdpOutput(host, port, pkt_size=int(self.options["pkt_size"]), ttl=int(self.options["ttl"]))
        self.state = STATE_RUNNING

    def write_ts(self, data: bytes) -> None:
        self.out.write(data)
        if self.out.errors:
            self.detail = f"{self.out.errors} Sendefehler (Ziel erreichbar?)"

    def stop(self) -> None:
        if self.out is not None:
            self.out.close()
            self.out = None
        super().stop()

    def addresses(self) -> list[str]:
        host, port = parse_host_port(str(self.options["target"]))
        return [f"udp://{host}:{port}"]


class SrtModule(OutputModule):
    """MPEG-TS (H.264 + KLV) over SRT, handed to ffmpeg as raw bytes (no remux)."""

    name = "srt"
    title = "SRT (MPEG-TS mit KLV)"
    carries = "Video + KLV"
    DEFAULTS = {"enabled": False, "mode": "listener", "port": 9000, "target": "", "latency_ms": 200}
    wants_ts = True

    def __init__(self, options, ctx: ModuleContext) -> None:
        super().__init__(options, ctx)
        self.feeder: ProcessFeeder | None = None
        self._last_written = 0
        self._last_progress = 0.0

    def url(self) -> str:
        latency = int(self.options["latency_ms"]) * 1000  # ffmpeg expects microseconds
        if self.options["mode"] == "caller":
            target = str(self.options["target"]).strip()
            if not target:
                raise ValueError("SRT im Modus 'caller' braucht ein Ziel (target = \"host:port\")")
            return f"srt://{target}?mode=caller&latency={latency}"
        return f"srt://{self.ctx.bind}:{int(self.options['port'])}?mode=listener&latency={latency}"

    def start(self) -> None:
        cmd = [self.ctx.ffmpeg, "-hide_banner", "-nostats", "-loglevel", "warning",
               "-probesize", "32", "-analyzeduration", "0", "-f", "data", "-raw_packet_size",
               str(7 * TS_PACKET_SIZE), "-i", "pipe:0", "-map", "0", "-c", "copy", "-flush_packets", "0",
               "-f", "data", self.url()]
        self.feeder = ProcessFeeder(cmd, name=self.name, log=self.ctx.log)
        self.feeder.start()
        self.state = STATE_READY
        self.detail = "wartet auf Gegenstelle" if self.options["mode"] != "caller" else ""

    def write_ts(self, data: bytes) -> None:
        f = self.feeder
        f.feed(data)
        now = time.monotonic()
        if f.written_bytes != self._last_written:
            self._last_written = f.written_bytes
            self._last_progress = now
        if now - self._last_progress < 2.0:
            self.state, self.detail = STATE_RUNNING, ""
        else:
            self.state = STATE_READY
            self.detail = "wartet auf Gegenstelle" if self.options["mode"] != "caller" else (
                f"keine Verbindung ({f.last_message})" if f.last_message else "keine Verbindung")

    def stop(self) -> None:
        if self.feeder is not None:
            self.feeder.stop()
            self.feeder = None
        super().stop()

    def addresses(self) -> list[str]:
        if self.options["mode"] == "caller":
            return [f"srt://{self.options['target']} (sendet dorthin)"]
        return [f"srt://{display_host(self.ctx.bind)}:{int(self.options['port'])}"]


def _relay(src: socket.socket, dst: socket.socket, done: threading.Event) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        done.set()


class _RtmpClient(threading.Thread):
    """One RTMP viewer: a fresh ffmpeg (FLV, listen mode on a local port) and a TCP relay to it.

    A fresh process per viewer means every viewer starts with live data (no stale backlog)
    and several viewers can watch at the same time (ffmpeg's listen mode serves only one).
    """

    def __init__(self, module: "RtmpVideoModule", conn: socket.socket, addr) -> None:
        super().__init__(name=f"rtmp-{addr[0]}", daemon=True)
        self.module = module
        self.conn = conn
        self.ip = addr[0]
        self.feeder: ProcessFeeder | None = None
        self.upstream: socket.socket | None = None
        self.connected = False
        self.synced = False  # gets data from a key frame on

    def run(self) -> None:
        m = self.module
        port = free_local_port()
        self.feeder = ProcessFeeder(m.ffmpeg_cmd(f"rtmp://127.0.0.1:{port}/{m.path()}", listen=True),
                                    name=f"{m.name}-{self.ip}", log=m.ctx.log, respawn=False)
        self.feeder.start()
        m._attach(self)
        try:
            deadline = time.monotonic() + 15.0
            while not m._stopping.is_set() and time.monotonic() < deadline:
                try:
                    self.upstream = socket.create_connection(("127.0.0.1", port), timeout=2.0)
                    break
                except OSError:
                    if not self.feeder.running:  # ffmpeg gave up
                        break
                    time.sleep(0.05)
            if self.upstream is None:
                if not m._stopping.is_set():
                    m.ctx.log(f"RTMP: Client {self.ip}: FFmpeg nicht bereit ({self.feeder.last_message or 'Zeitüberschreitung'})")
                return
            self.upstream.settimeout(None)
            self.conn.settimeout(None)
            self.upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.connected = True
            m.ctx.log(f"RTMP: Client {self.ip} verbunden")
            done = threading.Event()
            threading.Thread(target=_relay, args=(self.conn, self.upstream, done), daemon=True).start()
            threading.Thread(target=_relay, args=(self.upstream, self.conn, done), daemon=True).start()
            while not done.wait(0.5):
                if m._stopping.is_set() or not self.feeder.running:
                    break
            m.ctx.log(f"RTMP: Client {self.ip} getrennt")
        finally:
            self.close()
            m._detach(self)

    def close(self) -> None:
        for sock in (self.conn, self.upstream):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()
        if self.feeder is not None:
            self.feeder.stop()


class RtmpVideoModule(OutputModule):
    """Video only over RTMP (FLV cannot carry KLV). ffmpeg remuxes the transport stream to FLV without
    re-encoding.

    ``mode = "listen"``: dronebridge is the RTMP server, viewers play ``rtmp://host:port/app/stream``.
    ``mode = "push"``: ffmpeg publishes to an RTMP server (``url``), e.g. a MediaMTX on the network.
    """

    name = "rtmp_video"
    title = "RTMP (nur Video)"
    carries = "nur Video"
    DEFAULTS = {"enabled": True, "mode": "listen", "port": 1935, "app": "live", "stream": "drone", "url": ""}
    wants_ts = True

    def __init__(self, options, ctx: ModuleContext) -> None:
        super().__init__(options, ctx)
        self.feeder: ProcessFeeder | None = None  # push mode
        self._sock: socket.socket | None = None
        self._viewers: list[_RtmpClient] = []
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._last_written = 0
        self._last_progress = 0.0
        self._joiner = TsJoiner()

    def path(self) -> str:
        return f"{str(self.options['app']).strip('/')}/{str(self.options['stream']).strip('/')}"

    def ffmpeg_cmd(self, url: str, listen: bool) -> list[str]:
        cmd = [self.ctx.ffmpeg, "-hide_banner", "-nostats", "-loglevel", "warning",
               "-probesize", "5000000", "-analyzeduration", "3000000", "-f", "mpegts", "-i", "pipe:0",
               "-map", "0:v:0", "-c", "copy", "-f", "flv", "-flvflags", "no_duration_filesize"]
        if listen:
            cmd += ["-listen", "1"]
        return cmd + [url]

    def start(self) -> None:
        mode = self.options["mode"]
        if mode == "push":
            url = str(self.options["url"]).strip()
            if not url.startswith(("rtmp://", "rtmps://")):
                raise ValueError('RTMP im Modus "push" braucht eine Ziel-URL (url = "rtmp://server/app/stream")')
            self.feeder = ProcessFeeder(self.ffmpeg_cmd(url, listen=False), name=self.name, log=self.ctx.log)
            self.feeder.start()
            self.state, self.detail = STATE_READY, "verbindet"
            return
        if mode != "listen":
            raise ValueError(f'unbekannter RTMP-Modus {mode!r} (erlaubt: "listen", "push")')
        self._sock = tcp_listener(self.ctx.bind, int(self.options["port"]))
        threading.Thread(target=self._accept_loop, name="rtmp-accept", daemon=True).start()
        self.state, self.detail = STATE_READY, "wartet auf Zuschauer"

    def _accept_loop(self) -> None:
        while not self._stopping.is_set() and self._sock is not None:
            try:
                conn, addr = self._sock.accept()
            except OSError:
                break
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            _RtmpClient(self, conn, addr).start()

    def _attach(self, viewer: _RtmpClient) -> None:
        with self._lock:
            self._viewers.append(viewer)

    def _detach(self, viewer: _RtmpClient) -> None:
        with self._lock:
            if viewer in self._viewers:
                self._viewers.remove(viewer)

    def write_ts(self, data: bytes) -> None:
        if self.feeder is not None:  # push
            f = self.feeder
            f.feed(data)
            now = time.monotonic()
            if f.written_bytes != self._last_written:
                self._last_written, self._last_progress = f.written_bytes, now
            if now - self._last_progress < 2.0:
                self.state, self.detail = STATE_RUNNING, ""
            else:
                self.state = STATE_READY
                self.detail = f"keine Verbindung ({f.last_message})" if f.last_message else "keine Verbindung"
            return
        with self._lock:
            viewers = list(self._viewers)
        self._joiner.scan(data)
        entry = None
        for v in viewers:
            if v.synced:
                v.feeder.feed(data)
                continue
            entry = entry or self._joiner.entry(data)
            if entry is not None:  # each viewer's ffmpeg starts with PAT, PMT and a key frame
                v.synced = True
                v.feeder.feed(entry)
        n = sum(1 for v in viewers if v.connected)
        self.state = STATE_RUNNING if n else STATE_READY
        self.detail = "" if n else "wartet auf Zuschauer"

    def stop(self) -> None:
        self._stopping.set()
        if self._sock is not None:
            from ..rtsp import close_listener

            close_listener(self._sock)
            self._sock = None
        with self._lock:
            viewers = list(self._viewers)
        for v in viewers:
            v.close()
        for v in viewers:
            v.join(timeout=5)
        if self.feeder is not None:
            self.feeder.stop()
            self.feeder = None
        super().stop()

    def addresses(self) -> list[str]:
        if self.options["mode"] == "push":
            return [f"{self.options['url']} (sendet dorthin)"]
        port = int(self.options["port"])
        return [f"rtmp://{display_host(self.ctx.bind)}{'' if port == 1935 else f':{port}'}/{self.path()}"]

    def clients(self) -> int | None:
        if self.options["mode"] == "push":
            return None
        with self._lock:
            return sum(1 for v in self._viewers if v.connected)
