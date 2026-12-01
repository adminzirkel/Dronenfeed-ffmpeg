"""Per-frame drone state: position, attitude, gimbal, view frustum and footprint."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import numpy as np

from .attitude import direction_to_az_el, euler_to_matrix, matrix_to_euler, rot_z, wrap180, wrap360
from .camera import CORNER_NAMES, CameraModel, intersect_ground
from .klv import UAS_LS_VERSION
from .scenario import Scenario
from .trajectory import Trajectory

GRAVITY = 9.80665


@dataclass
class GeoPoint:
    latitude: float
    longitude: float
    altitude_msl: float

    def as_dict(self) -> dict[str, float]:
        return {
            "latitude": round(self.latitude, 8),
            "longitude": round(self.longitude, 8),
            "altitude_msl_m": round(self.altitude_msl, 3),
        }


@dataclass
class FrameState:
    frame_index: int
    loop_index: int
    loop_frame: int
    frames_per_loop: int
    phase: float
    timestamp_us: int

    position_ned: np.ndarray
    velocity_ned: np.ndarray
    platform: GeoPoint
    altitude_agl: float
    ground_speed: float
    heading: float
    pitch: float
    roll: float

    sensor_rel_azimuth: float
    sensor_rel_elevation: float
    sensor_rel_roll: float
    camera_azimuth: float  # absolute look direction
    camera_elevation: float
    camera_roll: float
    camera: CameraModel
    r_cam_to_ned: np.ndarray

    corner_rays_ned: np.ndarray  # 4x3 unit vectors, UL, UR, LR, LL
    corners_ned: list[np.ndarray | None]
    corners: list[GeoPoint | None]
    frame_center_ned: np.ndarray | None
    frame_center: GeoPoint | None
    slant_range: float | None
    target_width: float | None

    mission_id: str = ""
    platform_designation: str = ""
    image_source_sensor: str = ""

    @property
    def hfov(self) -> float:
        return self.camera.hfov_deg

    @property
    def vfov(self) -> float:
        return self.camera.vfov_deg

    @property
    def timestamp_iso(self) -> str:
        dt = datetime.fromtimestamp(self.timestamp_us / 1e6, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{self.timestamp_us % 1_000_000:06d}Z"

    # -- exports -------------------------------------------------------------

    def to_st0601(self) -> dict[str, Any]:
        """Values for :func:`dronesim.klv.encode_uas_local_set`."""
        values: dict[str, Any] = {
            "precision_time_stamp": self.timestamp_us,
            "mission_id": self.mission_id or None,
            "platform_heading_angle": self.heading,
            "platform_pitch_angle": self.pitch,
            "platform_roll_angle": self.roll,
            "platform_designation": self.platform_designation or None,
            "image_source_sensor": self.image_source_sensor or None,
            "image_coordinate_system": "Geodetic WGS84",
            "sensor_latitude": self.platform.latitude,
            "sensor_longitude": self.platform.longitude,
            "sensor_true_altitude": self.platform.altitude_msl,
            "sensor_horizontal_fov": self.hfov,
            "sensor_vertical_fov": self.vfov,
            "sensor_relative_azimuth_angle": self.sensor_rel_azimuth,
            "sensor_relative_elevation_angle": self.sensor_rel_elevation,
            "sensor_relative_roll_angle": self.sensor_rel_roll,
            "platform_ground_speed": self.ground_speed,
            "uas_datalink_ls_version_number": UAS_LS_VERSION,
            "platform_pitch_angle_full": self.pitch,
            "platform_roll_angle_full": self.roll,
        }
        if self.frame_center is not None:
            values.update(
                slant_range=self.slant_range,
                target_width=self.target_width,
                frame_center_latitude=self.frame_center.latitude,
                frame_center_longitude=self.frame_center.longitude,
                frame_center_elevation=self.frame_center.altitude_msl,
            )
        if all(c is not None for c in self.corners):
            for i, c in enumerate(self.corners, start=1):
                values[f"corner_latitude_point_{i}_full"] = c.latitude
                values[f"corner_longitude_point_{i}_full"] = c.longitude
        return values

    def footprint_geojson(self) -> dict[str, Any] | None:
        if any(c is None for c in self.corners):
            return None
        ring = [[round(c.longitude, 8), round(c.latitude, 8)] for c in self.corners]
        ring.append(ring[0])
        return {"type": "Polygon", "coordinates": [ring]}

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly telemetry including the full view frustum."""
        r3 = lambda v: [round(float(x), 3) for x in v]  # noqa: E731
        r6 = lambda v: [round(float(x), 6) for x in v]  # noqa: E731
        return {
            "type": "dronesim.telemetry",
            "schema": 1,
            "frame": self.frame_index,
            "loop": self.loop_index,
            "loop_frame": self.loop_frame,
            "frames_per_loop": self.frames_per_loop,
            "phase": round(self.phase, 6),
            "timestamp_us": self.timestamp_us,
            "timestamp": self.timestamp_iso,
            "platform": {
                **self.platform.as_dict(),
                "altitude_agl_m": round(self.altitude_agl, 3),
                "heading_deg": round(self.heading, 4),
                "pitch_deg": round(self.pitch, 4),
                "roll_deg": round(self.roll, 4),
                "ground_speed_mps": round(self.ground_speed, 3),
                "velocity_ned_mps": r3(self.velocity_ned),
                "position_ned_m": r3(self.position_ned),
            },
            "sensor": {
                "relative_azimuth_deg": round(self.sensor_rel_azimuth, 4),
                "relative_elevation_deg": round(self.sensor_rel_elevation, 4),
                "relative_roll_deg": round(self.sensor_rel_roll, 4),
                "azimuth_deg": round(self.camera_azimuth, 4),
                "elevation_deg": round(self.camera_elevation, 4),
                "roll_deg": round(self.camera_roll, 4),
                "hfov_deg": round(self.hfov, 4),
                "vfov_deg": round(self.vfov, 4),
                "focal_length_px": round(self.camera.focal_length_px, 3),
                "image_width": self.camera.width,
                "image_height": self.camera.height,
            },
            "frustum": {
                "apex": self.platform.as_dict(),
                "boresight_ned": r6(self.r_cam_to_ned[:, 0]),
                "corner_order": list(CORNER_NAMES),
                "corner_rays_ned": [r6(v) for v in self.corner_rays_ned],
                "rotation_camera_to_ned": [r6(row) for row in self.r_cam_to_ned],
            },
            "footprint": {
                "frame_center": None if self.frame_center is None else self.frame_center.as_dict(),
                "slant_range_m": None if self.slant_range is None else round(self.slant_range, 3),
                "target_width_m": None if self.target_width is None else round(self.target_width, 3),
                "corners": [None if c is None else c.as_dict() for c in self.corners],
                "polygon_geojson": self.footprint_geojson(),
            },
        }


class Simulator:
    """Deterministic, looping drone simulation. ``state(n)`` is the state of frame *n*."""

    def __init__(self, scenario: Scenario, width: int = 1280, height: int = 720, fps: float = 25.0,
                 start_time_us: int | None = None, terrain=None) -> None:
        if width <= 0 or height <= 0 or fps <= 0:
            raise ValueError("width, height and fps must be > 0")
        self.scenario = scenario
        self.width = int(width)
        self.height = int(height)
        self.fps = float(fps)
        self.frame = scenario.local_frame()
        self.path = scenario.build_path(self.frame)
        self.path_length = self.path.length()
        duration = scenario.loop_duration_s or self.path_length / scenario.speed_mps
        self.frames_per_loop = max(2, int(round(duration * self.fps)))
        self.loop_duration_s = self.frames_per_loop / self.fps
        self.trajectory = Trajectory(self.path, self.loop_duration_s)
        self.poi = scenario.poi_ned(self.frame)
        #: optional terrain (``intersect(origin, direction)``) for the ground footprint
        self.terrain = terrain
        self.start_time_us = int(time.time() * 1e6) if start_time_us is None else int(start_time_us)

    def phase(self, frame_index: int) -> tuple[int, int, float]:
        loop, k = divmod(int(frame_index), self.frames_per_loop)
        return loop, k, k / self.frames_per_loop

    def timestamp_us(self, frame_index: int) -> int:
        return self.start_time_us + int(round(frame_index * 1e6 / self.fps))

    def _geo(self, ned: np.ndarray) -> GeoPoint:
        lat, lon, h = self.frame.to_geodetic(ned)
        return GeoPoint(lat, lon, h)

    def state(self, frame_index: int) -> FrameState:
        sc = self.scenario
        loop, k, phase = self.phase(frame_index)
        pos, vel, acc = self.trajectory.kinematics(phase)
        ground_speed = math.hypot(vel[0], vel[1])

        # Heading
        if sc.heading == "track":
            heading = wrap360(math.degrees(math.atan2(vel[1], vel[0]))) if ground_speed > 0.1 else 0.0
        elif sc.heading == "poi":
            heading = direction_to_az_el(self.poi - pos)[0]
        else:
            heading = wrap360(float(sc.heading))

        # Multirotor attitude: thrust = acceleration + drag - gravity.
        thrust = acc + sc.drag_per_s * vel - np.array([0.0, 0.0, GRAVITY])
        body_z = -(rot_z(-heading) @ thrust)
        body_z /= np.linalg.norm(body_z)
        roll = math.degrees(math.asin(max(-1.0, min(1.0, -body_z[1]))))
        pitch = math.degrees(math.atan2(body_z[0], body_z[2]))
        r_plat = euler_to_matrix(heading, pitch, roll)

        # Gimbal (world-stabilised, no camera roll)
        g = sc.gimbal
        if g.mode == "poi":
            cam_az, cam_el = direction_to_az_el(self.poi - pos)
        else:
            pan = g.pan_amplitude_deg * math.sin(2.0 * math.pi * g.pan_cycles * phase)
            cam_az = wrap360(heading + g.azimuth_deg + pan)
            cam_el = max(-90.0, min(90.0, g.elevation_deg))
        r_cam = euler_to_matrix(cam_az, cam_el, 0.0)
        rel_az, rel_el, rel_roll = matrix_to_euler(r_plat.T @ r_cam)

        # Lens / zoom
        lens = sc.lens
        if lens.zoom_min_hfov_deg is not None and lens.zoom_max_hfov_deg is not None:
            mid = 0.5 * (lens.zoom_min_hfov_deg + lens.zoom_max_hfov_deg)
            amp = 0.5 * (lens.zoom_max_hfov_deg - lens.zoom_min_hfov_deg)
            hfov = mid + amp * math.cos(2.0 * math.pi * lens.zoom_cycles * phase)
        else:
            hfov = lens.hfov_deg
        camera = CameraModel(self.width, self.height, hfov)

        # View frustum and ground footprint
        rays = (r_cam @ camera.corner_rays().T).T
        rays /= np.linalg.norm(rays, axis=1, keepdims=True)
        hit = self.terrain.intersect if self.terrain is not None else intersect_ground
        corners_ned = [hit(pos, r) for r in rays]
        corners = [None if c is None else self._geo(c) for c in corners_ned]
        center_ned = hit(pos, r_cam[:, 0])
        if center_ned is not None:
            slant = float(np.linalg.norm(center_ned - pos))
            target_width = 2.0 * slant * camera.tan_half_h
            center = self._geo(center_ned)
        else:
            slant = target_width = None
            center = None

        return FrameState(
            frame_index=int(frame_index),
            loop_index=loop,
            loop_frame=k,
            frames_per_loop=self.frames_per_loop,
            phase=phase,
            timestamp_us=self.timestamp_us(frame_index),
            position_ned=pos,
            velocity_ned=vel,
            platform=self._geo(pos),
            altitude_agl=-float(pos[2]),
            ground_speed=ground_speed,
            heading=heading,
            pitch=pitch,
            roll=wrap180(roll),
            sensor_rel_azimuth=rel_az,
            sensor_rel_elevation=rel_el,
            sensor_rel_roll=rel_roll,
            camera_azimuth=cam_az,
            camera_elevation=cam_el,
            camera_roll=0.0,
            camera=camera,
            r_cam_to_ned=r_cam,
            corner_rays_ned=rays,
            corners_ned=corners_ned,
            corners=corners,
            frame_center_ned=center_ned,
            frame_center=center,
            slant_range=slant,
            target_width=target_width,
            mission_id=sc.metadata.mission_id,
            platform_designation=sc.metadata.platform_designation,
            image_source_sensor=sc.metadata.image_source_sensor,
        )
