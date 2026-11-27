"""WGS84 helpers and a local NED (north, east, down) tangent-plane frame."""

from __future__ import annotations

import math

import numpy as np

WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)


def geodetic_to_ecef(lat_deg: float, lon_deg: float, h: float) -> np.ndarray:
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    sin_lat = math.sin(lat)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
    return np.array(
        [
            (n + h) * math.cos(lat) * math.cos(lon),
            (n + h) * math.cos(lat) * math.sin(lon),
            (n * (1.0 - WGS84_E2) + h) * sin_lat,
        ]
    )


def ecef_to_geodetic(xyz: np.ndarray) -> tuple[float, float, float]:
    x, y, z = (float(v) for v in xyz)
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1.0 - WGS84_E2))
    h = 0.0
    for _ in range(8):
        sin_lat = math.sin(lat)
        n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
        h = p / math.cos(lat) - n
        lat = math.atan2(z, p * (1.0 - WGS84_E2 * n / (n + h)))
    return math.degrees(lat), math.degrees(lon), h


class LocalFrame:
    """Local tangent plane at a geodetic origin, using NED axes in metres.

    ``d = 0`` is the origin height (the ground level of the simulation).
    """

    def __init__(self, lat_deg: float, lon_deg: float, height: float = 0.0) -> None:
        self.lat = lat_deg
        self.lon = lon_deg
        self.height = height
        self._origin = geodetic_to_ecef(lat_deg, lon_deg, height)
        lat = math.radians(lat_deg)
        lon = math.radians(lon_deg)
        sl, cl = math.sin(lat), math.cos(lat)
        so, co = math.sin(lon), math.cos(lon)
        north = np.array([-sl * co, -sl * so, cl])
        east = np.array([-so, co, 0.0])
        down = -np.array([cl * co, cl * so, sl])
        self._ned_to_ecef = np.column_stack([north, east, down])

    def to_geodetic(self, ned) -> tuple[float, float, float]:
        """NED metres -> (lat deg, lon deg, height)."""
        ecef = self._origin + self._ned_to_ecef @ np.asarray(ned, dtype=float)
        return ecef_to_geodetic(ecef)

    def from_geodetic(self, lat_deg: float, lon_deg: float, height: float | None = None) -> np.ndarray:
        """(lat, lon, height) -> NED metres. ``height`` defaults to the origin height."""
        h = self.height if height is None else height
        delta = geodetic_to_ecef(lat_deg, lon_deg, h) - self._origin
        return self._ned_to_ecef.T @ delta
