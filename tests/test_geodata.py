"""Download layer, tested offline with a simulated server."""

import io
import json
import zipfile
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest
from PIL import Image

from dronesim.geodata import GeodataError, SachsenAnhalt, UtmBox


def tiff_bytes(arr):
    buf = io.BytesIO()
    Image.fromarray(arr.astype(np.float32), mode="F").save(buf, format="TIFF")
    return buf.getvalue()


def multipart(tiff):
    return (b"--wcs\r\nContent-Type: text/xml\r\nContent-ID: GML-Part\r\n\r\n<gml/>\r\n"
            b"--wcs\r\nContent-Type: image/tiff\r\nContent-ID: 1.tif\r\n\r\n" + tiff + b"\r\n--wcs--\r\n")


class FakeServer:
    def __init__(self):
        self.calls = []

    def __call__(self, url, retries=3):
        self.calls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        if q.get("REQUEST") == "GetMap":
            w, h = int(q["WIDTH"]), int(q["HEIGHT"])
            img = Image.new("RGB", (w, h), (len(self.calls) * 10 % 255, 100, 50))
            buf = io.BytesIO()
            img.save(buf, format="JPEG")
            return buf.getvalue()
        if q.get("REQUEST") == "GetCoverage":
            x = [float(v) for v in url.split("SUBSET=x(")[1].split(")")[0].split(",")]
            y = [float(v) for v in url.split("SUBSET=y(")[1].split(")")[0].split(",")]
            w, h = int(x[1] - x[0]), int(y[1] - y[0])
            return multipart(tiff_bytes(np.full((h, w), 42.5)))
        if "gdp-download-lod2" in url:
            fc = {"type": "FeatureCollection", "features": [
                {"type": "Feature", "geometry": {"type": "Polygon", "bbox": [32706000.0, 5856000.0, 32708000.0, 5858000.0]},
                 "properties": {"id": "694017", "label": "327065856"}}]}
            return ("<script>map = new gc.mod.MapDownloadSelector( 'mapdownloader_content', '"
                    + json.dumps(fc) + "', 'EPSG:4647');</script>").encode()
        if "prepare" in url:
            assert "items=694017" in url
            return b"https://example.invalid/download/?file=tile.zip"
        if url.endswith("tile.zip"):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("LoD2_32_706_5856_2_ST.gml", "<core:CityModel/>")
                zf.writestr("nutzungsbedingungen.pdf", "pdf")
            return buf.getvalue()
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def provider(tmp_path, monkeypatch):
    p = SachsenAnhalt(tmp_path, log=lambda m: None)
    server = FakeServer()
    monkeypatch.setattr(p, "_get", server)
    p.server = server
    return p


def test_extract_tiff_from_multipart():
    tiff = tiff_bytes(np.arange(6).reshape(2, 3))
    assert SachsenAnhalt.extract_tiff(multipart(tiff)) == tiff
    assert SachsenAnhalt.extract_tiff(tiff) == tiff
    with pytest.raises(GeodataError):
        SachsenAnhalt.extract_tiff(b"--x\r\nContent-Type: text/xml\r\n\r\n<error/>\r\n--x--")


def test_orthophoto_is_tiled_and_cached(provider):
    box = UtmBox(700000, 5800000, 700000 + 1700, 5800000 + 900)  # 8500 x 4500 px at 0.2 m
    img = provider.orthophoto(box, 0.2)
    assert img.shape == (4500, 8500, 3)
    assert len(provider.server.calls) == 6  # 3 x 2 tiles of at most 4000 px
    q = parse_qs(urlsplit(provider.server.calls[0]).query)
    assert q["CRS"] == ["EPSG:25832"] and q["LAYERS"] == ["lsa_lvermgeo_dop20_2"]
    assert q["BBOX"] == ["700000.00,5800100.00,700800.00,5800900.00"]  # first tile = north-west corner
    provider.orthophoto(box, 0.2)
    assert len(provider.server.calls) == 6, "second call must come from the cache"


def test_terrain_from_wcs(provider):
    heights, box = provider.terrain(UtmBox(700000.4, 5800000.0, 701500.2, 5800300.0))
    assert box == UtmBox(700000.0, 5800000.0, 701501.0, 5800300.0)
    assert heights.shape == (300, 1501) and np.allclose(heights, 42.5)
    assert len(provider.server.calls) == 2  # tiles of at most 1000 m


def test_lod2_download(provider):
    files = provider.lod2_files(UtmBox(707000, 5857000, 707500, 5857500))
    assert [f.name for f in files] == ["327065856.zip"]
    with zipfile.ZipFile(files[0]) as zf:
        assert "LoD2_32_706_5856_2_ST.gml" in zf.namelist()
    assert provider.lod2_index()[0]["bbox"] == [706000.0, 5856000.0, 708000.0, 5858000.0]
    calls = len(provider.server.calls)
    provider.lod2_files(UtmBox(707000, 5857000, 707500, 5857500))
    assert len(provider.server.calls) == calls, "tile and index are cached"
    assert provider.lod2_files(UtmBox(100000, 5000000, 100100, 5000100)) == []
