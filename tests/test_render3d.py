import json

import pytest

from dronesim import geoscene
from dronesim.geoscene import build_geo_scene
from dronesim.scenario import Scenario
from dronesim.sim import Simulator

from geofake import GROUND, ORIGIN, FakeProvider

moderngl = pytest.importorskip("moderngl")


def gl_available():
    from dronesim.render3d import create_context

    try:
        create_context().release()
        return True
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not gl_available(), reason="no OpenGL context available")


@pytest.fixture
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr(geoscene, "get_provider", lambda name, cache_dir=None, **kw: FakeProvider(cache_dir))
    return build_geo_scene(*ORIGIN, GROUND, provider="fake", extent_m=400, ortho_fine_extent_m=150,
                           ortho_fine_mpp=0.5, ortho_coarse_mpp=2.0, terrain_mesh_m=8, cache_dir=tmp_path,
                           log=lambda m: None)


def scenario(**gimbal):
    return Scenario.from_dict({
        "origin": {"lat": ORIGIN[0], "lon": ORIGIN[1], "ground_altitude_msl": GROUND},
        "path": {"type": "orbit", "radius": 120.0, "altitude_agl": 300.0},
        "gimbal": gimbal or {"mode": "poi", "poi": {"north": 0.0, "east": 0.0, "altitude_agl": 0.0}},
        "lens": {"hfov_deg": 30.0},
    })


def test_image_centre_shows_what_the_metadata_announces(scene):
    from dronesim.render3d import GeoRenderer

    sim = Simulator(scenario(), 160, 90, 25, start_time_us=0, terrain=scene.terrain)
    r = GeoRenderer(160, 90, scene, samples=0)
    try:
        img = r.render(sim.state(0))
    finally:
        r.close()
    assert img.shape == (90, 160, 3)
    red, green, blue = (int(c) for c in img[45, 80])
    # the frame centre is the origin, where the fake orthophoto has a red 20 m square
    assert red > 150 and green < 90 and blue < 90


def test_sky_above_horizon(scene):
    from dronesim.render3d import GeoRenderer

    sc = scenario(mode="fixed", azimuth_deg=0.0, elevation_deg=-2.0)
    sc.path.altitude_agl = 20.0
    sim = Simulator(sc, 160, 90, 25, start_time_us=0, terrain=scene.terrain)
    r = GeoRenderer(160, 90, scene, samples=0)
    try:
        img = r.render(sim.state(0)).astype(int)
    finally:
        r.close()
    top = img[2:10].reshape(-1, 3)
    assert (top[:, 2] > top[:, 0]).mean() > 0.9, "bluish sky at the top"


def test_cli_snapshot_with_geo_scene(tmp_path, monkeypatch, capsys):
    from dronesim import geodata
    from dronesim.cli import main

    monkeypatch.setitem(geodata.PROVIDERS, "fake", FakeProvider)
    toml = tmp_path / "geo.toml"
    toml.write_text(f"""
name = "geo-test"
[origin]
lat = {ORIGIN[0]}
lon = {ORIGIN[1]}
ground_altitude_msl = {GROUND}
[path]
type = "orbit"
radius = 120.0
altitude_agl = 90.0
[gimbal]
mode = "poi"
poi = {{ north = 0.0, east = 0.0, altitude_agl = 0.0 }}
[scene]
type = "geo"
provider = "fake"
extent_m = 300.0
ortho_fine_extent_m = 100.0
ortho_fine_mpp = 0.5
ortho_coarse_mpp = 2.0
terrain_mesh_m = 10.0
""")
    png = tmp_path / "geo.png"
    assert main(["snapshot", "-s", str(toml), "--width", "320", "--height", "180", "--msaa", "0",
                 "--geodata-cache", str(tmp_path / "cache"), "-o", str(png), "--json"]) == 0
    assert png.stat().st_size > 5000
    out = json.loads(capsys.readouterr().out)
    assert out["footprint"]["frame_center"]["latitude"] == pytest.approx(ORIGIN[0], abs=1e-6)
