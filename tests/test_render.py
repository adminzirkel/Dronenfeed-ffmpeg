import numpy as np
import pytest

from dronesim.render import GroundTexture, Renderer
from dronesim.scenario import load_preset
from dronesim.sim import Simulator


@pytest.fixture(scope="module")
def texture():
    return GroundTexture(size=512, meters_per_pixel=0.5, seed=3)


def test_texture_mips(texture):
    assert texture.levels[0].shape == (512, 512, 3)
    assert [lvl.shape[0] for lvl in texture.levels] == [512, 256, 128, 64, 32, 16]


@pytest.mark.parametrize("threads", [1, 3])
def test_image_centre_shows_the_target_announced_in_the_metadata(texture, threads):
    sim = Simulator(load_preset("orbit"), 160, 90, 25, start_time_us=0)
    r = Renderer(160, 90, texture, hud=False, minimap=False, threads=threads)
    try:
        img = r.render(sim.state(0))
    finally:
        r.close()
    assert img.shape == (90, 160, 3) and img.dtype == np.uint8
    red, green, blue = (int(c) for c in img[45, 80])
    assert red > 150 and green < 110 and blue < 110, "red target marker expected at the frame centre"


def test_full_render_with_hud_and_sky(texture):
    sc = load_preset("figure8").with_overrides(**{"gimbal.elevation_deg": -5.0})
    sim = Simulator(sc, 320, 180, 25, start_time_us=0)
    r = Renderer(320, 180, texture, path_ne=sim.path.polyline(100), poi_ne=sim.poi[:2], threads=1)
    a = r.render(sim.state(10))
    b = r.render(sim.state(10))
    assert np.array_equal(a, b), "rendering must be deterministic"
    top = a[30:40, 140:180].astype(int)
    assert (top[..., 2] > top[..., 0]).mean() > 0.8, "sky expected above the horizon"
    r.close()
