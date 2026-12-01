import numpy as np
import pytest

from dronesim.utm import geodetic_to_utm, utm_to_geodetic

# reference values computed with PROJ (pyproj, EPSG:4258 -> EPSG:25832)
REFERENCE = [
    ((52.82682, 12.07878), (707416.966, 5857448.265)),  # Havelberg Cathedral
    ((52.52, 13.405), (798812.803, 5827999.900)),  # Berlin
]


@pytest.mark.parametrize("latlon,en", REFERENCE)
def test_forward_matches_proj(latlon, en):
    e, n = geodetic_to_utm(*latlon, zone=32)
    assert (float(e), float(n)) == pytest.approx(en, abs=0.002)


@pytest.mark.parametrize("latlon,en", REFERENCE)
def test_inverse_matches_proj(latlon, en):
    lat, lon = utm_to_geodetic(*en, zone=32)
    assert (float(lat), float(lon)) == pytest.approx(latlon, abs=2e-8)


def test_roundtrip_vectorised():
    rng = np.random.default_rng(3)
    lat = rng.uniform(48, 55, 500)
    lon = rng.uniform(6, 15, 500)
    lat2, lon2 = utm_to_geodetic(*geodetic_to_utm(lat, lon, 32), 32)
    err_m = np.hypot((lat2 - lat) * 111_320, (lon2 - lon) * 111_320 * np.cos(np.radians(lat)))
    assert err_m.max() < 0.002
