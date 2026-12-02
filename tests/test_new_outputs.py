"""Phase 1.2: new output modules rtsp_h264, rtmp_video and cot."""

import base64
import socket
import struct
import subprocess
import sys
import textwrap
import time

import pytest

from dronesim.config import BridgeConfig
from dronesim.modules import MODULES, build_modules
from dronesim.modules.base import ModuleContext
from dronesim.mpegts import _pes, encode_timestamp, packetize, psi_section
from dronesim.rtsp import RtspServer, packetize_h264, split_annexb

from cfgutil import isolated
from test_rtsp import Client

SMALL = ["--width", "320", "--height", "180", "--texture-size", "512", "--threads", "2"]


def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_port(port, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return True
        except OSError:
            time.sleep(0.1)
    return False


# -- H.264 over RTP (RFC 6184) ------------------------------------------------------------

SPS = bytes([0x67, 0x64, 0x00, 0x1F]) + b"\xac" * 10
PPS = bytes([0x68, 0xEE, 0x3C, 0x80])
AUD = bytes([0x09, 0xF0])
IDR = bytes([0x65]) + bytes(range(256)) * 12  # 3073 bytes -> FU-A
P_SLICE = bytes([0x41]) + b"\x55" * 200


def annexb(*nals):
    return b"".join(b"\x00\x00\x00\x01" + n for n in nals)


def h264_ts(frames, first=0):
    """Transport stream with PAT, PMT (H.264 on PID 0x100) and one PES per frame (list of NAL lists)."""
    pat = psi_section(0x00, 1, (1).to_bytes(2, "big") + (0xF000 | 0x1000).to_bytes(2, "big"))
    pmt = psi_section(0x02, 1, bytes([0xE1, 0x00, 0xF0, 0x00]) + bytes([0x1B, 0xE1, 0x00, 0xF0, 0x00]))
    out, _ = packetize(0, b"\x00" + pat, 0)
    more, _ = packetize(0x1000, b"\x00" + pmt, 0)
    out += more
    cc = first & 0x0F
    for i, nals in enumerate(frames, start=first):
        pes = _pes(0xE0, encode_timestamp(90_000 + i * 3600), 0x80, annexb(*nals))
        ts, cc = packetize(0x100, pes, cc)
        out += ts
    return out


def test_split_annexb_handles_3_and_4_byte_start_codes():
    data = b"\x00\x00\x00\x01" + SPS + b"\x00\x00\x01" + PPS + b"\x00\x00\x01" + P_SLICE
    assert split_annexb(data) == [SPS, PPS, P_SLICE]
    assert split_annexb(b"no start code") == []


def test_fu_a_fragments_reassemble():
    packets = packetize_h264([SPS, PPS, IDR], max_payload=1000)
    assert packets[0] == (SPS, False) and packets[1] == (PPS, False)
    frags = packets[2:]
    assert len(frags) == 4 and all(len(p) <= 1000 for p, _ in frags)
    assert [m for _, m in frags] == [False, False, False, True], "marker only on the last packet of the AU"
    assert all(p[0] & 0x1F == 28 and p[0] & 0xE0 == IDR[0] & 0xE0 for p, _ in frags)
    assert frags[0][0][1] & 0x80 and not frags[0][0][1] & 0x40  # start bit
    assert frags[-1][0][1] & 0x40 and not frags[-1][0][1] & 0x80  # end bit
    assert all(p[1] & 0x1F == 5 for p, _ in frags)
    assert bytes([IDR[0]]) + b"".join(p[2:] for p, _ in frags) == IDR


@pytest.fixture
def h264_server():
    srv = RtspServer("127.0.0.1", 0, "/drone", log=lambda m: None, media="h264")
    srv.start()
    yield srv
    srv.close()


def test_h264_sdp_and_session_starts_at_idr(h264_server):
    srv = h264_server
    # SPS/PPS become known with the first key frame (a PES is complete when the next one starts)
    srv.broadcast(h264_ts([[AUD, SPS, PPS, IDR], [AUD, P_SLICE]]))
    c = Client(srv.port)
    status, _, sdp = c.request("DESCRIBE", srv.url(), {"Accept": "application/sdp"})
    assert status == 200
    assert "m=video 0 RTP/AVP 96" in sdp and "a=rtpmap:96 H264/90000" in sdp and "MP2T" not in sdp
    assert "packetization-mode=1" in sdp and "profile-level-id=64001F" in sdp
    sprop = f"sprop-parameter-sets={base64.b64encode(SPS).decode()},{base64.b64encode(PPS).decode()}"
    assert sprop in sdp
    status, h, _ = c.request("SETUP", srv.url() + "/trackID=0", {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
    session = h["session"].split(";")[0]
    assert c.request("PLAY", srv.url(), {"Session": session})[0] == 200

    # the client joins mid-GOP: P frames first, then a key frame without SPS/PPS in band
    srv.broadcast(h264_ts([[AUD, P_SLICE], [AUD, IDR], [AUD, P_SLICE], [AUD, P_SLICE]], first=2))
    rtp = []
    while len(rtp) < 6:  # SPS, PPS, 3 FU-A fragments of the IDR, one P frame (the last one is still open)
        ch, pkt = c.read_interleaved()
        if ch == 0:
            rtp.append(pkt)
    payloads = [p[12:] for p in rtp]
    assert {p[1] & 0x7F for p in rtp} == {96}
    assert [p[0] & 0x1F for p in payloads] == [7, 8, 28, 28, 28, 1], "starts with SPS/PPS + IDR, no P frame before"
    stamps = [struct.unpack("!I", p[4:8])[0] for p in rtp]
    assert len(set(stamps[:5])) == 1, "one timestamp per access unit"
    assert (stamps[5] - stamps[0]) & 0xFFFFFFFF == 3600
    assert [bool(p[1] & 0x80) for p in rtp] == [False, False, False, False, True, True], "marker = end of AU"
    seqs = [struct.unpack("!H", p[2:4])[0] for p in rtp]
    assert all((b - a) & 0xFFFF == 1 for a, b in zip(seqs, seqs[1:]))
    assert srv.rtp_time() == stamps[5] or (srv.rtp_time() - stamps[5]) & 0xFFFFFFFF == 3600
    c.close()


def test_rtsp_rejects_unknown_media():
    with pytest.raises(ValueError, match="RTSP-Format"):
        RtspServer("127.0.0.1", 0, "/x", media="vp8")


def test_rtsp_h264_module_address():
    cfg = BridgeConfig.default()
    mod = build_modules(cfg, ModuleContext(bind="10.0.0.5"), ["rtsp_h264"])[0]
    assert mod.addresses() == ["rtsp://10.0.0.5/drone-h264"]
    assert mod.carries == "nur Video" and MODULES["rtsp_h264"].DEFAULTS["port"] == 554


def _config(tmp_path, body):
    cfg = tmp_path / "c.toml"
    cfg.write_text(isolated(textwrap.dedent("""
        [source]
        scenario = "orbit"
        [network]
        bind = "127.0.0.1"
    """) + textwrap.dedent(body)))
    return cfg


@pytest.mark.ffmpeg
@pytest.mark.parametrize("transport", ["tcp", "udp"])
def test_rtsp_h264_with_ffmpeg(tmp_path, transport):
    port = free_port()
    cfg = _config(tmp_path, f"""
        [outputs.rtsp_h264]
        enabled = true
        port = {port}
    """)
    proc = subprocess.Popen([sys.executable, "-m", "dronesim", "run", "-c", str(cfg), "--duration", "10", *SMALL],
                            stderr=subprocess.PIPE, text=True)
    try:
        assert wait_port(port)
        url = f"rtsp://127.0.0.1:{port}/drone-h264"
        probe = subprocess.run(["ffprobe", "-v", "error", "-rtsp_transport", transport, "-show_entries",
                                "stream=codec_type,codec_name,width", "-of", "csv=p=0", url],
                               capture_output=True, text=True, timeout=20)
        assert probe.stdout.split() == ["h264,video,320"], probe.stdout + probe.stderr  # no KLV stream
        dec = subprocess.run(["ffmpeg", "-v", "error", "-rtsp_transport", transport, "-i", url, "-frames:v", "50",
                              "-f", "framemd5", "-"], capture_output=True, text=True, timeout=30)
        assert dec.returncode == 0, dec.stderr
        assert len([l for l in dec.stdout.splitlines() if l.startswith("0,")]) == 50
        assert "non-existing PPS" not in dec.stderr and "no frame" not in dec.stderr
    finally:
        err = proc.communicate(timeout=30)[1]
    assert proc.returncode == 0, err


# -- RTMP (video only) --------------------------------------------------------------------


def test_rtmp_addresses_and_validation():
    cfg = BridgeConfig.default()
    ctx = ModuleContext(bind="10.0.0.5", log=lambda m: None)
    mod = build_modules(cfg, ctx, ["rtmp_video"])[0]
    assert mod.addresses() == ["rtmp://10.0.0.5/live/drone"]
    cfg.outputs["rtmp_video"].update(port=19350, app="/x/", stream="cam1")
    assert build_modules(cfg, ctx, ["rtmp_video"])[0].addresses() == ["rtmp://10.0.0.5:19350/x/cam1"]
    cfg.outputs["rtmp_video"].update(mode="push", url="")
    with pytest.raises(ValueError, match="push"):
        build_modules(cfg, ctx, ["rtmp_video"])[0].start()
    cfg.outputs["rtmp_video"].update(mode="pull")
    with pytest.raises(ValueError, match="RTMP-Modus"):
        build_modules(cfg, ctx, ["rtmp_video"])[0].start()
    cmd = mod.ffmpeg_cmd("rtmp://127.0.0.1:1/live/drone", listen=True)
    assert cmd[cmd.index("-map") + 1] == "0:v:0" and "-listen" in cmd and cmd[cmd.index("-c") + 1] == "copy"


@pytest.mark.ffmpeg
def test_rtmp_listen_serves_two_viewers(tmp_path):
    port = free_port()
    cfg = _config(tmp_path, f"""
        [outputs.rtmp_video]
        enabled = true
        port = {port}
    """)
    proc = subprocess.Popen([sys.executable, "-m", "dronesim", "run", "-c", str(cfg), "--duration", "16", *SMALL],
                            stderr=subprocess.PIPE, text=True)
    try:
        assert wait_port(port)
        url = f"rtmp://127.0.0.1:{port}/live/drone"
        viewers = [subprocess.Popen(["ffmpeg", "-v", "error", "-analyzeduration", "1000000", "-i", url, "-frames:v", "40",
                                     "-f", "framemd5", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for _ in range(2)]
        results = [v.communicate(timeout=40) for v in viewers]
        for v, (out, err) in zip(viewers, results):
            assert v.returncode == 0, err
            assert len([l for l in out.splitlines() if l.startswith("0,")]) == 40
        probe = subprocess.run(["ffprobe", "-v", "error", "-analyzeduration", "1000000", "-show_entries",
                                "stream=codec_type,codec_name", "-of", "csv=p=0", url],
                               capture_output=True, text=True, timeout=30)
        assert probe.stdout.split() == ["h264,video"], probe.stdout + probe.stderr  # FLV: no KLV
    finally:
        err = proc.communicate(timeout=40)[1]
    assert proc.returncode == 0, err
    assert err.count("RTMP: Client 127.0.0.1 verbunden") >= 3


@pytest.mark.ffmpeg
def test_rtmp_push_to_server(tmp_path):
    port = free_port()
    out = tmp_path / "received.flv"
    server = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-listen", "1", "-timeout", "30", "-i",
                               f"rtmp://127.0.0.1:{port}/live/drone", "-c", "copy", "-t", "3", str(out)],
                              stderr=subprocess.PIPE, text=True)
    # no connection test here: this ffmpeg accepts exactly one connection; the pusher retries anyway
    cfg = _config(tmp_path, f"""
        [outputs.rtmp_video]
        enabled = true
        mode = "push"
        url = "rtmp://127.0.0.1:{port}/live/drone"
    """)
    proc = subprocess.run([sys.executable, "-m", "dronesim", "run", "-c", str(cfg), "--duration", "8", *SMALL],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    server.communicate(timeout=20)
    probe = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                            "stream=codec_name,nb_read_frames", "-of", "csv=p=0", str(out)],
                           capture_output=True, text=True, timeout=30)
    codec, frames = probe.stdout.strip().split(",")
    assert codec == "h264" and int(frames) >= 50


# -- Cursor on Target --------------------------------------------------------------------


def _state(frame=10):
    from dronesim.scenario import load_scenario
    from dronesim.sim import Simulator

    return Simulator(load_scenario("orbit"), 320, 180, 25).state(frame)


def _parse(docs):
    import xml.etree.ElementTree as ET

    return [ET.fromstring(d) for d in docs]


def test_cot_events_content():
    from datetime import datetime, timezone

    from dronesim.modules.cot import CotModule, build_cot_events

    st = _state()
    opts = {**CotModule.DEFAULTS, "geoid_undulation_m": 40.0, "stale_s": 15.0, "video_url": "rtsp://10.0.0.5/drone"}
    now = datetime(2026, 12, 1, 12, 0, 0, 250_000, tzinfo=timezone.utc)
    drone, poly, spi = _parse(build_cot_events(st, opts, now=now))
    assert drone.tag == "event" and drone.get("version") == "2.0"
    assert drone.get("uid") == "dronebridge-uav-1" and drone.get("type") == "a-f-A-M-F-Q"
    assert drone.get("time") == "2026-12-01T12:00:00.250Z" and drone.get("stale") == "2026-12-01T12:00:15.250Z"
    pt = drone.find("point")
    assert abs(float(pt.get("lat")) - st.platform.latitude) < 1e-7
    assert abs(float(pt.get("lon")) - st.platform.longitude) < 1e-7
    assert abs(float(pt.get("hae")) - (st.platform.altitude_msl + 40.0)) < 0.06
    assert pt.get("ce") == pt.get("le") == "9999999.0"  # unknown, not invented
    assert drone.find("detail/contact").get("callsign") == "DROHNE-1"
    sensor = drone.find("detail/sensor")
    assert abs(float(sensor.get("fov")) - st.hfov) < 0.01 and abs(float(sensor.get("vfov")) - st.vfov) < 0.01
    assert abs(float(sensor.get("elevation")) - st.camera_elevation) < 0.06 and float(sensor.get("elevation")) < 0
    assert abs(float(sensor.get("range")) - st.slant_range) < 0.6
    assert drone.find("detail/__video").get("url") == "rtsp://10.0.0.5/drone"
    assert 0 <= float(drone.find("detail/track").get("course")) < 360

    assert poly.get("type") == "u-d-f" and poly.get("uid") == "dronebridge-uav-1-sichtfeld"
    ring = [tuple(map(float, l.get("point").split(","))) for l in poly.findall("detail/link")]
    assert len(ring) == 5 and ring[0] == ring[-1]
    for (lat, lon), c in zip(ring, st.corners):
        assert abs(lat - c.latitude) < 1e-7 and abs(lon - c.longitude) < 1e-7

    assert spi.get("type") == "b-m-p-s-p-i"
    assert abs(float(spi.find("point").get("lat")) - st.frame_center.latitude) < 1e-7
    link = spi.find("detail/link")
    assert link.get("uid") == "dronebridge-uav-1" and link.get("relation") == "p-p"


def test_cot_view_polygon_variants_and_missing_footprint():
    import dataclasses

    from dronesim.modules.cot import CotModule, build_cot_events, convex_hull

    st = _state()
    cone = _parse(build_cot_events(st, {**CotModule.DEFAULTS, "view_polygon": "cone", "spi": False}))
    assert len(cone) == 2
    ring = [tuple(map(float, l.get("point").split(","))) for l in cone[1].findall("detail/link")]
    assert (round(st.platform.latitude, 7), round(st.platform.longitude, 7)) in ring, "cone includes the drone"
    assert len(_parse(build_cot_events(st, {**CotModule.DEFAULTS, "view_polygon": "off"}))) == 2
    sky = dataclasses.replace(st, corners=[None] * 4, frame_center=None, slant_range=None)
    docs = _parse(build_cot_events(sky, CotModule.DEFAULTS))
    assert len(docs) == 1 and docs[0].find("detail/sensor").get("range") is None, "no invented footprint"
    square = [(0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.5, 0.5)]
    assert sorted(convex_hull(square)) == sorted(square[:4])


def _cot_module(**options):
    cfg = BridgeConfig.default()
    cfg.outputs["cot"].update(options)
    return build_modules(cfg, ModuleContext(bind="127.0.0.1", log=lambda m: None), ["cot"])[0]


def test_cot_udp_rate_limit():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(2)
    mod = _cot_module(target=f"127.0.0.1:{rx.getsockname()[1]}", rate_hz=1.0)
    mod.start()
    st = _state()
    for _ in range(10):  # 10 frames in a row -> only one update (3 events)
        mod.send_sample(st, b"")
    docs = [rx.recv(65536) for _ in range(3)]
    rx.settimeout(0.3)
    with pytest.raises(socket.timeout):
        rx.recv(65536)
    mod.stop()
    rx.close()
    assert [e.get("type") for e in _parse(docs)] == ["a-f-A-M-F-Q", "u-d-f", "b-m-p-s-p-i"]
    assert mod.addresses() == [f"udp://{mod.options['target']}"]


def _read_events(sock, count, timeout=10):
    sock.settimeout(timeout)
    buf = b""
    end = time.time() + timeout
    while buf.count(b"</event>") < count and time.time() < end:
        buf += sock.recv(65536)
    return [b"<?xml" + part for part in buf.split(b"<?xml")[1:]]


def test_cot_tcp_client_reconnects():
    import re

    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    mod = _cot_module(transport="tcp", target=f"127.0.0.1:{port}", rate_hz=50.0)
    mod.start()
    st = _state()
    srv.settimeout(10)
    try:
        for round_ in range(2):  # second round: the receiver went away and comes back
            conn, _ = srv.accept()
            conn.settimeout(0.05)
            buf = b""
            docs = []
            deadline = time.time() + 10
            while len(docs) < 3 and time.time() < deadline:
                mod.send_sample(st, b"")
                time.sleep(0.03)
                try:
                    buf += conn.recv(65536)
                except socket.timeout:
                    pass
                docs = re.findall(rb"<\?xml.*?</event>", buf, re.S)  # complete messages only
            assert len(docs) >= 3, round_
            assert all(e.get("uid").startswith("dronebridge-uav-1") for e in _parse(docs))
            assert _wait(lambda: (mod.send_sample(st, b""), time.sleep(0.02), mod.state == "läuft")[2], 5), mod.detail
            conn.close()
            # the sender notices the closed connection with the next messages and connects again
            # (the listening socket still accepts, so the new connection waits in its backlog)
            for _ in range(20):
                mod.send_sample(st, b"")
                time.sleep(0.03)
    finally:
        mod.stop()
        srv.close()


def test_cot_tcp_listen():
    port = free_port()
    mod = _cot_module(transport="tcp_listen", port=port, rate_hz=50.0)
    mod.start()
    assert mod.addresses() == [f"tcp://127.0.0.1:{port}"]
    client = socket.create_connection(("127.0.0.1", port), timeout=5)
    assert _wait(lambda: mod.clients() == 1)
    st = _state()
    mod._next = 0
    mod.send_sample(st, b"")
    docs = _read_events(client, 3)
    assert [e.get("type") for e in _parse(docs)] == ["a-f-A-M-F-Q", "u-d-f", "b-m-p-s-p-i"]
    client.close()
    mod.stop()


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        time.sleep(0.05)
    return cond()


def test_cot_option_errors():
    for opts, msg in (({"transport": "smoke"}, "CoT-Transport"), ({"view_polygon": "round"}, "view_polygon"),
                      ({"rate_hz": 0}, "rate_hz")):
        with pytest.raises(ValueError, match=msg):
            _cot_module(**opts).start()


def test_run_with_cot_only_needs_no_video(tmp_path):
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(5)
    cfg = _config(tmp_path, f"""
        [outputs.cot]
        enabled = true
        target = "127.0.0.1:{rx.getsockname()[1]}"
        rate_hz = 4.0
    """)
    proc = subprocess.Popen([sys.executable, "-m", "dronesim", "run", "-c", str(cfg), "--duration", "3"],
                            stderr=subprocess.PIPE, text=True)
    docs = []
    try:
        while True:
            docs.append(rx.recv(65536))
    except socket.timeout:
        pass
    err = proc.communicate(timeout=30)[1]
    rx.close()
    assert proc.returncode == 0, err
    drones = [e for e in _parse(docs) if e.get("type") == "a-f-A-M-F-Q"]
    assert 8 <= len(drones) <= 16


def test_rtsp_outputs_share_one_port():
    port = free_port()
    cfg = BridgeConfig.default()
    for name in ("rtsp_mp2t", "rtsp_h264"):
        cfg.outputs[name]["port"] = port
    ctx = ModuleContext(bind="127.0.0.1", log=lambda m: None)
    mp2t, h264 = build_modules(cfg, ctx, ["rtsp_mp2t", "rtsp_h264"])
    mp2t.start()
    h264.start()
    try:
        assert mp2t.server is h264.server, "one server, two paths"
        assert mp2t.addresses() == [f"rtsp://127.0.0.1:{port}/drone"]
        assert h264.addresses() == [f"rtsp://127.0.0.1:{port}/drone-h264"]
        c = Client(port)
        assert "MP2T" in c.request("DESCRIBE", f"rtsp://127.0.0.1:{port}/drone", {"Accept": "application/sdp"})[2]
        sdp = c.request("DESCRIBE", f"rtsp://127.0.0.1:{port}/drone-h264", {"Accept": "application/sdp"})[2]
        assert "H264/90000" in sdp and "MP2T" not in sdp
        assert c.request("DESCRIBE", f"rtsp://127.0.0.1:{port}/sonstwas")[0] == 404
        c.close()
        dup = build_modules(cfg, ctx, ["rtsp_mp2t"])[0]
        with pytest.raises(ValueError, match="schon von einer anderen RTSP-Ausgabe"):
            dup.start()
        mp2t.stop()  # the other path keeps running
        c = Client(port)
        assert c.request("DESCRIBE", f"rtsp://127.0.0.1:{port}/drone-h264", {"Accept": "application/sdp"})[0] == 200
        assert c.request("DESCRIBE", f"rtsp://127.0.0.1:{port}/drone")[0] == 404
        c.close()
    finally:
        mp2t.stop()
        h264.stop()
    assert not wait_port(port, 0.5), "port closed after the last RTSP output stopped"
