import math

import numpy as np
import pytest

from dronesim.attitude import euler_to_matrix
from dronesim.camera import CameraModel, intersect_ground
from dronesim.geo import LocalFrame
from dronesim.klv import decode_uas_local_set, encode_uas_local_set
from dronesim.scenario import load_preset, preset_names
from dronesim.sim import Simulator

START = 1_795_773_600_000_000


@pytest.fixture(params=preset_names())
def sim(request):
    return Simulator(load_preset(request.param), 640, 360, 25, start_time_us=START)


def test_loop_is_periodic(sim):
    a = sim.state(17)
    b = sim.state(17 + sim.frames_per_loop)
    assert b.loop_index == a.loop_index + 1 and b.loop_frame == a.loop_frame
    assert (b.platform.latitude, b.platform.longitude) == pytest.approx((a.platform.latitude, a.platform.longitude))
    assert b.corners[0].latitude == pytest.approx(a.corners[0].latitude)
    assert b.timestamp_us - a.timestamp_us == round(sim.loop_duration_s * 1e6)


def test_timestamps_follow_frame_rate(sim):
    assert sim.state(0).timestamp_us == START
    assert sim.state(25).timestamp_us == START + 1_000_000


def test_metadata_is_consistent_with_view_frustum(sim):
    """Rebuild the view frustum from the decoded KLV like a consumer would and compare."""
    frame = LocalFrame(sim.scenario.origin.lat, sim.scenario.origin.lon, sim.scenario.origin.ground_altitude_msl)
    for n in (0, 123, sim.frames_per_loop // 2):
        st = sim.state(n)
        v = decode_uas_local_set(encode_uas_local_set(st.to_st0601()))
        r_plat = euler_to_matrix(v["platform_heading_angle"], v["platform_pitch_angle_full"], v["platform_roll_angle_full"])
        r_rel = euler_to_matrix(v["sensor_relative_azimuth_angle"], v["sensor_relative_elevation_angle"],
                                v["sensor_relative_roll_angle"])
        r_cam = r_plat @ r_rel
        assert np.abs(r_cam - st.r_cam_to_ned).max() < 2e-3
        pos = frame.from_geodetic(v["sensor_latitude"], v["sensor_longitude"], v["sensor_true_altitude"])
        center = intersect_ground(pos, r_cam[:, 0])
        expected = frame.from_geodetic(v["frame_center_latitude"], v["frame_center_longitude"])
        assert np.linalg.norm(center[:2] - expected[:2]) < max(1.5, 0.01 * v["slant_range"])
        cam = CameraModel(640, 360, v["sensor_horizontal_fov"])
        assert v["sensor_vertical_fov"] == pytest.approx(cam.vfov_deg, abs=0.01)
        for i, ray in enumerate(cam.corner_rays(), start=1):
            hit = intersect_ground(pos, r_cam @ ray)
            exp = frame.from_geodetic(v[f"corner_latitude_point_{i}_full"], v[f"corner_longitude_point_{i}_full"])
            assert np.linalg.norm(hit[:2] - exp[:2]) < max(2.0, 0.01 * np.linalg.norm(hit - pos))


def test_poi_gimbal_keeps_target_centred():
    sim = Simulator(load_preset("orbit"), 640, 360, 25, start_time_us=START)
    for n in range(0, sim.frames_per_loop, 300):
        st = sim.state(n)
        assert np.linalg.norm(st.frame_center_ned[:2] - sim.poi[:2]) < 1e-6


def test_multirotor_attitude_is_plausible():
    sim = Simulator(load_preset("orbit"), 640, 360, 25, start_time_us=START)
    st = sim.state(0)
    v, r = 10.0, 150.0
    assert st.roll == pytest.approx(math.degrees(math.atan(v * v / r / 9.80665)), abs=0.6)  # banked into the turn
    assert st.pitch < 0  # nose down against drag
    assert st.ground_speed == pytest.approx(10.0, rel=1e-3)


def test_telemetry_json_contains_frustum():
    st = Simulator(load_preset("patrol"), 640, 360, 25, start_time_us=START).state(5)
    d = st.to_dict()
    assert d["frustum"]["corner_order"] == ["top_left", "top_right", "bottom_right", "bottom_left"]
    assert len(d["frustum"]["corner_rays_ned"]) == 4
    poly = d["footprint"]["polygon_geojson"]
    assert poly["type"] == "Polygon" and poly["coordinates"][0][0] == poly["coordinates"][0][-1]
    assert d["timestamp"].startswith("2026-11-27T10:00:00.2")
