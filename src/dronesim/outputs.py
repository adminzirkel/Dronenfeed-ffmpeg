"""Destinations for the finished MPEG-TS stream and for side-channel telemetry."""

from __future__ import annotations

import ipaddress
import json
import socket
import subprocess
import sys
from abc import ABC, abstractmethod
from pathlib import Path as FsPath
from typing import IO, TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from .mpegts import TS_PACKET_SIZE

if TYPE_CHECKING:
    from .sim import FrameState


def child_process_kwargs() -> dict:
    """Popen options that keep Ctrl+C away from ffmpeg child processes.

    A terminal (and the Windows console) sends Ctrl+C to every process attached
    to it. ffmpeg would then quit on its own while dronesim still writes frames.
    In their own process group/session they keep running until dronesim closes
    their input and they finish cleanly.
    """
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        try:  # started from the desktop app (no console): do not pop up console windows
            import ctypes

            if not ctypes.windll.kernel32.GetConsoleWindow():
                flags |= subprocess.CREATE_NO_WINDOW
        except (AttributeError, OSError):
            pass
        return {"creationflags": flags}
    return {"start_new_session": True}


def parse_host_port(spec: str, default_host: str = "127.0.0.1") -> tuple[str, int]:
    """``"host:port"``, ``":port"``, ``"port"`` or ``"[v6]:port"`` -> (host, port)."""
    spec = spec.strip()
    if spec.startswith("udp://"):
        spec = spec[6:]
    if spec.startswith("["):
        host, _, port = spec[1:].partition("]:")
    elif ":" in spec:
        host, _, port = spec.rpartition(":")
    else:
        host, port = "", spec
    try:
        return host or default_host, int(port)
    except ValueError:
        raise ValueError(f"expected HOST:PORT, got {spec!r}") from None


def _is_multicast(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_multicast
    except ValueError:
        return False


def _udp_socket(host: str, port: int, ttl: int | None = None, localaddr: str | None = None):
    info = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
    family, addr = info[0], info[4]
    sock = socket.socket(family, socket.SOCK_DGRAM)
    if _is_multicast(host) and family == socket.AF_INET:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, ttl or 1)
        if localaddr:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(localaddr))
    elif ttl:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, ttl)
    return sock, addr


# ---------------------------------------------------------------------------
# MPEG-TS outputs
# ---------------------------------------------------------------------------


class TsOutput(ABC):
    """A sink for transport stream bytes (always whole 188-byte packets)."""

    name = "output"
    #: if True, a write error stops the whole feed
    critical = True

    @abstractmethod
    def write(self, data: bytes) -> None: ...

    def close(self) -> None:  # pragma: no cover - trivial default
        pass


class FileOutput(TsOutput):
    def __init__(self, path: str) -> None:
        self.name = path
        FsPath(path).parent.mkdir(parents=True, exist_ok=True)
        self._fh: IO[bytes] = open(path, "wb")

    def write(self, data: bytes) -> None:
        self._fh.write(data)

    def close(self) -> None:
        self._fh.close()


class StdoutOutput(TsOutput):
    name = "stdout"

    def __init__(self) -> None:
        self._fh = sys.stdout.buffer

    def write(self, data: bytes) -> None:
        self._fh.write(data)
        self._fh.flush()

    def close(self) -> None:
        try:
            self._fh.flush()
        except (BrokenPipeError, ValueError):
            pass


class UdpOutput(TsOutput):
    """MPEG-TS over UDP, 7 TS packets (1316 bytes) per datagram by default.

    Multicast addresses are supported (``?ttl=N&localaddr=IP``).
    """

    critical = False

    def __init__(self, host: str, port: int, *, pkt_size: int = 7 * TS_PACKET_SIZE,
                 ttl: int | None = None, localaddr: str | None = None) -> None:
        if pkt_size < TS_PACKET_SIZE:
            raise ValueError("pkt_size must be at least 188")
        self.name = f"udp://{host}:{port}"
        self.pkt_size = pkt_size - pkt_size % TS_PACKET_SIZE
        self._sock, self._addr = _udp_socket(host, port, ttl, localaddr)
        self._buf = bytearray()
        self.errors = 0

    def write(self, data: bytes) -> None:
        self._buf += data
        n = self.pkt_size
        while len(self._buf) >= n:
            self._send(bytes(self._buf[:n]))
            del self._buf[:n]

    def _send(self, chunk: bytes) -> None:
        try:
            self._sock.sendto(chunk, self._addr)
        except OSError:
            self.errors += 1  # e.g. ICMP port unreachable; keep streaming

    def close(self) -> None:
        if self._buf:
            self._send(bytes(self._buf))
            self._buf.clear()
        self._sock.close()


class FFmpegPassthroughOutput(TsOutput):
    """Hand the finished TS to ffmpeg as raw bytes for any other protocol (srt://, tcp://, rist://...).

    ffmpeg only transports the bytes (``-f data``), it does not remux. Remuxing
    would lose the ST 1402 AU Cell headers of the KLV stream.
    """

    critical = False  # a disconnected receiver only drops this output

    def __init__(self, url: str, ffmpeg: str = "ffmpeg", loglevel: str = "warning") -> None:
        self.name = url
        # Raw data has no timestamps: without a tiny probesize ffmpeg would buffer
        # ~5 MB before opening the output (and e.g. start listening).
        cmd = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", loglevel,
               "-probesize", "32", "-analyzeduration", "0",
               "-f", "data", "-raw_packet_size", str(7 * TS_PACKET_SIZE), "-i", "pipe:0",
               "-map", "0", "-c", "copy", "-flush_packets", "0", "-f", "data", url]
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, **child_process_kwargs())

    def write(self, data: bytes) -> None:
        if self._proc.poll() is not None:
            raise BrokenPipeError(f"ffmpeg for {self.name} exited with code {self._proc.returncode}")
        assert self._proc.stdin is not None
        self._proc.stdin.write(data)

    def close(self) -> None:
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._proc.kill()


class RtspOutput(TsOutput):
    """Built-in RTSP server (see :mod:`dronesim.rtsp`); never blocks the feed."""

    critical = False

    def __init__(self, host: str, port: int, path: str) -> None:
        from .rtsp import RtspServer

        self.server = RtspServer(host, port, path)
        self.server.start()
        self.name = self.server.url()

    def write(self, data: bytes) -> None:
        self.server.broadcast(data)

    def close(self) -> None:
        self.server.close()


def open_output(spec: str, ffmpeg: str = "ffmpeg", loglevel: str = "warning") -> TsOutput:
    """Create an output from a CLI spec.

    ``-``: stdout. ``udp://host:port?ttl=&pkt_size=&localaddr=``: UDP (unicast/multicast).
    ``rtsp://bind-host:port/path``: built-in RTSP server. ``file:path`` or a plain path: file.
    Any other ``scheme://``: handed to ffmpeg as a byte stream.
    """
    if spec == "-":
        return StdoutOutput()
    if "://" not in spec:
        return FileOutput(spec[5:] if spec.startswith("file:") else spec)
    url = urlsplit(spec)
    if url.scheme == "file":
        return FileOutput(url.path)
    if url.scheme == "udp":
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        host = url.hostname or "127.0.0.1"
        if url.port is None:
            raise ValueError(f"UDP output needs a port: {spec}")
        return UdpOutput(
            host,
            url.port,
            pkt_size=int(q.get("pkt_size", 7 * TS_PACKET_SIZE)),
            ttl=int(q["ttl"]) if "ttl" in q else None,
            localaddr=q.get("localaddr"),
        )
    if url.scheme == "rtsp":
        return RtspOutput(url.hostname or "0.0.0.0", 554 if url.port is None else url.port, url.path or "/drone")
    if url.scheme in ("rtmp", "rtmps", "rtsps"):
        raise ValueError(
            f"{url.scheme}:// wird nicht unterstützt: RTMP (FLV) kann keine KLV-Metadaten transportieren. "
            "Verwende den eingebauten RTSP-Server (rtsp://0.0.0.0:554/drone), udp:// oder srt://."
        )
    return FFmpegPassthroughOutput(spec, ffmpeg, loglevel)


def is_live_output(spec: str) -> bool:
    """Network outputs and stdout are paced in real time by default, files are not."""
    if spec == "-":
        return True
    return "://" in spec and not spec.startswith("file:")


# ---------------------------------------------------------------------------
# Telemetry side channels
# ---------------------------------------------------------------------------


class TelemetrySink(ABC):
    @abstractmethod
    def send(self, state: "FrameState", klv: bytes) -> None: ...

    def close(self) -> None:
        pass


class JsonUdpSink(TelemetrySink):
    """One JSON document (``FrameState.to_dict()``) per frame and datagram."""

    def __init__(self, host: str, port: int) -> None:
        self._sock, self._addr = _udp_socket(host, port)

    def send(self, state: "FrameState", klv: bytes) -> None:
        try:
            self._sock.sendto(json.dumps(state.to_dict(), separators=(",", ":")).encode(), self._addr)
        except OSError:
            pass

    def close(self) -> None:
        self._sock.close()


class KlvUdpSink(TelemetrySink):
    """Raw ST 0601 KLV packets, one per datagram."""

    def __init__(self, host: str, port: int) -> None:
        self._sock, self._addr = _udp_socket(host, port)

    def send(self, state: "FrameState", klv: bytes) -> None:
        try:
            self._sock.sendto(klv, self._addr)
        except OSError:
            pass

    def close(self) -> None:
        self._sock.close()


class JsonlFileSink(TelemetrySink):
    """JSON Lines file, one telemetry document per frame."""

    def __init__(self, path: str) -> None:
        FsPath(path).parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "w", encoding="utf-8")

    def send(self, state: "FrameState", klv: bytes) -> None:
        self._fh.write(json.dumps(state.to_dict(), separators=(",", ":")) + "\n")

    def close(self) -> None:
        self._fh.close()
