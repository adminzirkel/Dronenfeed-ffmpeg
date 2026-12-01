"""Read ST 0601 metadata back out of a transport stream (file, UDP or any ffmpeg input)."""

from __future__ import annotations

import ipaddress
import socket
import struct
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path as FsPath
from typing import Any, Iterable, Iterator
from urllib.parse import urlsplit

from .klv import KLVError, decode_uas_local_set
from .mpegts import PTS_HZ, TsDemuxer


@dataclass
class KlvRecord:
    pid: int
    pts: int | None
    values: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"pid": self.pid, "pts": self.pts,
                               "pts_time": None if self.pts is None else round(self.pts / PTS_HZ, 6)}
        ts = self.values.get("precision_time_stamp")
        if isinstance(ts, int):
            dt = datetime.fromtimestamp(ts / 1e6, tz=timezone.utc)
            out["time"] = dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts % 1_000_000:06d}Z"
        out["st0601"] = {k: (round(v, 7) if isinstance(v, float) else v) for k, v in self.values.items()}
        return out


def iter_ts_chunks(source: str, ffmpeg: str = "ffmpeg", chunk_size: int = 1 << 16) -> Iterator[bytes]:
    """Yield raw TS bytes from a local file, ``udp://`` (native) or any URL ffmpeg can open."""
    if FsPath(source).is_file():
        with open(source, "rb") as fh:
            while chunk := fh.read(chunk_size):
                yield chunk
        return
    url = urlsplit(source)
    if url.scheme == "udp":
        yield from _udp_chunks(url.hostname or "0.0.0.0", url.port or 5000)
        return
    # Anything else (srt://, rtp://, http://, ...): let ffmpeg receive and remux to TS.
    # FFmpeg's demuxer removes the AU Cell headers, its muxer writes the plain KLV.
    # TsDemuxer handles both variants.
    try:
        from .encoder import find_tool

        ffmpeg = find_tool(ffmpeg)
    except Exception:  # noqa: BLE001 - fall back to the given name
        pass
    transport = ["-rtsp_transport", "tcp"] if url.scheme == "rtsp" else []
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "error", *transport, "-i", source,
           "-map", "0:d", "-c", "copy", "-f", "mpegts", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    try:
        assert proc.stdout is not None
        while chunk := proc.stdout.read1(chunk_size):
            yield chunk
    finally:
        proc.kill()
        proc.wait()


def _udp_chunks(host: str, port: int) -> Iterator[bytes]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    try:
        multicast = ipaddress.ip_address(host).is_multicast
    except ValueError:
        multicast = False
    sock.bind(("" if multicast else host, port))
    if multicast:
        mreq = struct.pack("4s4s", socket.inet_aton(host), socket.inet_aton("0.0.0.0"))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    try:
        while True:
            yield sock.recv(65536)
    finally:
        sock.close()


def iter_klv_records(chunks: Iterable[bytes], *, verify_checksum: bool = True) -> Iterator[KlvRecord]:
    demux = TsDemuxer()

    def records(pes_list):
        for pes in pes_list:
            stream = demux.streams.get(pes.pid)
            if stream is None or not stream.is_klv:
                continue
            for packet in pes.klv_packets():
                try:
                    values = decode_uas_local_set(packet, verify_checksum=verify_checksum)
                except KLVError as exc:
                    values = {"error": str(exc), "raw": packet.hex()}
                yield KlvRecord(pes.pid, pes.pts, values)

    for chunk in chunks:
        yield from records(demux.feed(chunk))
    yield from records(demux.flush())
