"""Output modules that carry video (MPEG-TS with KLV, or video only)."""

from __future__ import annotations

import time

from ..mpegts import TS_PACKET_SIZE
from ..outputs import UdpOutput, parse_host_port
from .base import STATE_READY, STATE_RUNNING, ModuleContext, OutputModule, ProcessFeeder, display_host


class RtspMp2tModule(OutputModule):
    """Built-in RTSP server, MPEG-TS (H.264 + synchronous KLV) over RTP."""

    name = "rtsp_mp2t"
    title = "RTSP (MPEG-TS mit KLV)"
    carries = "Video + KLV"
    DEFAULTS = {"enabled": True, "port": 554, "path": "/drone"}
    wants_ts = True

    def __init__(self, options, ctx: ModuleContext) -> None:
        super().__init__(options, ctx)
        self.server = None

    def start(self) -> None:
        from ..rtsp import RtspServer

        self.server = RtspServer(self.ctx.bind, int(self.options["port"]), str(self.options["path"]),
                                 log=self.ctx.log)
        self.server.start()
        self.state = STATE_READY

    def write_ts(self, data: bytes) -> None:
        self.server.broadcast(data)
        self.state = STATE_RUNNING if self.server.clients else STATE_READY
        self.detail = "" if self.server.clients else "wartet auf Zuschauer"

    def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None
        super().stop()

    def addresses(self) -> list[str]:
        port = int(self.options["port"])
        path = "/" + str(self.options["path"]).strip("/")
        return [f"rtsp://{display_host(self.ctx.bind)}{'' if port == 554 else f':{port}'}{path}"]

    def clients(self) -> int | None:
        return self.server.clients if self.server is not None else None


class UdpTsKlvModule(OutputModule):
    """MPEG-TS (H.264 + synchronous KLV) over UDP, unicast or multicast (STANAG 4609 style)."""

    name = "udp_ts_klv"
    title = "UDP (MPEG-TS mit KLV)"
    carries = "Video + KLV"
    DEFAULTS = {"enabled": False, "target": "127.0.0.1:5000", "ttl": 1, "pkt_size": 7 * TS_PACKET_SIZE}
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
