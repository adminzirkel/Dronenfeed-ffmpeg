"""Output modules for telemetry only (no video)."""

from __future__ import annotations

from ..outputs import JsonUdpSink, KlvUdpSink, parse_host_port
from .base import STATE_RUNNING, ModuleContext, OutputModule


class _UdpSinkModule(OutputModule):
    sink_cls = None
    wants_samples = True

    def __init__(self, options, ctx: ModuleContext) -> None:
        super().__init__(options, ctx)
        self.sink = None

    def start(self) -> None:
        self.sink = self.sink_cls(*parse_host_port(str(self.options["target"])))
        self.state = STATE_RUNNING

    def send_sample(self, state, klv: bytes) -> None:
        self.sink.send(state, klv)

    def stop(self) -> None:
        if self.sink is not None:
            self.sink.close()
            self.sink = None
        super().stop()

    def addresses(self) -> list[str]:
        host, port = parse_host_port(str(self.options["target"]))
        return [f"udp://{host}:{port}"]


class JsonUdpModule(_UdpSinkModule):
    """One JSON document per frame (position, attitude, gimbal, view frustum, footprint as GeoJSON)."""

    name = "json_udp"
    title = "JSON-Telemetrie (UDP)"
    carries = "Telemetrie"
    DEFAULTS = {"enabled": False, "target": "127.0.0.1:6000"}
    sink_cls = JsonUdpSink


class KlvUdpModule(_UdpSinkModule):
    """Raw MISB ST 0601 KLV packets, one per frame and datagram."""

    name = "klv_udp"
    title = "KLV-Pakete (UDP)"
    carries = "Telemetrie (KLV)"
    DEFAULTS = {"enabled": False, "target": "127.0.0.1:6001"}
    sink_cls = KlvUdpSink
