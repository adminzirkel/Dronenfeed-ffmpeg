import numpy as np
import pytest

from dronesim import geoscene
from dronesim.citygml import GROUND, ROOF, WALL, iter_buildings, triangulate_polygon
from dronesim.geoscene import KIND_ROOF, KIND_WALL_ARCHED, KIND_WALL_WINDOWS, Terrain, build_geo_scene

from geofake import GROUND as GROUND_MSL
from geofake import ORIGIN, FakeProvider, write_sample_gml


def tri_area(t):
    return 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum()


def test_ear_clipping_concave_polygon():
    L = np.array([[0, 0, 0], [4, 0, 0], [4, 1, 0], [1, 1, 0], [1, 3, 0], [0, 3, 0]], float)
    tris = triangulate_polygon(L)
    assert len(tris) == 4
    assert tri_area(L[np.array(tris)]) == pytest.approx(6.0)
    # winding is preserved (all triangles counter-clockwise like the input)
    for i, j, k in tris:
        assert np.cross(L[j] - L[i], L[k] - L[i])[2] > 0


def test_parse_citygml_sample(tmp_path):
    blds = {b.id: b for b in iter_buildings(write_sample_gml(tmp_path / "s.gml"))}
    house = blds["TEST_HOUSE"]
    assert house.name == "Testhaus" and house.function == "31001_1000"
    tris, kinds = house.arrays()
    assert tri_area(tris[kinds == GROUND]) == pytest.approx(96.0)
    assert tri_area(tris[kinds == WALL]) == pytest.approx(2 * (12 * 6 + 8 * 6) + 2 * (8 * 4 / 2))
    assert house.ground_height == pytest.approx(GROUND_MSL)
    centre = tris.reshape(-1, 3).mean(axis=0)
    walls = tris[kinds == WALL]
    normals = np.cross(walls[:, 1] - walls[:, 0], walls[:, 2] - walls[:, 0])
    outward = np.einsum("ij,ij->i", normals[:, :2], walls.mean(axis=1)[:, :2] - centre[:2])
    assert (outward > 0).all()
    assert (np.cross(tris[kinds == ROOF][:, 1] - tris[kinds == ROOF][:, 0],
                     tris[kinds == ROOF][:, 2] - tris[kinds == ROOF][:, 0])[:, 2] > 0).all()


def test_parse_citygml_from_zip(tmp_path):
    import zipfile

    gml = write_sample_gml(tmp_path / "s.gml")
    with zipfile.ZipFile(tmp_path / "tile.zip", "w") as zf:
        zf.write(gml, "LoD2_test.gml")
        zf.writestr("readme.pdf", "x")
    assert sorted(b.id for b in iter_buildings(tmp_path / "tile.zip")) == ["TEST_CHURCH", "TEST_HOUSE"]


def test_terrain_height_and_intersection():
    axis = np.arange(-100, 101, 2.0)
    nn, ee = np.meshgrid(axis, axis, indexing="ij")
    terrain = Terrain(0.1 * nn, axis[0], axis[0], 2.0)  # slope rising to the north
    assert float(terrain.height(10, 5)) == pytest.approx(1.0)
    hit = terrain.intersect(np.array([0.0, 0.0, -50.0]), np.array([0.0, 0.0, 1.0]))
    assert hit == pytest.approx([0.0, 0.0, 0.0], abs=1e-6)
    hit = terrain.intersect(np.array([-50.0, 0.0, -30.0]), np.array([1.0, 0.0, 1.0]))
    # ray z = -30 + s, n = -50 + s, terrain up = 0.1 n  ->  30 - s = 0.1 (s - 50)  ->  s = 31.82
    assert hit[0] == pytest.approx(-50 + 31.818, abs=0.01)
    assert -hit[2] == pytest.approx(0.1 * hit[0], abs=0.01)
    assert terrain.intersect(np.array([0.0, 0.0, -50.0]), np.array([1.0, 0.0, -0.1])) is None


@pytest.fixture
def fake_scene(tmp_path, monkeypatch):
    monkeypatch.setattr(geoscene, "get_provider", lambda name, cache_dir=None, **kw: FakeProvider(cache_dir))
    return build_geo_scene(*ORIGIN, GROUND_MSL, provider="fake", extent_m=400, ortho_fine_extent_m=150,
                           ortho_fine_mpp=0.5, ortho_coarse_mpp=2.0, terrain_mesh_m=8, cache_dir=tmp_path,
                           log=lambda m: None)


def test_build_scene_from_fake_data(fake_scene):
    sc = fake_scene
    assert sc.building_count == 2
    v = sc.building_vertices
    kinds = set(np.unique(v[:, 13]).astype(int))
    assert {KIND_ROOF, KIND_WALL_WINDOWS, KIND_WALL_ARCHED} <= kinds
    # the house was placed at UTM offsets 40..52 m east / 10..18 m north of the origin. Grid north is
    # rotated by the meridian convergence (~2.3 deg here), so compare with the exact local corners.
    from dronesim.geo import LocalFrame, geodetic_to_local_array
    from dronesim.utm import geodetic_to_utm, utm_to_geodetic

    e0, n0 = geodetic_to_utm(*ORIGIN, 32)
    corners_e = np.array([40, 52, 52, 40]) + e0
    corners_n = np.array([10, 10, 18, 18]) + n0
    lat, lon = utm_to_geodetic(corners_e, corners_n, 32)
    local = geodetic_to_local_array(LocalFrame(*ORIGIN, GROUND_MSL), lat, lon)
    house = v[v[:, 13] == KIND_WALL_WINDOWS]
    assert house[:, 1].min() == pytest.approx(local[:, 1].min(), abs=0.01)
    assert house[:, 1].max() == pytest.approx(local[:, 1].max(), abs=0.01)
    assert house[:, 0].min() == pytest.approx(local[:, 0].min(), abs=0.01)
    convergence = np.degrees(np.arctan2(local[1, 0] - local[0, 0], local[1, 1] - local[0, 1]))
    assert 2.0 < abs(convergence) < 2.7
    assert -v[:, 2].max() == pytest.approx(0, abs=0.01) and -v[:, 2].min() == pytest.approx(22, abs=0.01)
    # roofs point up, terrain follows the synthetic DGM (slope + hill 300 m south)
    assert (v[v[:, 13] == KIND_ROOF][:, 5] < 0).all()
    assert float(sc.terrain.height(0, 0)) == pytest.approx(0.0, abs=0.2)
    assert float(sc.terrain.height(-300, 0)) == pytest.approx(10 - 1.5, abs=0.5)


def test_simulator_uses_terrain_for_footprint(fake_scene):
    from dronesim.scenario import Scenario
    from dronesim.sim import Simulator

    sc = Scenario.from_dict({
        "origin": {"lat": ORIGIN[0], "lon": ORIGIN[1], "ground_altitude_msl": GROUND_MSL},
        "path": {"type": "orbit", "radius": 150.0, "altitude_agl": 80.0},
        "gimbal": {"mode": "fixed", "elevation_deg": -90.0},
    })
    flat = Simulator(sc, 320, 180, 25, start_time_us=0).state(0)
    hilly = Simulator(sc, 320, 180, 25, start_time_us=0, terrain=fake_scene.terrain).state(0)
    # the drone starts 150 m south of the origin, on the flank of the 10 m hill
    up = float(fake_scene.terrain.height(*flat.position_ned[:2]))
    assert hilly.frame_center.altitude_msl == pytest.approx(GROUND_MSL + up, abs=0.05)
    assert hilly.slant_range == pytest.approx(80.0 - up, abs=0.05)
    assert flat.slant_range == pytest.approx(80.0, abs=0.01)
