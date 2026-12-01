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


# ---------------------------------------------------------------------------
# Vectorised helpers (arrays of points)
# ---------------------------------------------------------------------------


def geodetic_to_ecef_array(lat_deg, lon_deg, h) -> np.ndarray:
    lat = np.radians(np.asarray(lat_deg, dtype=float))
    lon = np.radians(np.asarray(lon_deg, dtype=float))
    h = np.asarray(h, dtype=float)
    sin_lat = np.sin(lat)
    n = WGS84_A / np.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
    return np.stack(
        [
            (n + h) * np.cos(lat) * np.cos(lon),
            (n + h) * np.cos(lat) * np.sin(lon),
            (n * (1.0 - WGS84_E2) + h) * sin_lat,
        ],
        axis=-1,
    )


def ecef_to_geodetic_array(xyz: np.ndarray):
    xyz = np.asarray(xyz, dtype=float)
    x, y, z = xyz[..., 0], xyz[..., 1], xyz[..., 2]
    lon = np.arctan2(y, x)
    p = np.hypot(x, y)
    lat = np.arctan2(z, p * (1.0 - WGS84_E2))
    h = np.zeros_like(p)
    for _ in range(6):
        sin_lat = np.sin(lat)
        n = WGS84_A / np.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
        h = p / np.cos(lat) - n
        lat = np.arctan2(z, p * (1.0 - WGS84_E2 * n / (n + h)))
    return np.degrees(lat), np.degrees(lon), h


def local_to_geodetic_array(frame: LocalFrame, ned: np.ndarray):
    """(..., 3) NED metres -> (lat, lon, h) arrays."""
    ecef = frame._origin + np.asarray(ned, dtype=float) @ frame._ned_to_ecef.T
    return ecef_to_geodetic_array(ecef)


def geodetic_to_local_array(frame: LocalFrame, lat_deg, lon_deg, h=None) -> np.ndarray:
    """lat/lon(/h) arrays -> (..., 3) NED metres (h defaults to the origin height)."""
    if h is None:
        h = np.full(np.shape(lat_deg), frame.height)
    delta = geodetic_to_ecef_array(lat_deg, lon_deg, h) - frame._origin
    return delta @ frame._ned_to_ecef
