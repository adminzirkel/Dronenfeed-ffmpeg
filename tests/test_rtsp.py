import socket
import struct
import subprocess
import threading
import time

import pytest

from dronesim.cli import main
from dronesim.klv import KlvStreamSplitter, decode_uas_local_set
from dronesim.mpegts import psi_section
from dronesim.outputs import RtspOutput, open_output
from dronesim.rtsp import RtspServer


def ts_packet(pid, payload, *, pusi=False, rai=False, cc=0):
    if rai:
        af = bytes([1, 0x40])
        body = af + payload
        afc = 0x30
    else:
        body = payload
        afc = 0x10
    body = body[:184].ljust(184, b"\xff")
    return bytes([0x47, (0x40 if pusi else 0) | (pid >> 8), pid & 0xFF, afc | cc]) + body


def sample_ts():
    pat = psi_section(0x00, 1, (1).to_bytes(2, "big") + (0xF000 | 0x1000).to_bytes(2, "big"))
    es = bytes([0x1B, 0xE1, 0x00, 0xF0, 0x00])
    pmt = psi_section(0x02, 1, bytes([0xE1, 0x00, 0xF0, 0x00]) + es)
    before = [ts_packet(0x100, b"\x00\x00\x01\xe0junk", pusi=True)] * 3  # mid-GOP data
    tables = [ts_packet(0, b"\x00" + pat, pusi=True), ts_packet(0x1000, b"\x00" + pmt, pusi=True)]
    key = [ts_packet(0x100, b"\x00\x00\x01\xe0KEY", pusi=True, rai=True)]
    rest = [ts_packet(0x100, bytes([i]) * 10) for i in range(13)]
    return b"".join(before + tables + key + rest)


class Client:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.cseq = 0
        self.buf = b""

    def request(self, method, url, headers=None):
        self.cseq += 1
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}"]
        lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        while b"\r\n\r\n" not in self.buf:
            self.buf += self.sock.recv(65536)
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        text = head.decode()
        status = int(text.split()[1])
        hdrs = {k.lower(): v.strip() for k, _, v in (l.partition(":") for l in text.split("\r\n")[1:])}
        n = int(hdrs.get("content-length", 0))
        while len(self.buf) < n:
            self.buf += self.sock.recv(65536)
        body, self.buf = self.buf[:n], self.buf[n:]
        return status, hdrs, body.decode()

    def read_interleaved(self):
        while len(self.buf) < 4 or len(self.buf) < 4 + struct.unpack("!H", self.buf[2:4])[0]:
            self.buf += self.sock.recv(65536)
        assert self.buf[0:1] == b"$"
        channel = self.buf[1]
        n = struct.unpack("!H", self.buf[2:4])[0]
        pkt, self.buf = self.buf[4 : 4 + n], self.buf[4 + n :]
        return channel, pkt

    def close(self):
        self.sock.close()


@pytest.fixture
def server():
    srv = RtspServer("127.0.0.1", 0, "/drone", log=lambda m: None)
    srv.start()
    yield srv
    srv.close()


def test_describe_and_errors(server):
    c = Client(server.port)
    base = server.url()
    status, h, _ = c.request("OPTIONS", base)
    assert status == 200 and "DESCRIBE" in h["public"]
    status, h, sdp = c.request("DESCRIBE", base, {"Accept": "application/sdp"})
    assert status == 200 and h["content-type"] == "application/sdp"
    assert "m=video 0 RTP/AVP 33" in sdp and "a=rtpmap:33 MP2T/90000" in sdp
    assert h["content-base"] == base + "/"
    assert c.request("DESCRIBE", base.replace("/drone", "/other"))[0] == 404
    assert c.request("SETUP", base + "/trackID=0", {"Transport": "RTP/AVP;multicast"})[0] == 461
    assert c.request("PLAY", base, {"Session": "nope"})[0] == 454
    assert c.request("ANNOUNCE", base)[0] == 405
    c.close()


def test_tcp_interleaved_session_starts_at_key_frame(server):
    c = Client(server.port)
    url = server.url()
    status, h, _ = c.request("SETUP", url + "/trackID=0", {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
    assert status == 200 and "interleaved=0-1" in h["transport"]
    session = h["session"].split(";")[0]
    status, h, _ = c.request("PLAY", url + "/", {"Session": session, "Range": "npt=0.000-"})
    assert status == 200 and "rtptime=" in h["rtp-info"]
    server.broadcast(sample_ts())
    channel, pkt = c.read_interleaved()
    assert channel == 0
    assert pkt[0] == 0x80 and pkt[1] & 0x7F == 33  # RTP v2, payload type MP2T
    payload = pkt[12:]
    assert len(payload) == 7 * 188
    packets = [payload[i : i + 188] for i in range(0, len(payload), 188)]
    assert all(p[0] == 0x47 for p in packets)
    pids = [((p[1] & 0x1F) << 8) | p[2] for p in packets]
    assert pids[:3] == [0, 0x1000, 0x100], "PAT, PMT, then the key frame - no mid-GOP data"
    assert packets[2][5] & 0x40
    seq1 = struct.unpack("!H", pkt[2:4])[0]
    _, pkt2 = c.read_interleaved()
    assert struct.unpack("!H", pkt2[2:4])[0] == (seq1 + 1) & 0xFFFF
    assert server.clients == 1
    assert c.request("TEARDOWN", url, {"Session": session})[0] == 200
    assert server.clients == 0
    c.close()


def test_udp_transport(server):
    rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rtp.bind(("127.0.0.1", 0))
    rtp.settimeout(5)
    port = rtp.getsockname()[1]
    c = Client(server.port)
    status, h, _ = c.request("SETUP", server.url() + "/trackID=0",
                             {"Transport": f"RTP/AVP;unicast;client_port={port}-{port + 1}"})
    assert status == 200 and "server_port=" in h["transport"]
    session = h["session"].split(";")[0]
    assert c.request("PLAY", server.url(), {"Session": session})[0] == 200
    server.broadcast(sample_ts())
    pkt = rtp.recv(2048)
    assert pkt[1] & 0x7F == 33 and pkt[12] == 0x47 and len(pkt) == 12 + 7 * 188
    c.close()
    rtp.close()


def test_rtsp_and_rtmp_output_specs():
    out = open_output("rtsp://127.0.0.1:0/feed")
    try:
        assert isinstance(out, RtspOutput) and out.name.endswith("/feed")
    finally:
        out.close()
    with pytest.raises(ValueError, match="RTMP"):
        open_output("rtmp://example.invalid/live/key")


def _free_tcp_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.ffmpeg
@pytest.mark.parametrize("transport", ["tcp", "udp"])
def test_ffmpeg_rtsp_client_receives_video_and_klv(tmp_path, transport):
    port = _free_tcp_port()
    url = f"rtsp://127.0.0.1:{port}/drone"
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("rc", main([
        "stream", "-s", "orbit", "--duration", "6", "-o", url, "--width", "320", "--height", "180",
        "--texture-size", "512", "--threads", "2"])))
    t.start()
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    out = tmp_path / "klv.bin"
    probe = subprocess.run(["ffprobe", "-v", "error", "-rtsp_transport", transport, "-show_entries",
                            "stream=codec_type,codec_name", "-of", "csv=p=0", url],
                           capture_output=True, text=True, timeout=20)
    assert "h264,video" in probe.stdout and "klv,data" in probe.stdout
    rx = subprocess.run(["ffmpeg", "-y", "-v", "error", "-rtsp_transport", transport, "-i", url, "-map", "0:d",
                         "-c", "copy", "-frames:d", "20", "-f", "data", str(out)],
                        capture_output=True, text=True, timeout=20)
    t.join(timeout=30)
    assert result.get("rc") == 0
    assert rx.returncode == 0
    assert "non-existing PPS" not in rx.stderr, "clients must start at a key frame"
    packets = KlvStreamSplitter().feed(out.read_bytes())
    assert len(packets) == 20
    for p in packets:
        decode_uas_local_set(p)


def test_default_port_554_and_bind_hints():
    import errno

    srv = RtspServer("0.0.0.0", 554, "/drone")
    assert srv.url() == "rtsp://127.0.0.1/drone"
    assert srv.url("192.168.1.20") == "rtsp://192.168.1.20/drone"
    assert RtspServer("0.0.0.0", 8554, "/x").url() == "rtsp://127.0.0.1:8554/x"
    hint = srv._bind_error_hint(OSError(errno.EACCES, "Permission denied"))
    assert "setcap" in hint and "ip_unprivileged_port_start=554" in hint
    assert "belegt" in srv._bind_error_hint(OSError(errno.EADDRINUSE, "Address already in use"))


def test_rtsp_url_without_port_means_554(monkeypatch):
    started = {}
    monkeypatch.setattr(RtspServer, "start", lambda self: started.setdefault("port", self.port))
    out = open_output("rtsp://0.0.0.0/drone")
    assert started["port"] == 554 and out.name == "rtsp://127.0.0.1/drone"
