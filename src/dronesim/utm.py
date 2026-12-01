"""Transverse Mercator / UTM on the GRS80 ellipsoid (ETRS89), vectorised with numpy.

Uses the Krüger series to third order in the third flattening ``n`` (Karney 2011),
accurate to well below a millimetre within a UTM zone. Coordinates of the
German state survey (e.g. EPSG:25832 = ETRS89 / UTM zone 32N) use this.
"""

from __future__ import annotations

import numpy as np

GRS80_A = 6378137.0
GRS80_F = 1.0 / 298.257222101
K0 = 0.9996
FALSE_EASTING = 500_000.0

_n = GRS80_F / (2.0 - GRS80_F)
_A = GRS80_A / (1.0 + _n) * (1.0 + _n**2 / 4.0 + _n**4 / 64.0)
_ALPHA = (
    _n / 2.0 - 2.0 * _n**2 / 3.0 + 5.0 * _n**3 / 16.0,
    13.0 * _n**2 / 48.0 - 3.0 * _n**3 / 5.0,
    61.0 * _n**3 / 240.0,
)
_BETA = (
    _n / 2.0 - 2.0 * _n**2 / 3.0 + 37.0 * _n**3 / 96.0,
    _n**2 / 48.0 + _n**3 / 15.0,
    17.0 * _n**3 / 480.0,
)
_DELTA = (
    2.0 * _n - 2.0 * _n**2 / 3.0 - 2.0 * _n**3,
    7.0 * _n**2 / 3.0 - 8.0 * _n**3 / 5.0,
    56.0 * _n**3 / 15.0,
)
_C = 2.0 * np.sqrt(_n) / (1.0 + _n)


def central_meridian(zone: int) -> float:
    return zone * 6.0 - 183.0


def geodetic_to_utm(lat_deg, lon_deg, zone: int = 32):
    """(lat, lon) in degrees -> (easting, northing) in metres (northern hemisphere)."""
    phi = np.radians(np.asarray(lat_deg, dtype=float))
    lam = np.radians(np.asarray(lon_deg, dtype=float) - central_meridian(zone))
    sin_phi = np.sin(phi)
    t = np.sinh(np.arctanh(sin_phi) - _C * np.arctanh(_C * sin_phi))
    xi_p = np.arctan2(t, np.cos(lam))
    eta_p = np.arctanh(np.sin(lam) / np.sqrt(1.0 + t * t))
    xi, eta = xi_p.copy(), eta_p.copy()
    for j, a in enumerate(_ALPHA, start=1):
        xi = xi + a * np.sin(2 * j * xi_p) * np.cosh(2 * j * eta_p)
        eta = eta + a * np.cos(2 * j * xi_p) * np.sinh(2 * j * eta_p)
    return FALSE_EASTING + K0 * _A * eta, K0 * _A * xi


def utm_to_geodetic(easting, northing, zone: int = 32):
    """(easting, northing) in metres -> (lat, lon) in degrees (northern hemisphere)."""
    xi = np.asarray(northing, dtype=float) / (K0 * _A)
    eta = (np.asarray(easting, dtype=float) - FALSE_EASTING) / (K0 * _A)
    xi_p, eta_p = xi.copy(), eta.copy()
    for j, b in enumerate(_BETA, start=1):
        xi_p = xi_p - b * np.sin(2 * j * xi) * np.cosh(2 * j * eta)
        eta_p = eta_p - b * np.cos(2 * j * xi) * np.sinh(2 * j * eta)
    chi = np.arcsin(np.sin(xi_p) / np.cosh(eta_p))
    phi = chi.copy()
    for j, d in enumerate(_DELTA, start=1):
        phi = phi + d * np.sin(2 * j * chi)
    lam = np.arctan2(np.sinh(eta_p), np.cos(xi_p))
    return np.degrees(phi), np.degrees(lam) + central_meridian(zone)
