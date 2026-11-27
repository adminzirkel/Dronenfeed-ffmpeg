import pytest

from dronesim.klv import (TAGS, UAS_LOCAL_SET_KEY, KLVError, KlvStreamSplitter, checksum16,
                          decode_ber_length, decode_ber_oid, decode_uas_local_set, encode_ber_length,
                          encode_ber_oid, encode_uas_local_set)

# Example values from MISB ST 0601 (value -> big-endian encoding)
ST0601_EXAMPLES = {
    2: (1224807209913000, "000459f4a6aa4aa8"),
    5: (159.9744, "71c2"),
    6: (-0.4315251, "fd3d"),
    7: (3.405814, "08b8"),
    13: (60.17682296, "5595b66d"),
    14: (128.42675904, "5b5360c4"),
    15: (14190.72, "c221"),
    16: (144.5713, "cd9c"),
    17: (152.6436, "d917"),
    18: (160.71921147, "724a0a20"),
    19: (-168.79232483, "87f84b86"),
    23: (-10.54238863, "f101a229"),
    24: (29.15789012, "14bc082b"),
    25: (3216.037, "34f3"),
    56: (140, "8c"),
}


@pytest.mark.parametrize("tag", sorted(ST0601_EXAMPLES))
def test_st0601_example_encodings(tag):
    value, expected = ST0601_EXAMPLES[tag]
    codec = TAGS[tag][1]
    assert codec.encode(value).hex() == expected
    decoded = codec.decode(bytes.fromhex(expected))
    assert decoded == pytest.approx(value, abs=0.01)


@pytest.mark.parametrize("n", [0, 1, 127, 128, 255, 256, 65535, 1 << 20])
def test_ber_length_roundtrip(n):
    enc = encode_ber_length(n)
    assert decode_ber_length(enc, 0) == (n, len(enc))
    assert (len(enc) == 1) == (n < 128)


@pytest.mark.parametrize("n", [1, 65, 127, 128, 144, 16383, 16384])
def test_ber_oid_roundtrip(n):
    enc = encode_ber_oid(n)
    assert decode_ber_oid(enc, 0) == (n, len(enc))


def test_checksum_matches_reference_algorithm():
    data = bytes(range(37))
    bcc = 0
    for i, b in enumerate(data):
        bcc += b << (8 * ((i + 1) % 2))
    assert checksum16(data) == bcc & 0xFFFF


def sample_values():
    return {
        "precision_time_stamp": 1_795_773_600_000_000,
        "mission_id": "TEST",
        "platform_heading_angle": 123.4,
        "platform_pitch_angle": -4.5,
        "platform_roll_angle": 7.25,
        "sensor_latitude": 52.4736,
        "sensor_longitude": 13.401,
        "sensor_true_altitude": 150.0,
        "sensor_horizontal_fov": 45.0,
        "sensor_vertical_fov": 25.9,
        "sensor_relative_azimuth_angle": 87.0,
        "sensor_relative_elevation_angle": -30.0,
        "sensor_relative_roll_angle": 359.5,
        "corner_latitude_point_1_full": 52.475,
        "corner_longitude_point_1_full": 13.399,
        "uas_datalink_ls_version_number": 17,
    }


def test_packet_roundtrip_and_layout():
    pkt = encode_uas_local_set(sample_values())
    assert pkt.startswith(UAS_LOCAL_SET_KEY)
    length, off = decode_ber_length(pkt, 16)
    assert off + length == len(pkt)
    assert pkt[off] == 2, "precision time stamp must be the first item"
    assert pkt[-4:-2] == b"\x01\x02", "checksum must be the last item"
    out = decode_uas_local_set(pkt)
    resolution = {"sensor_true_altitude": 19900 / 65535}  # 2-byte altitude: ~0.3 m steps
    for k, v in sample_values().items():
        assert out[k] == pytest.approx(v, abs=resolution.get(k, 360 / 65535)), k


def test_checksum_is_verified():
    pkt = bytearray(encode_uas_local_set(sample_values()))
    pkt[30] ^= 0xFF
    with pytest.raises(KLVError):
        decode_uas_local_set(bytes(pkt))
    decode_uas_local_set(bytes(pkt), verify_checksum=False)


def test_out_of_range_uses_error_marker():
    pkt = encode_uas_local_set({"precision_time_stamp": 1, "platform_pitch_angle": 35.0})
    assert decode_uas_local_set(pkt)["platform_pitch_angle"] is None


def test_none_values_are_skipped_and_unknown_names_rejected():
    pkt = encode_uas_local_set({"precision_time_stamp": 1, "slant_range": None})
    assert "slant_range" not in decode_uas_local_set(pkt)
    with pytest.raises(KLVError):
        encode_uas_local_set({"precision_time_stamp": 1, "no_such_tag": 3})
    with pytest.raises(KLVError):
        encode_uas_local_set({"mission_id": "x"})


def test_angles_wrap():
    pkt = encode_uas_local_set({"precision_time_stamp": 1, "platform_heading_angle": -10.0})
    assert decode_uas_local_set(pkt)["platform_heading_angle"] == pytest.approx(350.0, abs=0.01)


def test_stream_splitter_handles_fragments_and_garbage():
    packets = [encode_uas_local_set({**sample_values(), "precision_time_stamp": i}) for i in range(5)]
    stream = b"\x00garbage" + b"".join(packets[:2]) + b"\xff\xff" + b"".join(packets[2:])
    splitter = KlvStreamSplitter()
    got = []
    for i in range(0, len(stream), 7):
        got += splitter.feed(stream[i : i + 7])
    assert got == packets
