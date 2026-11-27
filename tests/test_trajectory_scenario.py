import numpy as np
import pytest

from dronesim.scenario import Scenario, ScenarioError, load_preset, load_scenario, preset_names
from dronesim.trajectory import Figure8Path, OrbitPath, Trajectory, WaypointPath


@pytest.mark.parametrize("path", [
    OrbitPath((10, -20), 150, 100),
    Figure8Path((0, 0), 600, 200, 120, rotation_deg=20),
    WaypointPath(np.array([[0, 0, -100], [300, 0, -100], [300, 300, -120], [0, 300, -100]], float)),
])
def test_paths_are_closed_and_smooth(path):
    traj = Trajectory(path, 60.0)
    p0, v0, a0 = traj.kinematics(0.0)
    p1, v1, a1 = traj.kinematics(1.0 - 1e-9)
    assert p1 == pytest.approx(p0, abs=1e-3)
    assert v1 == pytest.approx(v0, abs=1e-2)
    assert a1 == pytest.approx(a0, abs=0.05)


def test_orbit_speed_and_direction():
    path = OrbitPath((0, 0), 100, 50, clockwise=True)
    traj = Trajectory(path, 2 * np.pi * 100 / 10.0)  # 10 m/s
    for phase in np.linspace(0, 1, 7, endpoint=False):
        p, v, a = traj.kinematics(phase)
        assert np.hypot(v[0], v[1]) == pytest.approx(10.0, rel=1e-3)
        assert np.hypot(a[0], a[1]) == pytest.approx(1.0, rel=1e-2)  # v^2 / r
        assert p[0] * v[1] - p[1] * v[0] > 0  # clockwise seen from above (north up, east right)
        assert p[2] == -50


def test_waypoint_path_passes_waypoints_at_constant_speed():
    wps = np.array([[0, 0, -80], [400, 0, -80], [400, 100, -80], [0, 100, -80]], float)
    path = WaypointPath(wps)
    dense = path.polyline(4000)
    for w in wps:
        assert np.min(np.linalg.norm(dense - w, axis=1)) < 1.0
    traj = Trajectory(path, path.length() / 8.0)
    speeds = [np.linalg.norm(traj.kinematics(ph)[1]) for ph in np.linspace(0, 1, 50, endpoint=False)]
    assert np.allclose(speeds, 8.0, rtol=0.03)


def test_presets_load():
    names = preset_names()
    assert {"orbit", "figure8", "patrol", "survey"} <= set(names)
    for name in names:
        sc = load_preset(name)
        assert sc.name == name and sc.description


def test_toml_with_geodetic_waypoints(tmp_path):
    f = tmp_path / "custom.toml"
    f.write_text("""
name = "custom"
speed_mps = 12
[origin]
lat = 48.137
lon = 11.575
ground_altitude_msl = 520
[path]
type = "waypoints"
altitude_agl = 90
waypoints = [ {lat = 48.138, lon = 11.575}, {lat = 48.138, lon = 11.578, altitude_agl = 110}, [0.0, 150.0] ]
[gimbal]
mode = "poi"
poi = { lat = 48.1375, lon = 11.5765 }
""")
    sc = load_scenario(str(f))
    frame = sc.local_frame()
    path = sc.build_path(frame)
    assert path.waypoints[0][0] == pytest.approx(111.25, abs=0.5)
    assert path.waypoints[1][2] == -110 and path.waypoints[2][2] == -90
    assert sc.poi_ned(frame)[2] == 0


def test_scenario_validation():
    with pytest.raises(ScenarioError):
        Scenario.from_dict({"nonsense": 1})
    with pytest.raises(ScenarioError):
        Scenario.from_dict({"path": {"type": "spiral"}})
    with pytest.raises(ScenarioError):
        Scenario.from_dict({"lens": {"zoom_min_hfov_deg": 20}})
    with pytest.raises(ScenarioError):
        load_preset("does-not-exist")


def test_overrides_do_not_touch_original():
    sc = load_preset("orbit")
    sc2 = sc.with_overrides(**{"path.altitude_agl": 55.0, "origin.lat": 10.0, "speed_mps": None})
    assert sc2.path.altitude_agl == 55.0 and sc2.origin.lat == 10.0
    assert sc.path.altitude_agl == 100.0 and sc.origin.lat != 10.0
