"""Built-in RTSP server: serves the finished MPEG-TS (H.264 + KLV) as MP2T over RTP.

Why MP2T (RFC 2250, payload type 33) instead of separate H.264/KLV RTP tracks?
FFmpeg's RTSP client has no RTP depacketizer for KLV (RFC 6597). It does
support MP2T and runs the payload through its full MPEG-TS demuxer, so an
FFmpeg-based receiver (``ffmpeg -i rtsp://...``, OpenCV, ...) gets the video
*and* the frame-synchronous KLV stream, exactly as over UDP.

Supported: OPTIONS, DESCRIBE, SETUP (RTP/AVP/TCP interleaved and RTP/AVP UDP
unicast), PLAY, PAUSE, TEARDOWN, GET_PARAMETER/SET_PARAMETER. Several clients
can connect at the same time. Late joiners resync on the next PAT/PMT and key
frame. No authentication.
"""

from __future__ import annotations

import queue
import random
import secrets
import socket
import struct
import sys
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

from .mpegts import TS_PACKET_SIZE

RTP_PAYLOAD_MP2T = 33
TS_PER_RTP = 7
RTP_PAYLOAD_SIZE = TS_PER_RTP * TS_PACKET_SIZE
SESSION_TIMEOUT_S = 60
PUBLIC_METHODS = "OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, TEARDOWN, GET_PARAMETER, SET_PARAMETER"

STATUS_TEXT = {
    200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed",
    454: "Session Not Found", 455: "Method Not Valid in This State", 459: "Aggregate Operation Not Allowed",
    461: "Unsupported Transport", 500: "Internal Server Error", 501: "Not Implemented",
}


def _default_log(msg: str) -> None:
    print(f"[dronesim] {msg}", file=sys.stderr, flush=True)


def local_ip() -> str | None:
    """Best guess of this machine's LAN address (no packets are sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


class _Session:
    """One playing RTP stream towards one client."""

    def __init__(self, conn: "_Connection", *, transport: str, channel: int = 0,
                 udp_dest: tuple | None = None, udp_socks: tuple | None = None, max_queue: int = 4096) -> None:
        self.id = secrets.token_hex(8)
        self.conn = conn
        self.transport = transport
        self.channel = channel
        self.udp_dest = udp_dest
        self.udp_socks = udp_socks
        self.ssrc = random.getrandbits(32)
        self.seq = random.getrandbits(16)
        self.playing = False
        self.alive = True
        self.synced = False  # starts at the first key frame after PLAY
        self._buf = bytearray()
        self._queue: queue.Queue[bytes] = queue.Queue(max_queue)
        self._thread: threading.Thread | None = None

    def feed(self, data: bytes, rtp_time: int) -> None:
        """Append TS bytes and send every complete 7-packet RTP payload."""
        self._buf += data
        while len(self._buf) >= RTP_PAYLOAD_SIZE:
            self.offer(bytes(self._buf[:RTP_PAYLOAD_SIZE]), rtp_time)
            del self._buf[:RTP_PAYLOAD_SIZE]

    def play(self) -> None:
        self.playing = True
        if self._thread is None:
            self._thread = threading.Thread(target=self._send_loop, name=f"rtsp-{self.id}", daemon=True)
            self._thread.start()

    def offer(self, payload: bytes, rtp_time: int) -> None:
        if not (self.playing and self.alive):
            return
        header = struct.pack("!BBHII", 0x80, RTP_PAYLOAD_MP2T, self.seq, rtp_time, self.ssrc)
        self.seq = (self.seq + 1) & 0xFFFF
        try:
            self._queue.put_nowait(header + payload)
        except queue.Full:
            self.conn.server.log(f"RTSP: Client {self.conn.peer} zu langsam, Verbindung getrennt")
            self.stop()
            self.conn.close()

    def _send_loop(self) -> None:
        while self.alive:
            try:
                pkt = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if self.transport == "tcp":
                    self.conn.send(b"$" + bytes([self.channel]) + struct.pack("!H", len(pkt)) + pkt)
                else:
                    self.udp_socks[0].sendto(pkt, self.udp_dest)
            except OSError:
                if self.transport == "tcp":
                    self.stop()
                    self.conn.close()
                # UDP: ICMP errors etc. are ignored, the control connection decides

    def stop(self) -> None:
        self.alive = False
        self.playing = False
        if self.udp_socks:
            for s in self.udp_socks:
                try:
                    s.close()
                except OSError:
                    pass


class _Connection(threading.Thread):
    """RTSP control connection (and, for TCP transport, the media channel)."""

    def __init__(self, server: "RtspServer", sock: socket.socket, addr) -> None:
        super().__init__(name=f"rtsp-conn-{addr[0]}", daemon=True)
        self.server = server
        self.sock = sock
        self.peer = addr[0]
        self.sessions: dict[str, _Session] = {}
        self._wlock = threading.Lock()
        self._closed = False

    # -- I/O -------------------------------------------------------------------

    def send(self, data: bytes) -> None:
        with self._wlock:
            self.sock.sendall(data)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for s in list(self.sessions.values()):
            s.stop()
            self.server._remove(s)
        self.sessions.clear()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def run(self) -> None:
        buf = bytearray()
        try:
            while not self._closed:
                data = self.sock.recv(65536)
                if not data:
                    break
                buf += data
                while buf:
                    if buf[0] == 0x24:  # '$' interleaved frame from the client (RTCP receiver reports)
                        if len(buf) < 4:
                            break
                        length = struct.unpack("!H", buf[2:4])[0]
                        if len(buf) < 4 + length:
                            break
                        del buf[: 4 + length]
                        continue
                    end = buf.find(b"\r\n\r\n")
                    if end < 0:
                        if len(buf) > 65536:
                            raise ValueError("request header too large")
                        break
                    head = bytes(buf[:end]).decode("utf-8", errors="replace")
                    headers = self._parse_headers(head)
                    body_len = int(headers.get("content-length", "0") or 0)
                    if len(buf) < end + 4 + body_len:
                        break
                    del buf[: end + 4 + body_len]
                    self._handle_request(head.split("\r\n", 1)[0], headers)
        except (OSError, ValueError):
            pass
        finally:
            if self.sessions:
                self.server.log(f"RTSP: Client {self.peer} getrennt")
            self.close()

    @staticmethod
    def _parse_headers(head: str) -> dict[str, str]:
        headers = {}
        for line in head.split("\r\n")[1:]:
            key, sep, value = line.partition(":")
            if sep:
                headers[key.strip().lower()] = value.strip()
        return headers

    def _respond(self, code: int, cseq: str | None, headers: dict[str, str] | None = None, body: bytes = b"") -> None:
        lines = [f"RTSP/1.0 {code} {STATUS_TEXT.get(code, 'Error')}"]
        if cseq is not None:
            lines.append(f"CSeq: {cseq}")
        lines.append("Server: dronesim")
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        if body:
            lines.append(f"Content-Length: {len(body)}")
        self.send(("\r\n".join(lines) + "\r\n\r\n").encode() + body)

    # -- request handling ------------------------------------------------------

    def _handle_request(self, request_line: str, h: dict[str, str]) -> None:
        parts = request_line.split()
        cseq = h.get("cseq")
        if len(parts) != 3 or not parts[2].startswith("RTSP/"):
            self._respond(400, cseq)
            return
        method, url, _ = parts
        if method == "OPTIONS":
            self._respond(200, cseq, {"Public": PUBLIC_METHODS})
            return
        if method in ("GET_PARAMETER", "SET_PARAMETER"):
            self._respond(200, cseq, self._session_header(h))
            return
        if method in ("ANNOUNCE", "RECORD"):
            self._respond(405, cseq, {"Allow": PUBLIC_METHODS})
            return
        if not self.server.matches(url):
            self._respond(404, cseq)
            return
        handler = {
            "DESCRIBE": self._describe, "SETUP": self._setup, "PLAY": self._play,
            "PAUSE": self._pause, "TEARDOWN": self._teardown,
        }.get(method)
        if handler is None:
            self._respond(501, cseq, {"Public": PUBLIC_METHODS})
            return
        handler(url, cseq, h)

    def _session_header(self, h: dict[str, str]) -> dict[str, str]:
        sid = h.get("session", "").split(";")[0].strip()
        return {"Session": f"{sid};timeout={SESSION_TIMEOUT_S}"} if sid else {}

    def _find_session(self, h: dict[str, str]) -> _Session | None:
        sid = h.get("session", "").split(";")[0].strip()
        return self.sessions.get(sid)

    def _describe(self, url: str, cseq, h) -> None:
        local = self.sock.getsockname()[0]
        sdp = (
            "v=0\r\n"
            f"o=- {self.server.sdp_id} 1 IN IP4 {local}\r\n"
            f"s={self.server.session_name}\r\n"
            "i=MPEG-TS: H.264 + MISB ST 0601 KLV (ST 1402)\r\n"
            "c=IN IP4 0.0.0.0\r\n"
            "t=0 0\r\n"
            "a=tool:dronesim\r\n"
            "a=type:broadcast\r\n"
            "a=control:*\r\n"
            "a=range:npt=0-\r\n"
            f"m=video 0 RTP/AVP {RTP_PAYLOAD_MP2T}\r\n"
            f"a=rtpmap:{RTP_PAYLOAD_MP2T} MP2T/90000\r\n"
            "a=control:trackID=0\r\n"
        ).encode()
        base = url.split("?")[0].rstrip("/") + "/"
        self._respond(200, cseq, {"Content-Base": base, "Content-Type": "application/sdp"}, sdp)

    def _setup(self, url: str, cseq, h) -> None:
        existing = self._find_session(h)
        if existing is not None:
            self._respond(459, cseq)  # only one track
            return
        for option in h.get("transport", "").split(","):
            params = [p.strip() for p in option.split(";")]
            proto = params[0].upper() if params else ""
            kv = dict(p.split("=", 1) for p in params[1:] if "=" in p)
            flags = {p.lower() for p in params[1:] if "=" not in p}
            if "multicast" in flags:
                continue
            if proto == "RTP/AVP/TCP" and "interleaved" in kv:
                channel = int(kv["interleaved"].split("-")[0])
                session = _Session(self, transport="tcp", channel=channel, max_queue=self.server.max_queue)
                reply = f"RTP/AVP/TCP;unicast;interleaved={channel}-{channel + 1};ssrc={session.ssrc:08X}"
                break
            if proto in ("RTP/AVP", "RTP/AVP/UDP") and "client_port" in kv:
                ports = kv["client_port"].split("-")
                rtp_port = int(ports[0])
                socks = self._udp_pair()
                session = _Session(self, transport="udp", udp_dest=(self.peer, rtp_port), udp_socks=socks,
                                   max_queue=self.server.max_queue)
                sp = socks[0].getsockname()[1]
                reply = (f"RTP/AVP;unicast;client_port={rtp_port}-{int(ports[-1]) if len(ports) > 1 else rtp_port + 1};"
                         f"server_port={sp}-{sp + 1};ssrc={session.ssrc:08X}")
                break
        else:
            self._respond(461, cseq)
            return
        self.sessions[session.id] = session
        self.server._add(session)
        self._respond(200, cseq, {"Transport": reply, "Session": f"{session.id};timeout={SESSION_TIMEOUT_S}"})

    def _udp_pair(self) -> tuple[socket.socket, socket.socket]:
        family = self.sock.family
        for _ in range(50):
            rtp = socket.socket(family, socket.SOCK_DGRAM)
            rtp.bind(("", 0))
            port = rtp.getsockname()[1]
            if port % 2 == 0:
                rtcp = socket.socket(family, socket.SOCK_DGRAM)
                try:
                    rtcp.bind(("", port + 1))
                    return rtp, rtcp
                except OSError:
                    rtcp.close()
            rtp.close()
        raise OSError("no free UDP port pair for RTP/RTCP")

    def _play(self, url: str, cseq, h) -> None:
        session = self._find_session(h)
        if session is None:
            self._respond(454, cseq)
            return
        rtp_time = self.server.rtp_time()
        session.play()
        track = url.split("?")[0].rstrip("/")
        if not track.endswith("trackID=0"):
            track += "/trackID=0"
        self._respond(200, cseq, {
            "Session": f"{session.id};timeout={SESSION_TIMEOUT_S}",
            "Range": "npt=0.000-",
            "RTP-Info": f"url={track};seq={session.seq};rtptime={rtp_time}",
        })
        self.server.log(f"RTSP: Client {self.peer} spielt ab ({session.transport.upper()})")

    def _pause(self, url: str, cseq, h) -> None:
        session = self._find_session(h)
        if session is None:
            self._respond(454, cseq)
            return
        session.playing = False
        self._respond(200, cseq, {"Session": f"{session.id};timeout={SESSION_TIMEOUT_S}"})

    def _teardown(self, url: str, cseq, h) -> None:
        session = self._find_session(h)
        if session is not None:
            session.stop()
            self.server._remove(session)
            del self.sessions[session.id]
            self.server.log(f"RTSP: Client {self.peer} getrennt")
        self._respond(200, cseq)


class RtspServer:
    """Serve a live MPEG-TS byte stream to RTSP clients."""

    def __init__(self, host: str = "0.0.0.0", port: int = 554, path: str = "/drone", *,
                 session_name: str = "DroneSim", max_queue: int = 4096,
                 log: Callable[[str], None] | None = None) -> None:
        self.host = host
        self.port = port
        self.path = "/" + path.strip("/") if path.strip("/") else ""
        self.session_name = session_name
        self.max_queue = max_queue
        self.log = log or _default_log
        self.sdp_id = random.getrandbits(32)
        self._sessions: list[_Session] = []
        self._conns: list[_Connection] = []
        self._lock = threading.Lock()
        self._pat = b""
        self._pmt = b""
        self._rtp_offset = random.getrandbits(32)
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle -------------------------------------------------------------

    def start(self) -> None:
        info = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)[0]
        sock = socket.socket(info[0], socket.SOCK_STREAM)
        if sys.platform == "win32":
            # On Windows SO_REUSEADDR would let another program bind the same port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(info[4])
        except OSError as exc:
            sock.close()
            raise OSError(self._bind_error_hint(exc)) from None
        sock.listen(16)
        self.port = sock.getsockname()[1]
        self._sock = sock
        self._thread = threading.Thread(target=self._accept_loop, name="rtsp-accept", daemon=True)
        self._thread.start()

    def _bind_error_hint(self, exc: OSError) -> str:
        import errno

        msg = f"RTSP-Server kann {self.host}:{self.port} nicht öffnen ({exc.strerror})."
        if exc.errno == errno.EACCES and self.port < 1024:
            return (msg + f" Ports unter 1024 brauchen unter Linux besondere Rechte. Möglichkeiten: "
                    f"(1) einmalig 'sudo setcap cap_net_bind_service=+ep \"$(readlink -f \"$(which python3)\")\"' "
                    "(bzw. den Python-Interpreter der venv), "
                    f"(2) 'sudo sysctl net.ipv4.ip_unprivileged_port_start={self.port}', "
                    f"(3) Port weiterleiten, z. B. Docker '-p {self.port}:8554', oder "
                    "(4) einen anderen Port verwenden, z. B. rtsp://0.0.0.0:8554/drone.")
        if exc.errno == errno.EADDRINUSE:
            return msg + " Der Port ist bereits belegt (läuft schon ein RTSP-Server/eine Kamera-Software?)."
        if exc.errno == errno.EADDRNOTAVAIL:
            return (msg + " rtsp:// startet einen eingebauten Server: Die Adresse muss zu diesem Rechner gehören, "
                    "z. B. rtsp://0.0.0.0:554/drone (alle Netzwerkschnittstellen).")
        return msg

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        with self._lock:
            conns = list(self._conns)
            self._conns.clear()
        for c in conns:
            c.close()

    def _accept_loop(self) -> None:
        while self._sock is not None:
            try:
                conn, addr = self._sock.accept()
            except OSError:
                break
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c = _Connection(self, conn, addr)
            with self._lock:
                self._conns = [x for x in self._conns if x.is_alive()] + [c]
            c.start()

    # -- sessions --------------------------------------------------------------

    def _add(self, s: _Session) -> None:
        with self._lock:
            self._sessions.append(s)

    def _remove(self, s: _Session) -> None:
        with self._lock:
            if s in self._sessions:
                self._sessions.remove(s)

    @property
    def clients(self) -> int:
        with self._lock:
            return sum(1 for s in self._sessions if s.playing)

    def matches(self, url: str) -> bool:
        if url == "*":
            return True
        path = urlsplit(url).path.rstrip("/")
        if path.endswith("/trackID=0"):
            path = path[: -len("/trackID=0")]
        return not self.path or path == self.path

    def rtp_time(self) -> int:
        return (int(time.monotonic() * 90_000) + self._rtp_offset) & 0xFFFFFFFF

    def url(self, host: str | None = None) -> str:
        if host is None:
            host = "127.0.0.1" if self.host in ("0.0.0.0", "", "::") else self.host
        port = "" if self.port == 554 else f":{self.port}"  # 554 is the RTSP default port
        return f"rtsp://{host}{port}{self.path}"

    # -- data ------------------------------------------------------------------

    def broadcast(self, data: bytes) -> None:
        """Feed transport stream bytes (whole 188-byte packets).

        A client that just pressed PLAY gets the latest PAT and PMT followed by the
        stream from the next video key frame (random_access_indicator), so its
        decoder starts cleanly without waiting for tables or decoding garbage.
        """
        keyframe_at = None
        for off in range(0, len(data) - TS_PACKET_SIZE + 1, TS_PACKET_SIZE):
            b1 = data[off + 1]
            if not b1 & 0x40:  # payload_unit_start_indicator
                continue
            pid = ((b1 & 0x1F) << 8) | data[off + 2]
            if pid == 0:
                self._pat = data[off : off + TS_PACKET_SIZE]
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
                    self._pmt = data[off : off + TS_PACKET_SIZE]

        rtp_time = self.rtp_time()
        with self._lock:
            sessions = [s for s in self._sessions if s.playing]
        for s in sessions:
            if s.synced:
                s.feed(data, rtp_time)
            elif keyframe_at is not None and self._pat and self._pmt:
                s.synced = True
                s.feed(self._pat + self._pmt + data[keyframe_at:], rtp_time)
