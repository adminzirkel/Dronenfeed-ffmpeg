"""Cursor on Target (CoT) output: drone position, sensor direction, view polygon and sensor point of
interest as CoT XML events (version 2.0) over UDP or TCP.

Events per update (``rate_hz``):

* the drone itself (``type``, default ``a-f-A-M-F-Q``) with ``<track>`` (course/speed) and
  ``<sensor>`` (azimuth, elevation, roll, horizontal/vertical field of view, range),
* optionally the view polygon on the ground as a drawing (``u-d-f``): either the image footprint
  (four corners) or the "view cone" seen from above (drone position plus the corners),
* optionally the sensor point of interest (``b-m-p-s-p-i``) at the image centre.

Unknown accuracies are sent as ``9999999.0`` (CoT convention for "unknown"). Heights: CoT expects
height above the WGS84 ellipsoid (HAE); the source delivers height above mean sea level, so
``geoid_undulation_m`` (geoid height N, HAE = MSL + N) has to be set for the area of operation.
"""

from __future__ import annotations

import collections
import math
import socket
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any

from ..outputs import _udp_socket, parse_host_port
from .base import STATE_READY, STATE_RUNNING, ModuleContext, OutputModule, display_host, tcp_listener

UNKNOWN = "9999999.0"
VIEW_POLYGONS = ("footprint", "cone", "off")
TRANSPORTS = ("udp", "tcp", "tcp_listen")


def cot_time(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _f(value: float, digits: int) -> str:
    return f"{value:.{digits}f}"


def _event(uid: str, type_: str, now: datetime, stale_s: float, lat: float, lon: float, hae: float | None,
           how: str = "m-g") -> tuple[ET.Element, ET.Element]:
    ev = ET.Element("event", {
        "version": "2.0", "uid": uid, "type": type_, "how": how, "time": cot_time(now), "start": cot_time(now),
        "stale": cot_time(now + timedelta(seconds=stale_s)),
    })
    ET.SubElement(ev, "point", {
        "lat": _f(lat, 7), "lon": _f(lon, 7), "hae": UNKNOWN if hae is None else _f(hae, 1),
        "ce": UNKNOWN, "le": UNKNOWN,
    })
    return ev, ET.SubElement(ev, "detail")


def _xml(ev: ET.Element) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + ET.tostring(ev, encoding="utf-8",
                                                                                   xml_declaration=False)


def convex_hull(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Convex hull of (lat, lon) points (small areas: lon scaled by cos(lat)), counter-clockwise."""
    if len(points) < 3:
        return list(points)
    k = math.cos(math.radians(sum(p[0] for p in points) / len(points)))
    pts = sorted(set(points), key=lambda p: (p[1] * k, p[0]))

    def cross(o, a, b):
        return (a[1] - o[1]) * k * (b[0] - o[0]) - (a[0] - o[0]) * (b[1] - o[1]) * k

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def build_cot_events(state, options: dict[str, Any], now: datetime | None = None,
                     source: str = "Simulator") -> list[bytes]:
    """CoT XML documents for one telemetry sample (``FrameState``)."""
    now = now or datetime.now(timezone.utc)
    uid = str(options["uid"])
    callsign = str(options["callsign"])
    stale = float(options["stale_s"])
    n = float(options["geoid_undulation_m"])
    p = state.platform
    out = []

    ev, detail = _event(uid, str(options["type"]), now, stale, p.latitude, p.longitude, p.altitude_msl + n)
    ET.SubElement(detail, "contact", {"callsign": callsign})
    vn, ve = float(state.velocity_ned[0]), float(state.velocity_ned[1])
    speed = math.hypot(vn, ve)
    course = math.degrees(math.atan2(ve, vn)) % 360.0 if speed >= 0.2 else state.heading % 360.0
    ET.SubElement(detail, "track", {"course": _f(course, 1), "speed": _f(speed, 1)})
    sensor = {
        "azimuth": _f(state.camera_azimuth % 360.0, 1), "elevation": _f(state.camera_elevation, 1),
        "roll": _f(state.camera_roll, 1), "fov": _f(state.hfov, 2), "vfov": _f(state.vfov, 2),
        "model": "EO",
    }
    if state.slant_range is not None:
        sensor["range"] = _f(state.slant_range, 0)
    ET.SubElement(detail, "sensor", sensor)
    video = str(options.get("video_url", "")).strip()
    if video:
        ET.SubElement(detail, "__video", {"url": video})
    ET.SubElement(detail, "remarks").text = (
        f"dronebridge, Quelle: {source}. Höhe {p.altitude_msl:.1f} m MSL, {state.altitude_agl:.1f} m über Grund, "
        f"Kurs (Nase) {state.heading % 360.0:.1f}°.")
    out.append(_xml(ev))

    corners = [c for c in state.corners if c is not None]
    mode = str(options["view_polygon"])
    if mode != "off" and len(corners) == 4:
        ring = [(c.latitude, c.longitude) for c in corners]
        if mode == "cone":
            ring = convex_hull(ring + [(p.latitude, p.longitude)])
        center = state.frame_center or corners[0]
        ev, detail = _event(f"{uid}-sichtfeld", "u-d-f", now, stale, center.latitude, center.longitude, None)
        ET.SubElement(detail, "contact", {"callsign": f"{callsign} Sichtfeld"})
        for lat, lon in ring + ring[:1]:  # closed ring
            ET.SubElement(detail, "link", {"point": f"{_f(lat, 7)},{_f(lon, 7)}"})
        ET.SubElement(detail, "strokeColor", {"value": str(_argb(0xFF, 0xFF, 0xA0, 0x00))})
        ET.SubElement(detail, "strokeWeight", {"value": "2.0"})
        ET.SubElement(detail, "fillColor", {"value": str(_argb(0x40, 0xFF, 0xA0, 0x00))})
        ET.SubElement(detail, "labels_on", {"value": "false"})
        ET.SubElement(detail, "remarks").text = (
            "Bildausschnitt am Boden (Bildecken)" if mode == "footprint" else "Sichtkegel von oben (Drohne + Bildecken)")
        out.append(_xml(ev))

    if options["spi"] and state.frame_center is not None:
        c = state.frame_center
        ev, detail = _event(f"{uid}-spi", "b-m-p-s-p-i", now, stale, c.latitude, c.longitude, c.altitude_msl + n)
        ET.SubElement(detail, "contact", {"callsign": f"{callsign} Bildmitte"})
        ET.SubElement(detail, "link", {"uid": uid, "relation": "p-p", "type": str(options["type"])})
        ET.SubElement(detail, "precisionlocation", {"geopointsrc": "Calc", "altsrc": "Calc"})
        out.append(_xml(ev))
    return out


def _argb(a: int, r: int, g: int, b: int) -> int:
    """ARGB colour as signed 32-bit integer (ATAK/WinTAK convention)."""
    v = (a << 24) | (r << 16) | (g << 8) | b
    return v - (1 << 32) if v & 0x80000000 else v


class _TcpClient:
    """Keeps a TCP connection to ``host:port`` and sends messages; never blocks the caller."""

    def __init__(self, host: str, port: int, log) -> None:
        self.host, self.port, self.log = host, port, log
        self.connected = False
        self.last_error = ""
        self._queue: collections.deque[bytes] = collections.deque(maxlen=100)
        self._cond = threading.Condition()
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="cot-tcp", daemon=True)
        self._thread.start()

    def send(self, data: bytes) -> None:
        with self._cond:
            self._queue.append(data)
            self._cond.notify()

    def close(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop:
            try:
                sock = socket.create_connection((self.host, self.port), timeout=3.0)
            except OSError as exc:
                self.last_error = exc.strerror or str(exc)
                with self._cond:
                    self._queue.clear()  # stale positions are useless
                    self._cond.wait(2.0)
                continue
            self.connected, self.last_error = True, ""
            self.log(f"CoT: verbunden mit {self.host}:{self.port}")
            try:
                while not self._stop:
                    with self._cond:
                        while not self._queue and not self._stop:
                            self._cond.wait(0.5)
                        if self._stop:
                            break
                        data = self._queue.popleft()
                    sock.sendall(data)
            except OSError as exc:
                self.last_error = exc.strerror or str(exc)
                self.log(f"CoT: Verbindung zu {self.host}:{self.port} getrennt ({self.last_error})")
            finally:
                self.connected = False
                sock.close()


class _TcpServer:
    """Accepts CoT clients and sends every message to all of them."""

    def __init__(self, host: str, port: int, log) -> None:
        self.log = log
        self._sock = tcp_listener(host, port)
        self._clients: list[socket.socket] = []
        self._lock = threading.Lock()
        threading.Thread(target=self._accept, name="cot-accept", daemon=True).start()

    @property
    def clients(self) -> int:
        with self._lock:
            return len(self._clients)

    def _accept(self) -> None:
        while True:
            try:
                conn, addr = self._sock.accept()
            except OSError:
                return
            conn.settimeout(2.0)
            self.log(f"CoT: Client {addr[0]} verbunden")
            with self._lock:
                self._clients.append(conn)

    def send(self, data: bytes) -> None:
        with self._lock:
            clients = list(self._clients)
        for c in clients:
            try:
                c.sendall(data)
            except OSError:
                with self._lock:
                    if c in self._clients:
                        self._clients.remove(c)
                c.close()
                self.log("CoT: Client getrennt")

    def close(self) -> None:
        from ..rtsp import close_listener

        close_listener(self._sock)
        with self._lock:
            for c in self._clients:
                c.close()
            self._clients.clear()


class CotModule(OutputModule):
    """Cursor on Target XML: position of the drone, sensor direction, optionally view polygon and SPI."""

    name = "cot"
    title = "Cursor on Target (CoT-XML)"
    carries = "Position (CoT)"
    DEFAULTS = {
        "enabled": False, "transport": "udp", "target": "127.0.0.1:6969", "port": 8087, "rate_hz": 1.0,
        "uid": "dronebridge-uav-1", "callsign": "DROHNE-1", "type": "a-f-A-M-F-Q", "stale_s": 10.0,
        "view_polygon": "footprint", "spi": True, "geoid_undulation_m": 0.0, "video_url": "",
    }
    wants_samples = True

    def __init__(self, options, ctx: ModuleContext) -> None:
        super().__init__(options, ctx)
        self._udp = None
        self._addr = None
        self._tcp: _TcpClient | None = None
        self._server: _TcpServer | None = None
        self._next = 0.0
        self.sent = 0

    def start(self) -> None:
        transport = self.options["transport"]
        if transport not in TRANSPORTS:
            raise ValueError(f"unbekannter CoT-Transport {transport!r} (erlaubt: {', '.join(TRANSPORTS)})")
        if self.options["view_polygon"] not in VIEW_POLYGONS:
            raise ValueError(f"view_polygon muss {', '.join(VIEW_POLYGONS)} sein")
        if float(self.options["rate_hz"]) <= 0:
            raise ValueError("rate_hz muss größer als 0 sein")
        if transport == "udp":
            self._udp, self._addr = _udp_socket(*parse_host_port(str(self.options["target"])))
            self.state = STATE_RUNNING
        elif transport == "tcp":
            self._tcp = _TcpClient(*parse_host_port(str(self.options["target"])), log=self.ctx.log)
            self.state, self.detail = STATE_READY, "verbindet"
        else:
            self._server = _TcpServer(self.ctx.bind, int(self.options["port"]), log=self.ctx.log)
            self.state, self.detail = STATE_READY, "wartet auf Gegenstelle"

    def send_sample(self, state, klv: bytes) -> None:
        now = time.monotonic()
        if now < self._next:
            return
        self._next = now + 1.0 / float(self.options["rate_hz"])
        for doc in build_cot_events(state, self.options):
            if self._udp is not None:
                try:
                    self._udp.sendto(doc, self._addr)
                except OSError as exc:
                    self.detail = f"Sendefehler: {exc.strerror or exc}"
            elif self._tcp is not None:
                self._tcp.send(doc)
            else:
                self._server.send(doc)
        self.sent += 1
        if self._tcp is not None:
            self.state = STATE_RUNNING if self._tcp.connected else STATE_READY
            self.detail = "" if self._tcp.connected else (
                f"keine Verbindung ({self._tcp.last_error})" if self._tcp.last_error else "verbindet")
        elif self._server is not None:
            n = self._server.clients
            self.state = STATE_RUNNING if n else STATE_READY
            self.detail = "" if n else "wartet auf Gegenstelle"

    def stop(self) -> None:
        if self._udp is not None:
            self._udp.close()
            self._udp = None
        if self._tcp is not None:
            self._tcp.close()
            self._tcp = None
        if self._server is not None:
            self._server.close()
            self._server = None
        super().stop()

    def addresses(self) -> list[str]:
        transport = self.options["transport"]
        if transport == "tcp_listen":
            return [f"tcp://{display_host(self.ctx.bind)}:{int(self.options['port'])}"]
        host, port = parse_host_port(str(self.options["target"]))
        return [f"{transport}://{host}:{port}" + (" (sendet dorthin)" if transport == "tcp" else "")]

    def clients(self) -> int | None:
        return self._server.clients if self._server is not None else None
