"""MISB ST 0601 "UAS Datalink Local Set" KLV encoder and decoder.

Only the tags the simulator produces are mapped explicitly. When decoding,
unknown tags are kept as hex strings so nothing is silently dropped.

Layout of one packet::

    16-byte Universal Key | BER length | (tag, BER length, value)* | tag 1 checksum

The Precision Time Stamp (tag 2) is written first and the checksum (tag 1)
last, as required by ST 0601.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Mapping

UAS_LOCAL_SET_KEY = bytes.fromhex("060e2b34020b01010e01030101000000")
UAS_LS_VERSION = 17

TAG_CHECKSUM = 1
TAG_PRECISION_TIME_STAMP = 2


class KLVError(ValueError):
    """Raised for malformed KLV data."""


# ---------------------------------------------------------------------------
# BER helpers
# ---------------------------------------------------------------------------


def encode_ber_length(length: int) -> bytes:
    """Encode a length as BER short form (< 128) or long form."""
    if length < 0:
        raise KLVError("negative length")
    if length < 0x80:
        return bytes([length])
    body = length.to_bytes((length.bit_length() + 7) // 8, "big")
    if len(body) > 0x7F:
        raise KLVError("length too large")
    return bytes([0x80 | len(body)]) + body


def decode_ber_length(data: bytes, offset: int = 0) -> tuple[int, int]:
    """Decode a BER length at ``offset``. Returns ``(length, next_offset)``."""
    if offset >= len(data):
        raise KLVError("truncated BER length")
    first = data[offset]
    if first < 0x80:
        return first, offset + 1
    n = first & 0x7F
    if n == 0:
        raise KLVError("indefinite BER length is not allowed in KLV")
    end = offset + 1 + n
    if end > len(data):
        raise KLVError("truncated BER length")
    return int.from_bytes(data[offset + 1 : end], "big"), end


def encode_ber_oid(value: int) -> bytes:
    """Encode a local-set tag number as BER-OID."""
    if value < 0:
        raise KLVError("negative tag")
    if value < 0x80:
        return bytes([value])
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append(0x80 | (value & 0x7F))
        value >>= 7
    return bytes(reversed(out))


def decode_ber_oid(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    while True:
        if offset >= len(data):
            raise KLVError("truncated BER-OID tag")
        b = data[offset]
        offset += 1
        value = (value << 7) | (b & 0x7F)
        if not b & 0x80:
            return value, offset


def checksum16(data: bytes) -> int:
    """ST 0601 16-bit running checksum (even bytes are the high byte)."""
    return ((sum(data[0::2]) << 8) + sum(data[1::2])) & 0xFFFF


# ---------------------------------------------------------------------------
# Value codecs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Codec:
    encode: Callable[[Any], bytes]
    decode: Callable[[bytes], Any]


def _uint(nbytes: int) -> Codec:
    max_value = (1 << (8 * nbytes)) - 1

    def enc(v: Any) -> bytes:
        i = int(round(float(v)))
        return min(max(i, 0), max_value).to_bytes(nbytes, "big")

    def dec(b: bytes) -> int:
        return int.from_bytes(b, "big")

    return Codec(enc, dec)


def _string() -> Codec:
    def enc(v: Any) -> bytes:
        data = str(v).encode("utf-8")
        if not 1 <= len(data) <= 127:
            raise KLVError("string values must be 1..127 bytes")
        return data

    def dec(b: bytes) -> str:
        return b.decode("utf-8", errors="replace")

    return Codec(enc, dec)


def _signed_map(span: float, nbytes: int) -> Codec:
    """Map +/- ``span`` onto the symmetric signed integer range.

    The most negative integer is the ST 0601 "error / out of range" marker.
    Values outside the range, NaN and ``None`` are encoded as that marker
    and decode back to ``None``.
    """
    max_int = (1 << (8 * nbytes - 1)) - 1
    marker = -(1 << (8 * nbytes - 1))

    def enc(v: Any) -> bytes:
        if v is None or not math.isfinite(float(v)) or abs(float(v)) > span:
            i = marker
        else:
            i = int(round(float(v) * max_int / span))
        return i.to_bytes(nbytes, "big", signed=True)

    def dec(b: bytes) -> float | None:
        i = int.from_bytes(b, "big", signed=True)
        if len(b) == nbytes and i == marker:
            return None
        bits = 8 * len(b) - 1
        return i * span / ((1 << bits) - 1)

    return Codec(enc, dec)


def _unsigned_map(lo: float, hi: float, nbytes: int, wrap: bool = False) -> Codec:
    """Map ``lo..hi`` linearly onto ``0..2^n-1``. ``wrap`` is used for angles."""
    max_int = (1 << (8 * nbytes)) - 1

    def enc(v: Any) -> bytes:
        x = float(v)
        if wrap:
            x %= hi - lo
            x += lo
        x = min(max(x, lo), hi)
        i = int(round((x - lo) * max_int / (hi - lo)))
        return i.to_bytes(nbytes, "big")

    def dec(b: bytes) -> float:
        i = int.from_bytes(b, "big")
        return lo + i * (hi - lo) / ((1 << (8 * len(b))) - 1)

    return Codec(enc, dec)


_ANGLE_360_U16 = _unsigned_map(0.0, 360.0, 2, wrap=True)
_ANGLE_360_U32 = _unsigned_map(0.0, 360.0, 4, wrap=True)
_ALTITUDE = _unsigned_map(-900.0, 19000.0, 2)
_FOV = _unsigned_map(0.0, 180.0, 2)
_LAT = _signed_map(90.0, 4)
_LON = _signed_map(180.0, 4)

#: tag -> (name, codec, unit)
TAGS: dict[int, tuple[str, Codec, str]] = {
    2: ("precision_time_stamp", _uint(8), "us since 1970-01-01 UTC"),
    3: ("mission_id", _string(), ""),
    5: ("platform_heading_angle", _ANGLE_360_U16, "deg"),
    6: ("platform_pitch_angle", _signed_map(20.0, 2), "deg"),
    7: ("platform_roll_angle", _signed_map(50.0, 2), "deg"),
    10: ("platform_designation", _string(), ""),
    11: ("image_source_sensor", _string(), ""),
    12: ("image_coordinate_system", _string(), ""),
    13: ("sensor_latitude", _LAT, "deg"),
    14: ("sensor_longitude", _LON, "deg"),
    15: ("sensor_true_altitude", _ALTITUDE, "m MSL"),
    16: ("sensor_horizontal_fov", _FOV, "deg"),
    17: ("sensor_vertical_fov", _FOV, "deg"),
    18: ("sensor_relative_azimuth_angle", _ANGLE_360_U32, "deg"),
    19: ("sensor_relative_elevation_angle", _signed_map(180.0, 4), "deg"),
    20: ("sensor_relative_roll_angle", _ANGLE_360_U32, "deg"),
    21: ("slant_range", _unsigned_map(0.0, 5_000_000.0, 4), "m"),
    22: ("target_width", _unsigned_map(0.0, 10_000.0, 2), "m"),
    23: ("frame_center_latitude", _LAT, "deg"),
    24: ("frame_center_longitude", _LON, "deg"),
    25: ("frame_center_elevation", _ALTITUDE, "m MSL"),
    56: ("platform_ground_speed", _uint(1), "m/s"),
    65: ("uas_datalink_ls_version_number", _uint(1), ""),
    82: ("corner_latitude_point_1_full", _LAT, "deg"),
    83: ("corner_longitude_point_1_full", _LON, "deg"),
    84: ("corner_latitude_point_2_full", _LAT, "deg"),
    85: ("corner_longitude_point_2_full", _LON, "deg"),
    86: ("corner_latitude_point_3_full", _LAT, "deg"),
    87: ("corner_longitude_point_3_full", _LON, "deg"),
    88: ("corner_latitude_point_4_full", _LAT, "deg"),
    89: ("corner_longitude_point_4_full", _LON, "deg"),
    90: ("platform_pitch_angle_full", _signed_map(90.0, 4), "deg"),
    91: ("platform_roll_angle_full", _signed_map(90.0, 4), "deg"),
}

NAME_TO_TAG: dict[str, int] = {name: tag for tag, (name, _, _) in TAGS.items()}


# ---------------------------------------------------------------------------
# Packets
# ---------------------------------------------------------------------------


def encode_uas_local_set(values: Mapping[str, Any], *, key: bytes = UAS_LOCAL_SET_KEY) -> bytes:
    """Encode a ``{tag_name: value}`` mapping as one ST 0601 KLV packet.

    ``None`` values are skipped. ``precision_time_stamp`` is mandatory.
    """
    if values.get("precision_time_stamp") is None:
        raise KLVError("precision_time_stamp (tag 2) is mandatory")
    tags = []
    for name, value in values.items():
        if value is None:
            continue
        try:
            tags.append(NAME_TO_TAG[name])
        except KeyError:
            raise KLVError(f"unknown ST 0601 item: {name!r}") from None
    tags.sort(key=lambda t: (t != TAG_PRECISION_TIME_STAMP, t))

    items = bytearray()
    for tag in tags:
        name, codec, _ = TAGS[tag]
        value_bytes = codec.encode(values[name])
        items += encode_ber_oid(tag) + encode_ber_length(len(value_bytes)) + value_bytes
    items += bytes([TAG_CHECKSUM, 2])

    packet = bytearray(key)
    packet += encode_ber_length(len(items) + 2)
    packet += items
    packet += checksum16(packet).to_bytes(2, "big")
    return bytes(packet)


def decode_uas_local_set(packet: bytes, *, verify_checksum: bool = True,
                         key: bytes = UAS_LOCAL_SET_KEY) -> dict[str, Any]:
    """Decode one ST 0601 packet into ``{tag_name: value}``."""
    if not packet.startswith(key):
        raise KLVError("packet does not start with the UAS Datalink LS key")
    length, pos = decode_ber_length(packet, len(key))
    end = pos + length
    if end > len(packet):
        raise KLVError("truncated KLV packet")

    result: dict[str, Any] = {}
    while pos < end:
        tag, pos = decode_ber_oid(packet, pos)
        ln, pos = decode_ber_length(packet, pos)
        value = packet[pos : pos + ln]
        pos += ln
        if pos > end:
            raise KLVError(f"item with tag {tag} overruns the packet")
        if tag == TAG_CHECKSUM:
            actual = int.from_bytes(value, "big")
            if verify_checksum:
                expected = checksum16(packet[: pos - ln])
                if ln != 2 or expected != actual:
                    raise KLVError(f"checksum mismatch: {actual:#06x} != {expected:#06x}")
            result["checksum"] = actual
            continue
        if tag in TAGS:
            name, codec, _ = TAGS[tag]
            try:
                result[name] = codec.decode(value)
            except (ValueError, UnicodeDecodeError):
                result[name] = value.hex()
        else:
            result[f"tag_{tag}"] = value.hex()
    return result


class KlvStreamSplitter:
    """Split a byte stream of concatenated KLV packets (e.g. ``ffmpeg -f data``)."""

    def __init__(self, key: bytes = UAS_LOCAL_SET_KEY) -> None:
        self.key = key
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        packets: list[bytes] = []
        key = self.key
        while True:
            idx = self._buf.find(key)
            if idx < 0:
                # Keep a possible partial key at the end of the buffer.
                if len(self._buf) >= len(key):
                    del self._buf[: len(self._buf) - len(key) + 1]
                break
            if idx:
                del self._buf[:idx]
            try:
                length, header_end = decode_ber_length(self._buf, len(key))
            except KLVError:
                if len(self._buf) > len(key) + 9:
                    del self._buf[:1]  # garbage after a key-like sequence, resync
                    continue
                break  # wait for more data
            total = header_end + length
            if len(self._buf) < total:
                break
            packets.append(bytes(self._buf[:total]))
            del self._buf[:total]
        return packets


def iter_klv_packets(data: bytes, key: bytes = UAS_LOCAL_SET_KEY) -> Iterator[bytes]:
    """Iterate over complete KLV packets in ``data``."""
    yield from KlvStreamSplitter(key).feed(data)
