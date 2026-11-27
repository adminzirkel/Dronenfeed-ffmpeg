import math

import numpy as np
import pytest

from dronesim.attitude import direction_to_az_el, euler_to_matrix, matrix_to_euler, wrap360
from dronesim.camera import CameraModel, intersect_ground, project_to_image
from dronesim.geo import LocalFrame, ecef_to_geodetic, geodetic_to_ecef


def test_ecef_roundtrip():
    for lat, lon, h in [(52.47, 13.40, 50.0), (-33.9, 151.2, 1200.0), (0.0, 0.0, 0.0), (78.2, -15.6, -20.0)]:
        lat2, lon2, h2 = ecef_to_geodetic(geodetic_to_ecef(lat, lon, h))
        assert (lat2, lon2, h2) == pytest.approx((lat, lon, h), abs=1e-7)


def test_local_frame_roundtrip_and_scale():
    f = LocalFrame(52.4736, 13.4010, 50.0)
    lat, lon, h = f.to_geodetic([1000.0, 0.0, 0.0])
    assert lat - 52.4736 == pytest.approx(0.008986, abs=2e-5)  # ~111.3 km per degree
    assert lon == pytest.approx(13.4010, abs=1e-9)
    ned = f.from_geodetic(*f.to_geodetic([123.0, -456.0, -78.0]))
    assert ned == pytest.approx([123.0, -456.0, -78.0], abs=1e-4)


def test_rotation_conventions():
    # yaw 90 turns the body x axis (forward) to east
    assert euler_to_matrix(90, 0, 0) @ np.array([1, 0, 0]) == pytest.approx([0, 1, 0], abs=1e-12)
    # positive pitch raises the nose (towards -down)
    assert (euler_to_matrix(0, 30, 0) @ np.array([1, 0, 0]))[2] < 0
    # positive roll lowers the right wing (body y towards +down)
    assert (euler_to_matrix(0, 0, 30) @ np.array([0, 1, 0]))[2] > 0


@pytest.mark.parametrize("angles", [(10, 20, 30), (350, -45, 5), (180, 89.9, 270), (45, -90, 0), (0, 90, 0)])
def test_euler_roundtrip(angles):
    r = euler_to_matrix(*angles)
    assert euler_to_matrix(*matrix_to_euler(r)) == pytest.approx(r, abs=1e-9)


def test_wrap_and_direction():
    assert wrap360(-1e-17) == 0.0
    assert direction_to_az_el(np.array([0.0, 1.0, 1.0])) == pytest.approx((90.0, -45.0))


def test_camera_model_and_nadir_footprint():
    cam = CameraModel(1280, 720, 60.0)
    assert cam.vfov_deg == pytest.approx(math.degrees(2 * math.atan(math.tan(math.radians(30)) * 720 / 1280)))
    r = euler_to_matrix(0, -90, 0)  # looking straight down, image top towards north
    pos = np.array([0.0, 0.0, -100.0])
    corners = [intersect_ground(pos, r @ ray) for ray in cam.corner_rays()]
    width = np.linalg.norm(corners[1] - corners[0])
    assert width == pytest.approx(2 * 100 * math.tan(math.radians(30)))
    assert corners[0][0] > 0 and corners[0][1] < 0, "upper-left corner lies north-west"
    uv = project_to_image(cam, r, pos, corners[2])
    assert uv == pytest.approx((1280, 720), abs=1e-6)


def test_ray_above_horizon_has_no_ground_hit():
    assert intersect_ground(np.array([0, 0, -100.0]), np.array([1.0, 0, -0.1])) is None
    assert intersect_ground(np.array([0, 0, -100.0]), np.array([1.0, 0, 1e-5])) is None  # beyond max_range
