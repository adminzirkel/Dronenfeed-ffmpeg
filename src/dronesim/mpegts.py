"""MPEG-2 transport stream tools for KLV metadata (MISB ST 1402).

* :class:`KlvInjector` inserts KLV metadata into a finished MPEG-TS stream,
  for example the H.264 output of ``ffmpeg ... -f mpegts pipe:1``. It adds a
  metadata stream to the PMT and puts one KLV packet right before every
  video frame, with **exactly the PTS of that frame**.
* :class:`TsDemuxer` is a small incremental demuxer used to read KLV and
  video PTS back out of a stream (tests, ``dronesim decode``).

Why not let FFmpeg mux the KLV itself? FFmpeg's TS muxer never writes the
Metadata AU Cell header of synchronous KLV, and FFmpeg 6.x's demuxer strips
5 bytes from *every* KLV PES packet. The only carriage every current FFmpeg
version reads correctly with frame-exact timestamps is ST 1402 synchronous
KLV (stream_type 0x15, stream_id 0xFC, AU Cell header, PTS), so we write it
ourselves.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from fractions import Fraction

from .klv import KlvStreamSplitter

TS_PACKET_SIZE = 188
SYNC_BYTE = 0x47
PAT_PID = 0x0000
NULL_PID = 0x1FFF
PTS_HZ = 90_000
PTS_MASK = (1 << 33) - 1

STREAM_TYPE_PRIVATE_DATA = 0x06
STREAM_TYPE_METADATA = 0x15
STREAM_ID_PRIVATE_1 = 0xBD
STREAM_ID_METADATA = 0xFC

VIDEO_STREAM_TYPES = {0x01, 0x02, 0x10, 0x1B, 0x24, 0x33}

KLV_MODES = ("sync", "async")


# ---------------------------------------------------------------------------
# Low level helpers
# ---------------------------------------------------------------------------


def _make_crc_table() -> list[int]:
    table = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if c & 0x80000000 else (c << 1)
        table.append(c & 0xFFFFFFFF)
    return table


_CRC_TABLE = _make_crc_table()


def crc32_mpeg2(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) ^ b) & 0xFF]
    return crc


def encode_timestamp(ts: int, prefix: int = 0b0010) -> bytes:
    """Encode a 33-bit PTS/DTS in the 5-byte PES header format."""
    ts &= PTS_MASK
    return bytes(
        [
            (prefix << 4) | (((ts >> 30) & 0x07) << 1) | 1,
            (ts >> 22) & 0xFF,
            (((ts >> 15) & 0x7F) << 1) | 1,
            (ts >> 7) & 0xFF,
            ((ts & 0x7F) << 1) | 1,
        ]
    )


def decode_timestamp(b: bytes) -> int:
    return (
        (((b[0] >> 1) & 0x07) << 30)
        | (b[1] << 22)
        | ((b[2] >> 1) << 15)
        | (b[3] << 7)
        | (b[4] >> 1)
    )


def psi_section(table_id: int, table_id_ext: int, body: bytes, version_byte: int = 0xC1) -> bytes:
    """Build a long-form PSI section (single section, with CRC)."""
    section_length = 5 + len(body) + 4
    if section_length > 1021:
        raise ValueError("PSI section too long")
    data = bytes(
        [
            table_id,
            0xB0 | ((section_length >> 8) & 0x0F),
            section_length & 0xFF,
            (table_id_ext >> 8) & 0xFF,
            table_id_ext & 0xFF,
            version_byte,
            0x00,
            0x00,
        ]
    ) + body
    return data + crc32_mpeg2(data).to_bytes(4, "big")


def packetize(pid: int, data: bytes, cc: int) -> tuple[bytes, int]:
    """Split a PES packet into TS packets (stuffing via adaptation field).

    Returns ``(ts_bytes, next_continuity_counter)``.
    """
    out = bytearray()
    pos = 0
    first = True
    while first or pos < len(data):
        remaining = len(data) - pos
        if remaining < TS_PACKET_SIZE - 4:
            stuffing = TS_PACKET_SIZE - 4 - remaining
            af = b"\x00" if stuffing == 1 else bytes([stuffing - 1, 0x00]) + b"\xff" * (stuffing - 2)
            chunk = data[pos:]
        else:
            af = b""
            chunk = data[pos : pos + TS_PACKET_SIZE - 4]
        pos += len(chunk)
        header = bytes(
            [
                SYNC_BYTE,
                (0x40 if first else 0x00) | ((pid >> 8) & 0x1F),
                pid & 0xFF,
                (0x30 if af else 0x10) | cc,
            ]
        )
        cc = (cc + 1) & 0x0F
        out += header + af + chunk
        first = False
    return bytes(out), cc


def _pes(stream_id: int, header_data: bytes, flags2: int, payload: bytes) -> bytes:
    optional = bytes([0x84, flags2, len(header_data)]) + header_data  # '10', data_alignment_indicator
    length = len(optional) + len(payload)
    if length > 0xFFFF:
        raise ValueError("payload too large for one PES packet")
    return b"\x00\x00\x01" + bytes([stream_id]) + length.to_bytes(2, "big") + optional + payload


def build_klv_pes(klv: bytes, pts: int | None, *, mode: str = "sync", sequence: int = 0,
                  service_id: int = 0) -> bytes:
    """Build one KLV PES packet.

    ``sync``: ST 1402 synchronous carriage. stream_id 0xFC, PTS, Metadata
    AU Cell header (service id, sequence number, flags, length) in front of
    the KLV bytes.
    ``async``: stream_id 0xBD, raw KLV bytes, no PTS.
    """
    if mode == "sync":
        if pts is None:
            raise ValueError("synchronous KLV needs a PTS")
        if len(klv) > 0xFFFF:
            raise ValueError("KLV packet too large for one AU cell")
        # cell_fragment_indication=11 (complete), decoder_config_flag=0,
        # random_access_indicator=1, reserved=1111
        cell = bytes([service_id & 0xFF, sequence & 0xFF, 0xDF]) + len(klv).to_bytes(2, "big") + klv
        return _pes(STREAM_ID_METADATA, encode_timestamp(pts), 0x80, cell)
    if mode == "async":
        return _pes(STREAM_ID_PRIVATE_1, b"", 0x00, klv)
    raise ValueError(f"unknown KLV mode {mode!r}")


def metadata_descriptor(service_id: int = 0) -> bytes:
    """ISO 13818-1 metadata_descriptor (tag 0x26) announcing KLV."""
    body = b"\xff\xff" + b"KLVA" + b"\xff" + b"KLVA" + bytes([service_id & 0xFF, 0x0F])
    return bytes([0x26, len(body)]) + body


def metadata_std_descriptor(input_leak_rate: int = 2500, buffer_size: int = 8,
                            output_leak_rate: int = 2500) -> bytes:
    """metadata_STD_descriptor (tag 0x27). Rates in 400 bit/s, buffer in KiB."""
    v = (
        (0b11 << 70) | ((input_leak_rate & 0x3FFFFF) << 48)
        | (0b11 << 46) | ((buffer_size & 0x3FFFFF) << 24)
        | (0b11 << 22) | (output_leak_rate & 0x3FFFFF)
    )
    return bytes([0x27, 9]) + v.to_bytes(9, "big")


def metadata_pointer_descriptor(program_number: int, service_id: int = 0) -> bytes:
    """metadata_pointer_descriptor (tag 0x25) for the program_info loop."""
    body = (
        b"\xff\xff" + b"KLVA" + b"\xff" + b"KLVA"
        + bytes([service_id & 0xFF, 0x1F])  # no locator record, carriage in same TS
        + program_number.to_bytes(2, "big")
    )
    return bytes([0x25, len(body)]) + body


def registration_descriptor(fmt: bytes = b"KLVA") -> bytes:
    return bytes([0x05, 4]) + fmt


def _payload_offset(pkt: bytes) -> int | None:
    afc = (pkt[3] >> 4) & 0x03
    if not afc & 0x01:
        return None
    offset = 4
    if afc & 0x02:
        offset += 1 + pkt[4]
    return offset if offset < TS_PACKET_SIZE else None


def _pes_header_pts(payload: bytes) -> int | None:
    if len(payload) < 14 or payload[0:3] != b"\x00\x00\x01":
        return None
    if payload[7] & 0x80 and payload[8] >= 5:
        return decode_timestamp(payload[9:14])
    return None


# ---------------------------------------------------------------------------
# Injector
# ---------------------------------------------------------------------------


class KlvInjector:
    """Insert one KLV packet per video frame into a single-program MPEG-TS stream.

    Use :meth:`add` to register the KLV packet for frame *n* (counted from 0)
    before that frame reaches the encoder, then pass the encoder's TS output
    through :meth:`feed`. The frame number of every video PES packet is
    derived from its PTS relative to the first video frame.
    """

    def __init__(self, fps: float | Fraction, *, mode: str = "sync", klv_pid: int | None = None,
                 service_id: int = 0, max_pending: int = 1000) -> None:
        if mode not in KLV_MODES:
            raise ValueError(f"mode must be one of {KLV_MODES}")
        self.fps = Fraction(fps).limit_denominator(100_000)
        self.mode = mode
        self.klv_pid = klv_pid
        self.service_id = service_id
        self.max_pending = max_pending
        self.pmt_pid: int | None = None
        self.program_number: int | None = None
        self.video_pid: int | None = None
        self.base_pts: int | None = None
        self.frames_seen = 0
        self.klv_inserted = 0
        self.klv_missing = 0
        self._pending: dict[int, bytes] = {}
        self._lock = threading.Lock()
        self._cc = 0
        self._seq = 0
        self._buf = bytearray()
        self._pmt_cache: dict[bytes, bytes] = {}

    def add(self, frame_index: int, klv: bytes) -> None:
        with self._lock:
            self._pending[frame_index] = klv
            if len(self._pending) > self.max_pending:
                for key in sorted(self._pending)[: len(self._pending) - self.max_pending]:
                    del self._pending[key]

    def frame_index(self, pts: int) -> int:
        if self.base_pts is None:
            self.base_pts = pts
        delta = (pts - self.base_pts) & PTS_MASK
        return round(delta * self.fps / PTS_HZ)

    def feed(self, data: bytes) -> bytes:
        self._buf += data
        buf = self._buf
        out = bytearray()
        pos = 0
        n = len(buf)
        while n - pos >= TS_PACKET_SIZE:
            if buf[pos] != SYNC_BYTE:
                nxt = buf.find(b"\x47", pos + 1)
                pos = n if nxt < 0 else nxt
                continue
            out += self._process(bytes(buf[pos : pos + TS_PACKET_SIZE]))
            pos += TS_PACKET_SIZE
        del buf[:pos]
        return bytes(out)

    # -- internals -----------------------------------------------------------

    def _process(self, pkt: bytes) -> bytes:
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        pusi = bool(pkt[1] & 0x40)
        if pid == PAT_PID:
            if pusi:
                self._parse_pat(pkt)
            return pkt
        if pid == self.pmt_pid:
            return self._rewrite_pmt(pkt) if pusi else pkt
        if pid == self.video_pid and pusi:
            off = _payload_offset(pkt)
            pts = _pes_header_pts(pkt[off:]) if off is not None else None
            if pts is not None:
                idx = self.frame_index(pts)
                self.frames_seen += 1
                with self._lock:
                    klv = self._pending.pop(idx, None)
                    for stale in [k for k in self._pending if k < idx]:
                        del self._pending[stale]
                if klv is None:
                    self.klv_missing += 1
                    return pkt
                pes = build_klv_pes(klv, pts, mode=self.mode, sequence=self._seq, service_id=self.service_id)
                self._seq = (self._seq + 1) & 0xFF
                packets, self._cc = packetize(self.klv_pid, pes, self._cc)
                self.klv_inserted += 1
                return packets + pkt
        return pkt

    def _parse_pat(self, pkt: bytes) -> None:
        off = _payload_offset(pkt)
        if off is None:
            return
        section = pkt[off + 1 + pkt[off] :]
        if len(section) < 12 or section[0] != 0x00:
            return
        end = 3 + (((section[1] & 0x0F) << 8) | section[2]) - 4
        for i in range(8, min(end, len(section) - 3), 4):
            program = (section[i] << 8) | section[i + 1]
            if program != 0:
                self.program_number = program
                self.pmt_pid = ((section[i + 2] & 0x1F) << 8) | section[i + 3]
                return

    def _rewrite_pmt(self, pkt: bytes) -> bytes:
        cached = self._pmt_cache.get(pkt[4:])
        if cached is not None:
            return pkt[:4] + cached
        off = _payload_offset(pkt)
        if off is None:
            return pkt
        start = off + 1 + pkt[off]
        section = pkt[start:]
        if len(section) < 16 or section[0] != 0x02:
            return pkt
        end = 3 + (((section[1] & 0x0F) << 8) | section[2])
        if end > len(section) or crc32_mpeg2(section[:end]) != 0:
            return pkt  # spans several TS packets or corrupt: leave untouched

        program_number = (section[3] << 8) | section[4]
        version_byte = section[5]
        pcr_pid_field = section[8:10]
        pi_len = ((section[10] & 0x0F) << 8) | section[11]
        program_info = section[12 : 12 + pi_len]
        es_loop = bytearray()
        pids = set()
        i = 12 + pi_len
        while i + 5 <= end - 4:
            stream_type = section[i]
            pid = ((section[i + 1] & 0x1F) << 8) | section[i + 2]
            es_len = ((section[i + 3] & 0x0F) << 8) | section[i + 4]
            entry = section[i : i + 5 + es_len]
            i += 5 + es_len
            pids.add(pid)
            if self.klv_pid is not None and pid == self.klv_pid and stream_type in (0x06, 0x15):
                continue  # drop an existing entry for our PID
            es_loop += entry
            if self.video_pid is None and stream_type in VIDEO_STREAM_TYPES:
                self.video_pid = pid
        if self.klv_pid is None:
            candidate = max(pids | {0x100}) + 1
            while candidate in pids or candidate == self.pmt_pid:
                candidate += 1
            self.klv_pid = candidate

        if self.mode == "sync":
            program_info += metadata_pointer_descriptor(program_number, self.service_id)
            es_info = metadata_descriptor(self.service_id) + metadata_std_descriptor()
            stream_type = STREAM_TYPE_METADATA
        else:
            es_info = registration_descriptor()
            stream_type = STREAM_TYPE_PRIVATE_DATA
        es_loop += (
            bytes([stream_type])
            + (0xE000 | self.klv_pid).to_bytes(2, "big")
            + (0xF000 | len(es_info)).to_bytes(2, "big")
            + es_info
        )
        body = (
            pcr_pid_field
            + (0xF000 | len(program_info)).to_bytes(2, "big")
            + program_info
            + es_loop
        )
        new_section = psi_section(0x02, program_number, bytes(body), version_byte)
        new_pkt = pkt[:start] + new_section
        if len(new_pkt) > TS_PACKET_SIZE:
            raise ValueError("rewritten PMT does not fit into one TS packet")
        new_pkt += b"\xff" * (TS_PACKET_SIZE - len(new_pkt))
        self._pmt_cache[pkt[4:]] = new_pkt[4:]
        return new_pkt


# ---------------------------------------------------------------------------
# Demuxer
# ---------------------------------------------------------------------------


class TsJoiner:
    """Lets a new receiver join a running transport stream cleanly.

    Remembers the latest PAT and PMT and finds random access points (video key frames with
    random_access_indicator). ``entry(data)`` returns PAT + PMT + the data from the key frame on,
    or ``None`` while there is no key frame in ``data`` yet.
    """

    def __init__(self) -> None:
        self.pat = b""
        self.pmt = b""
        self.keyframe_at: int | None = None

    def scan(self, data: bytes) -> int | None:
        """Update PAT/PMT from ``data`` (whole TS packets); offset of the first key frame packet or None."""
        keyframe_at = None
        for off in range(0, len(data) - TS_PACKET_SIZE + 1, TS_PACKET_SIZE):
            b1 = data[off + 1]
            if not b1 & 0x40:  # payload_unit_start_indicator
                continue
            pid = ((b1 & 0x1F) << 8) | data[off + 2]
            if pid == 0:
                self.pat = data[off : off + TS_PACKET_SIZE]
                continue
            afc = (data[off + 3] >> 4) & 0x03
            p = off + 4
            if afc & 0x02:
                af_len = data[p]
                if keyframe_at is None and af_len and data[p + 1] & 0x40:
                    keyframe_at = off
                p += 1 + af_len
            if afc & 0x01 and p < off + TS_PACKET_SIZE:
                t = p + 1 + data[p]
                if t < off + TS_PACKET_SIZE and data[t] == 0x02:  # PMT section
                    self.pmt = data[off : off + TS_PACKET_SIZE]
        self.keyframe_at = keyframe_at
        return keyframe_at

    def entry(self, data: bytes) -> bytes | None:
        """Start of the stream for a new receiver (call after :meth:`scan` with the same data)."""
        if self.keyframe_at is None or not (self.pat and self.pmt):
            return None
        return self.pat + self.pmt + data[self.keyframe_at :]


@dataclass
class ElementaryStream:
    pid: int
    stream_type: int
    descriptors: list[tuple[int, bytes]] = field(default_factory=list)

    @property
    def format_identifier(self) -> bytes | None:
        for tag, data in self.descriptors:
            if tag == 0x05 and len(data) >= 4:  # registration descriptor
                return data[:4]
            if tag == 0x26 and len(data) >= 11:  # metadata descriptor
                return data[7:11] if data[6] == 0xFF else None
        return None

    @property
    def is_klv(self) -> bool:
        return (
            self.stream_type in (STREAM_TYPE_PRIVATE_DATA, STREAM_TYPE_METADATA)
            and self.format_identifier == b"KLVA"
        )

    @property
    def is_video(self) -> bool:
        return self.stream_type in VIDEO_STREAM_TYPES


@dataclass
class PesPacket:
    pid: int
    stream_type: int
    stream_id: int
    pts: int | None
    dts: int | None
    payload: bytes

    def klv_packets(self) -> list[bytes]:
        """KLV packets in this PES, with ST 1402 AU Cell headers removed."""
        data = self.payload
        if self.stream_type == STREAM_TYPE_METADATA and self.stream_id == STREAM_ID_METADATA:
            cells = bytearray()
            pos = 0
            while pos + 5 <= len(data):
                ln = (data[pos + 3] << 8) | data[pos + 4]
                cells += data[pos + 5 : pos + 5 + ln]
                pos += 5 + ln
            data = bytes(cells)
        return KlvStreamSplitter().feed(data)


class TsDemuxer:
    """Incremental MPEG-TS demuxer that yields complete PES packets."""

    def __init__(self) -> None:
        self.pmt_pids: set[int] = set()
        self.streams: dict[int, ElementaryStream] = {}
        self._pes: dict[int, bytearray] = {}
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[PesPacket]:
        self._buf += data
        out: list[PesPacket] = []
        buf = self._buf
        pos = 0
        n = len(buf)
        while n - pos >= TS_PACKET_SIZE:
            if buf[pos] != SYNC_BYTE:
                nxt = buf.find(b"\x47", pos + 1)
                pos = n if nxt < 0 else nxt
                continue
            self._handle_packet(bytes(buf[pos : pos + TS_PACKET_SIZE]), out)
            pos += TS_PACKET_SIZE
        del buf[:pos]
        return out

    def flush(self) -> list[PesPacket]:
        out: list[PesPacket] = []
        for pid in list(self._pes):
            self._emit(pid, out)
        return out

    @property
    def klv_pids(self) -> list[int]:
        return [pid for pid, s in self.streams.items() if s.is_klv]

    # -- internals -----------------------------------------------------------

    def _handle_packet(self, pkt: bytes, out: list[PesPacket]) -> None:
        pusi = bool(pkt[1] & 0x40)
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        offset = _payload_offset(pkt)
        if offset is None:
            return
        payload = pkt[offset:]

        if pid == PAT_PID or pid in self.pmt_pids:
            if pusi:
                section = payload[1 + payload[0] :]
                if pid == PAT_PID:
                    self._parse_pat(section)
                else:
                    self._parse_pmt(section)
            return

        if pid not in self.streams:
            return
        if pusi:
            if pid in self._pes:
                self._emit(pid, out)
            self._pes[pid] = bytearray(payload)
        elif pid in self._pes:
            self._pes[pid] += payload
        else:
            return
        buf = self._pes[pid]
        if len(buf) >= 6:
            pes_length = (buf[4] << 8) | buf[5]
            if pes_length and len(buf) >= 6 + pes_length:
                self._emit(pid, out)

    @staticmethod
    def _section_end(section: bytes) -> int | None:
        if len(section) < 3:
            return None
        end = 3 + (((section[1] & 0x0F) << 8) | section[2])
        if end > len(section) or end < 12 or crc32_mpeg2(section[:end]) != 0:
            return None
        return end - 4

    def _parse_pat(self, section: bytes) -> None:
        if not section or section[0] != 0x00:
            return
        end = self._section_end(section)
        if end is None:
            return
        for i in range(8, end - 3, 4):
            program = (section[i] << 8) | section[i + 1]
            if program != 0:
                self.pmt_pids.add(((section[i + 2] & 0x1F) << 8) | section[i + 3])

    def _parse_pmt(self, section: bytes) -> None:
        if not section or section[0] != 0x02:
            return
        end = self._section_end(section)
        if end is None:
            return
        pi_len = ((section[10] & 0x0F) << 8) | section[11]
        i = 12 + pi_len
        while i + 5 <= end:
            stream_type = section[i]
            pid = ((section[i + 1] & 0x1F) << 8) | section[i + 2]
            es_len = ((section[i + 3] & 0x0F) << 8) | section[i + 4]
            descriptors = []
            j = i + 5
            while j + 2 <= i + 5 + es_len:
                tag, ln = section[j], section[j + 1]
                descriptors.append((tag, bytes(section[j + 2 : j + 2 + ln])))
                j += 2 + ln
            self.streams[pid] = ElementaryStream(pid, stream_type, descriptors)
            i += 5 + es_len

    def _emit(self, pid: int, out: list[PesPacket]) -> None:
        buf = self._pes.pop(pid)
        if len(buf) < 9 or buf[0:3] != b"\x00\x00\x01":
            return
        stream_id = buf[3]
        pes_length = (buf[4] << 8) | buf[5]
        end = 6 + pes_length if pes_length else len(buf)
        flags = buf[7]
        header_length = buf[8]
        pts = dts = None
        if flags & 0x80 and header_length >= 5:
            pts = decode_timestamp(buf[9:14])
        if flags & 0x40 and header_length >= 10:
            dts = decode_timestamp(buf[14:19])
        payload = bytes(buf[9 + header_length : end])
        out.append(PesPacket(pid, self.streams[pid].stream_type, stream_id, pts, dts, payload))
