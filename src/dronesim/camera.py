"""Pinhole camera model, view frustum ("Sichtkegel") and ground footprint.

Camera frame: x = boresight (forward), y = image right, z = image down.
Image corner order follows MISB ST 0601 corner points 1..4:
upper left, upper right, lower right, lower left.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

CORNER_NAMES = ("top_left", "top_right", "bottom_right", "bottom_left")
_CORNER_SIGNS = np.array([[-1.0, -1.0], [1.0, -1.0], [1.0, 1.0], [-1.0, 1.0]])


@dataclass(frozen=True)
class CameraModel:
    width: int
    height: int
    hfov_deg: float

    @property
    def tan_half_h(self) -> float:
        return math.tan(math.radians(self.hfov_deg) / 2.0)

    @property
    def tan_half_v(self) -> float:
        return self.tan_half_h * self.height / self.width

    @property
    def vfov_deg(self) -> float:
        return math.degrees(2.0 * math.atan(self.tan_half_v))

    @property
    def focal_length_px(self) -> float:
        return (self.width / 2.0) / self.tan_half_h

    def pixel_ray(self, u: float, v: float) -> np.ndarray:
        """Camera-frame ray through pixel coordinates (u right, v down, origin top-left)."""
        f = self.focal_length_px
        return np.array([1.0, (u - self.width / 2.0) / f, (v - self.height / 2.0) / f])

    def corner_rays(self) -> np.ndarray:
        """4x3 camera-frame rays through the outer image corners (UL, UR, LR, LL)."""
        rays = np.ones((4, 3))
        rays[:, 1] = _CORNER_SIGNS[:, 0] * self.tan_half_h
        rays[:, 2] = _CORNER_SIGNS[:, 1] * self.tan_half_v
        return rays


def intersect_ground(origin_ned: np.ndarray, direction_ned: np.ndarray,
                     ground_down: float = 0.0, max_range: float = 50_000.0) -> np.ndarray | None:
    """Intersect a ray with the horizontal plane ``d = ground_down``.

    Returns the NED hit point, or ``None`` if the ray points at or above the
    horizon or the hit is farther than ``max_range``.
    """
    d = np.asarray(direction_ned, dtype=float)
    height = ground_down - float(origin_ned[2])  # > 0 when above ground
    if height <= 0.0 or d[2] <= 1e-9:
        return None
    s = height / d[2]
    if s * np.linalg.norm(d) > max_range:
        return None
    return np.asarray(origin_ned, dtype=float) + s * d


def project_to_image(camera: CameraModel, r_cam_to_ned: np.ndarray, origin_ned: np.ndarray,
                     point_ned: np.ndarray) -> tuple[float, float] | None:
    """Project a world point into pixel coordinates, ``None`` if behind the camera."""
    v = r_cam_to_ned.T @ (np.asarray(point_ned, dtype=float) - origin_ned)
    if v[0] <= 1e-9:
        return None
    f = camera.focal_length_px
    return camera.width / 2.0 + f * v[1] / v[0], camera.height / 2.0 + f * v[2] / v[0]
