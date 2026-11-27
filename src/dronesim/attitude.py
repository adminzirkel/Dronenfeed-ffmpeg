"""Rotation helpers in aerospace convention (NED world, body x fwd / y right / z down).

``R = Rz(yaw) @ Ry(pitch) @ Rx(roll)`` maps body vectors into the parent frame.
Angles are in degrees in the public API. Positive yaw is clockwise seen from
above (north towards east), positive pitch raises the nose, positive roll
lowers the right wing. MISB ST 0601 uses the same sequence for the
platform angles (heading, pitch, roll) and, relative to the platform, for
the sensor angles (azimuth, elevation, roll).
"""

from __future__ import annotations

import math

import numpy as np


def rot_x(deg: float) -> np.ndarray:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])


def rot_y(deg: float) -> np.ndarray:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


def rot_z(deg: float) -> np.ndarray:
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def euler_to_matrix(yaw: float, pitch: float, roll: float) -> np.ndarray:
    return rot_z(yaw) @ rot_y(pitch) @ rot_x(roll)


def matrix_to_euler(r: np.ndarray) -> tuple[float, float, float]:
    """Inverse of :func:`euler_to_matrix`. Yaw and roll are in [0, 360).

    At pitch = +/-90 deg yaw and roll are not separable; roll is set to 0.
    """
    sp = -float(r[2, 0])
    sp = max(-1.0, min(1.0, sp))
    pitch = math.degrees(math.asin(sp))
    if math.hypot(r[0, 0], r[1, 0]) < 1e-9:
        yaw = math.degrees(math.atan2(-r[0, 1], r[1, 1]))
        roll = 0.0
    else:
        yaw = math.degrees(math.atan2(r[1, 0], r[0, 0]))
        roll = math.degrees(math.atan2(r[2, 1], r[2, 2]))
    return wrap360(yaw), pitch, wrap360(roll)


def wrap360(deg: float) -> float:
    """Wrap an angle to [0, 360) (also for tiny negative values)."""
    r = deg % 360.0
    return 0.0 if r >= 360.0 else r


def wrap180(deg: float) -> float:
    """Wrap an angle to [-180, 180)."""
    return (deg + 180.0) % 360.0 - 180.0


def direction_to_az_el(v: np.ndarray) -> tuple[float, float]:
    """NED direction vector -> (azimuth deg from north [0,360), elevation deg, + is up)."""
    n, e, d = (float(x) for x in v)
    az = wrap360(math.degrees(math.atan2(e, n)))
    el = math.degrees(math.atan2(-d, math.hypot(n, e)))
    return az, el
