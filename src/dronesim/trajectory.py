"""Closed (looping) flight paths in local NED metres.

Every path maps a loop phase in [0, 1) to a position. Position, velocity
and acceleration are periodic, so the feed loops seamlessly.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod

import numpy as np


class Path(ABC):
    @abstractmethod
    def position(self, phase: float) -> np.ndarray:
        """NED position (metres, d = -height above ground) at loop phase [0, 1)."""

    def polyline(self, samples: int = 400) -> np.ndarray:
        return np.array([self.position(i / samples) for i in range(samples)])

    def length(self, samples: int = 4000) -> float:
        pts = self.polyline(samples)
        return float(np.linalg.norm(np.diff(np.vstack([pts, pts[:1]]), axis=0), axis=1).sum())


class OrbitPath(Path):
    """Circle around ``center`` (north, east), clockwise seen from above by default."""

    def __init__(self, center_ne: tuple[float, float], radius: float, altitude_agl: float,
                 clockwise: bool = True, start_bearing_deg: float = 180.0) -> None:
        if radius <= 0:
            raise ValueError("radius must be > 0")
        self.center = (float(center_ne[0]), float(center_ne[1]))
        self.radius = float(radius)
        self.altitude = float(altitude_agl)
        self.direction = 1.0 if clockwise else -1.0
        self.start = math.radians(start_bearing_deg)

    def position(self, phase: float) -> np.ndarray:
        a = self.start + self.direction * 2.0 * math.pi * phase
        return np.array(
            [self.center[0] + self.radius * math.cos(a), self.center[1] + self.radius * math.sin(a), -self.altitude]
        )


class Figure8Path(Path):
    """Lemniscate of Gerono: ``width`` along the (rotated) east axis, ``height`` along north."""

    def __init__(self, center_ne: tuple[float, float], width: float, height: float,
                 altitude_agl: float, rotation_deg: float = 0.0) -> None:
        self.center = (float(center_ne[0]), float(center_ne[1]))
        self.width = float(width)
        self.height = float(height)
        self.altitude = float(altitude_agl)
        r = math.radians(rotation_deg)
        self._c, self._s = math.cos(r), math.sin(r)

    def position(self, phase: float) -> np.ndarray:
        t = 2.0 * math.pi * phase
        e = 0.5 * self.width * math.sin(t)
        n = self.height * math.sin(t) * math.cos(t)
        # rotate clockwise by rotation_deg (seen from above)
        nr = n * self._c - e * self._s
        er = n * self._s + e * self._c
        return np.array([self.center[0] + nr, self.center[1] + er, -self.altitude])


class WaypointPath(Path):
    """Closed centripetal Catmull-Rom spline through waypoints, flown at constant speed."""

    def __init__(self, waypoints_ned: np.ndarray, samples_per_segment: int = 200) -> None:
        pts = np.asarray(waypoints_ned, dtype=float)
        if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) < 3:
            raise ValueError("at least 3 waypoints (north, east, down) are required")
        if np.any(np.linalg.norm(pts - np.roll(pts, -1, axis=0), axis=1) < 1e-6):
            raise ValueError("consecutive waypoints must differ")
        self.waypoints = pts
        k = len(pts)
        u = np.linspace(0.0, 1.0, samples_per_segment, endpoint=False)
        segments = []
        for i in range(k):
            p0, p1, p2, p3 = pts[(i - 1) % k], pts[i], pts[(i + 1) % k], pts[(i + 2) % k]
            segments.append(self._catmull_rom(p0, p1, p2, p3, u))
        dense = np.vstack(segments + [pts[:1]])
        seglen = np.linalg.norm(np.diff(dense, axis=0), axis=1)
        self._s = np.concatenate([[0.0], np.cumsum(seglen)])
        self._dense = dense
        self._length = float(self._s[-1])

    @staticmethod
    def _catmull_rom(p0, p1, p2, p3, u, alpha: float = 0.5) -> np.ndarray:
        def tj(ti, pi, pj):
            return ti + max(float(np.linalg.norm(pj - pi)), 1e-6) ** alpha

        t0 = 0.0
        t1 = tj(t0, p0, p1)
        t2 = tj(t1, p1, p2)
        t3 = tj(t2, p2, p3)
        t = (t1 + (t2 - t1) * u)[:, None]
        a1 = (t1 - t) / (t1 - t0) * p0 + (t - t0) / (t1 - t0) * p1
        a2 = (t2 - t) / (t2 - t1) * p1 + (t - t1) / (t2 - t1) * p2
        a3 = (t3 - t) / (t3 - t2) * p2 + (t - t2) / (t3 - t2) * p3
        b1 = (t2 - t) / (t2 - t0) * a1 + (t - t0) / (t2 - t0) * a2
        b2 = (t3 - t) / (t3 - t1) * a2 + (t - t1) / (t3 - t1) * a3
        return (t2 - t) / (t2 - t1) * b1 + (t - t1) / (t2 - t1) * b2

    def length(self, samples: int = 0) -> float:
        return self._length

    def position(self, phase: float) -> np.ndarray:
        s = (phase % 1.0) * self._length
        return np.array([np.interp(s, self._s, self._dense[:, i]) for i in range(3)])


class Trajectory:
    """A path flown once per ``period_s``. Derivatives use central differences."""

    def __init__(self, path: Path, period_s: float, diff_step_s: float = 0.25) -> None:
        if period_s <= 0:
            raise ValueError("period must be > 0")
        self.path = path
        self.period_s = float(period_s)
        self.diff_step_s = float(diff_step_s)

    def kinematics(self, phase: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        h = self.diff_step_s / self.period_s
        p0 = self.path.position(phase % 1.0)
        pp = self.path.position((phase + h) % 1.0)
        pm = self.path.position((phase - h) % 1.0)
        dt = self.diff_step_s
        vel = (pp - pm) / (2.0 * dt)
        acc = (pp - 2.0 * p0 + pm) / (dt * dt)
        return p0, vel, acc
