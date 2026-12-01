"""End-to-end tests with a real ffmpeg: the receiving side is ffmpeg/ffprobe itself."""

import json
import socket
import subprocess
import sys
import time

import pytest

from dronesim.cli import main
from dronesim.klv import KlvStreamSplitter, decode_uas_local_set
from dronesim.mpegts import TsDemuxer

pytestmark = pytest.mark.ffmpeg

COMMON = ["--width", "320", "--height", "180", "--texture-size", "512", "--threads", "2",
          "--start-time", "2026-11-27T10:00:00Z"]


@pytest.fixture(scope="module")
def ts_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("feed") / "orbit.ts"
    assert main(["stream", "-s", "orbit", "--frames", "50", "-o", str(path), *COMMON]) == 0
    return path


def free_udp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_ffprobe_sees_video_and_klv(ts_file):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(ts_file)],
                         capture_output=True, text=True, check=True).stdout
    streams = json.loads(out)["streams"]
    kinds = {(s["codec_type"], s.get("codec_name"), s.get("codec_tag_string")) for s in streams}
    assert ("video", "h264", "[27][0][0][0]") in kinds
    assert any(s["codec_type"] == "data" and s.get("codec_tag_string") == "KLVA" for s in streams)


def test_ffmpeg_extracts_intact_klv(ts_file):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(ts_file), "-map", "0:d:0", "-c", "copy",
                          "-f", "data", "pipe:1"], capture_output=True, check=True).stdout
    packets = KlvStreamSplitter().feed(raw)
    assert len(packets) == 50
    values = [decode_uas_local_set(p) for p in packets]  # raises on checksum errors
    assert values[0]["precision_time_stamp"] == 1_795_773_600_000_000
    assert values[1]["precision_time_stamp"] - values[0]["precision_time_stamp"] == 40_000


def test_ffprobe_reports_klv_pts_equal_to_video_pts(ts_file):
    def pts(sel):
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", sel, "-show_entries", "packet=pts",
                              "-of", "json", str(ts_file)], capture_output=True, text=True, check=True).stdout
        return sorted(p["pts"] for p in json.loads(out)["packets"])
    assert pts("d") == pts("v")


def test_own_demuxer_and_decode_cli(ts_file, capsys):
    demux = TsDemuxer()
    pes = demux.feed(ts_file.read_bytes()) + demux.flush()
    klv = [p for p in pes if demux.streams[p.pid].is_klv]
    assert len(klv) == 50 and all(p.pts is not None for p in klv)
    assert main(["decode", str(ts_file), "-n", "2"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    rec = json.loads(lines[0])
    assert rec["time"] == "2026-11-27T10:00:00.000000Z"
    assert rec["st0601"]["frame_center_latitude"] == pytest.approx(52.4736, abs=1e-5)


def test_live_udp_to_ffmpeg_receiver(tmp_path):
    port, tport = free_udp_port(), free_udp_port()
    out = tmp_path / "rx.bin"
    # ffmpeg probes live inputs for 5 s by default; a shorter analyzeduration starts faster
    receiver = subprocess.Popen(["ffmpeg", "-v", "error", "-analyzeduration", "1000000",
                                 "-i", f"udp://127.0.0.1:{port}", "-map", "0:d",
                                 "-c", "copy", "-frames:d", "20", "-f", "data", str(out)])
    tsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tsock.bind(("127.0.0.1", tport))
    tsock.settimeout(10)
    time.sleep(0.5)
    try:
        assert main(["stream", "-s", "patrol", "--duration", "4", "-o", f"udp://127.0.0.1:{port}",
                     "--telemetry-udp", f"127.0.0.1:{tport}", *COMMON]) == 0
        receiver.wait(timeout=20)
    finally:
        if receiver.poll() is None:
            receiver.kill()
    packets = KlvStreamSplitter().feed(out.read_bytes())
    assert len(packets) == 20
    for p in packets:
        decode_uas_local_set(p)
    telemetry = json.loads(tsock.recv(65536))
    tsock.close()
    assert telemetry["type"] == "dronesim.telemetry" and telemetry["footprint"]["polygon_geojson"]


def test_stdout_output_can_be_piped_into_ffmpeg(tmp_path):
    out = tmp_path / "piped.ts"
    producer = subprocess.Popen([sys.executable, "-m", "dronesim", "stream", "-s", "survey", "--frames", "25",
                                 "--no-realtime", "-o", "-", *COMMON], stdout=subprocess.PIPE)
    consumer = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-map", "0", "-c", "copy",
                               "-f", "mpegts", str(out)], stdin=producer.stdout)
    producer.stdout.close()
    assert producer.wait(timeout=60) == 0 and consumer.returncode == 0
    probe = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v",
                            "-show_entries", "stream=nb_read_packets", "-of", "json", str(out)],
                           capture_output=True, text=True).stdout
    assert int(json.loads(probe)["streams"][0]["nb_read_packets"]) == 25
