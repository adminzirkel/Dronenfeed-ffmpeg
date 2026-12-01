import json
import socket
import time

import numpy as np
import pytest

from dronesim.cli import main
from dronesim.feed import Feed
from dronesim.outputs import FileOutput, StdoutOutput, UdpOutput, is_live_output, open_output, parse_host_port
from dronesim.scenario import load_preset
from dronesim.sim import Simulator


@pytest.mark.parametrize("spec,expected", [
    ("127.0.0.1:5000", ("127.0.0.1", 5000)),
    (":6000", ("127.0.0.1", 6000)),
    ("7000", ("127.0.0.1", 7000)),
    ("[::1]:8000", ("::1", 8000)),
    ("udp://10.0.0.2:9000", ("10.0.0.2", 9000)),
])
def test_parse_host_port(spec, expected):
    assert parse_host_port(spec) == expected


def test_open_output_kinds(tmp_path):
    f = open_output(str(tmp_path / "a.ts"))
    assert isinstance(f, FileOutput)
    f.close()
    assert isinstance(open_output("-"), StdoutOutput)
    u = open_output("udp://127.0.0.1:5999?pkt_size=1316&ttl=2")
    assert isinstance(u, UdpOutput) and u.pkt_size == 1316
    u.close()
    assert is_live_output("udp://x:1") and is_live_output("-") and not is_live_output("out.ts")


def test_udp_output_sends_aligned_datagrams():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(2)
    out = UdpOutput("127.0.0.1", rx.getsockname()[1])
    out.write(b"\x47" + b"\x00" * 187 * 1 + (b"\x47" + b"\x00" * 187) * 9)  # 10 TS packets
    out.close()
    sizes = [len(rx.recv(2048)), len(rx.recv(2048))]
    rx.close()
    assert sizes == [1316, 564]


def test_cli_scenarios_and_snapshot(tmp_path, capsys):
    assert main(["scenarios"]) == 0
    assert "orbit" in capsys.readouterr().out
    png = tmp_path / "s.png"
    assert main(["snapshot", "-s", "survey", "--width", "160", "--height", "90", "--texture-size", "256",
                 "--frame", "5", "-o", str(png), "--json", "--start-time", "2026-11-27T10:00:00Z"]) == 0
    assert png.stat().st_size > 1000
    telemetry = json.loads(capsys.readouterr().out)
    assert telemetry["frame"] == 5 and telemetry["sensor"]["elevation_deg"] == -90.0


def test_cli_rejects_bad_scenario(capsys):
    assert main(["snapshot", "-s", "nope", "-o", "x.png"]) == 2


class _BlockingEncoder:
    """Stands in for TsEncoder: blocks once like an output waiting for a receiver."""

    def __init__(self):
        self.frames = []

    def submit(self, i, frame, klv):
        if i == 3:
            time.sleep(1.3)
        self.frames.append(i)


class _NullRenderer:
    def render(self, state):
        return np.zeros((2, 2, 3), np.uint8)


def test_feed_realigns_time_base_after_blocking_output():
    sim = Simulator(load_preset("orbit"), 64, 36, 25, start_time_us=0)
    enc = _BlockingEncoder()
    logs = []
    feed = Feed(sim, _NullRenderer(), enc, realtime=True, max_frames=8, log=logs.append)
    stats = feed.run()
    assert enc.frames == list(range(8)) and stats.frames == 8
    assert sim.start_time_us > 1_000_000, "timestamps must follow the wall clock after the stall"
    assert any("blockiert" in m for m in logs)
