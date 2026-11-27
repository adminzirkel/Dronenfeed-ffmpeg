from fractions import Fraction

import pytest

from dronesim.klv import decode_uas_local_set, encode_uas_local_set
from dronesim.mpegts import (STREAM_ID_METADATA, STREAM_TYPE_METADATA, TS_PACKET_SIZE, KlvInjector, TsDemuxer,
                             build_klv_pes, crc32_mpeg2, decode_timestamp, encode_timestamp, packetize, psi_section)


def test_crc32_mpeg2_check_value():
    assert crc32_mpeg2(b"123456789") == 0x0376E6E7


@pytest.mark.parametrize("ts", [0, 1, 90000, 2**32 + 12345, 2**33 - 1])
def test_timestamp_roundtrip(ts):
    assert decode_timestamp(encode_timestamp(ts)) == ts


@pytest.mark.parametrize("size", [0, 1, 175, 176, 183, 184, 185, 400, 1000])
def test_packetize_sizes_and_continuity(size):
    data = bytes(range(256)) * 4
    ts, cc = packetize(0x101, data[:size], 14)
    assert len(ts) % TS_PACKET_SIZE == 0
    packets = [ts[i : i + TS_PACKET_SIZE] for i in range(0, len(ts), TS_PACKET_SIZE)]
    assert all(p[0] == 0x47 for p in packets)
    assert packets[0][1] & 0x40 and not any(p[1] & 0x40 for p in packets[1:])
    assert [p[3] & 0x0F for p in packets] == [(14 + i) % 16 for i in range(len(packets))]
    assert cc == (14 + len(packets)) % 16


def fake_video_ts(n_frames, fps=25, base_pts=126000, video_pid=0x100, pmt_pid=0x1000):
    """Minimal TS as ffmpeg would write it: PAT, PMT (one H.264 stream), one PES per frame."""
    pat = psi_section(0x00, 1, (1).to_bytes(2, "big") + (0xE000 | pmt_pid).to_bytes(2, "big"))
    es = bytes([0x1B]) + (0xE000 | video_pid).to_bytes(2, "big") + (0xF000).to_bytes(2, "big")
    pmt = psi_section(0x02, 1, (0xE000 | video_pid).to_bytes(2, "big") + (0xF000).to_bytes(2, "big") + es)

    def psi_packet(pid, section, cc):
        payload = b"\x00" + section
        return bytes([0x47, 0x40 | (pid >> 8), pid & 0xFF, 0x10 | cc]) + payload + b"\xff" * (184 - len(payload))

    out = bytearray()
    cc = 0
    for i in range(n_frames):
        if i % 10 == 0:
            out += psi_packet(0, pat, (i // 10) % 16) + psi_packet(pmt_pid, pmt, (i // 10) % 16)
        pts = base_pts + i * 90000 // fps
        payload = bytes([i % 256]) * 700
        header = bytes([0x80, 0x80, 5]) + encode_timestamp(pts)
        pes = b"\x00\x00\x01\xe0\x00\x00" + header + payload
        ts, cc = packetize(video_pid, pes, cc)
        out += ts
    return bytes(out)


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_injector_inserts_one_klv_per_frame(mode):
    n = 30
    inj = KlvInjector(Fraction(25), mode=mode)
    for i in range(n):
        inj.add(i, encode_uas_local_set({"precision_time_stamp": i, "mission_id": f"F{i}"}))
    src = fake_video_ts(n)
    out = b"".join(inj.feed(src[i : i + 1000]) for i in range(0, len(src), 1000))
    assert inj.klv_inserted == n and inj.klv_missing == 0

    demux = TsDemuxer()
    pes = demux.feed(out) + demux.flush()
    klv_stream = demux.streams[inj.klv_pid]
    assert klv_stream.is_klv
    assert klv_stream.stream_type == (STREAM_TYPE_METADATA if mode == "sync" else 0x06)
    video = [p for p in pes if demux.streams[p.pid].is_video]
    klv = [p for p in pes if demux.streams[p.pid].is_klv]
    assert len(video) == len(klv) == n
    for i, k in enumerate(klv):
        (packet,) = k.klv_packets()
        assert decode_uas_local_set(packet)["mission_id"] == f"F{i}"
        if mode == "sync":
            assert k.stream_id == STREAM_ID_METADATA
            assert k.pts == video[i].pts
        else:
            assert k.pts is None


def test_injector_skips_frames_without_metadata():
    inj = KlvInjector(25)
    inj.add(3, encode_uas_local_set({"precision_time_stamp": 3}))
    inj.feed(fake_video_ts(6))
    assert inj.klv_inserted == 1 and inj.klv_missing == 5


def test_sync_pes_layout():
    klv = b"\x06\x0e" + b"x" * 20
    pes = build_klv_pes(klv, 90000, mode="sync", sequence=7)
    assert pes[:4] == b"\x00\x00\x01\xfc"
    assert pes[7] == 0x80 and pes[8] == 5  # PTS only
    cell = pes[14:]
    assert cell[0] == 0 and cell[1] == 7 and cell[2] == 0xDF
    assert int.from_bytes(cell[3:5], "big") == len(klv) and cell[5:] == klv
