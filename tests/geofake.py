"""A fake geodata provider with synthetic data (no network) for tests."""

from pathlib import Path

import numpy as np

from dronesim.utm import geodetic_to_utm

ORIGIN = (52.8268228, 12.0789262)
GROUND = 46.8

HOUSE_GML = """<?xml version="1.0" encoding="UTF-8"?>
<core:CityModel xmlns:core="http://www.opengis.net/citygml/1.0" xmlns:bldg="http://www.opengis.net/citygml/building/1.0"
  xmlns:gml="http://www.opengis.net/gml">
 <core:cityObjectMember>
  <bldg:Building gml:id="TEST_HOUSE">
   <gml:name>Testhaus</gml:name>
   <bldg:function>31001_1000</bldg:function>
   {surfaces}
  </bldg:Building>
 </core:cityObjectMember>
 <core:cityObjectMember>
  <bldg:Building gml:id="TEST_CHURCH">
   <bldg:function>31001_3041</bldg:function>
   {church}
  </bldg:Building>
 </core:cityObjectMember>
</core:CityModel>
"""


def _surface(kind, ring):
    pos = " ".join(f"{x:.3f} {y:.3f} {z:.3f}" for x, y, z in ring + [ring[0]])
    return (f"<bldg:boundedBy><bldg:{kind}><bldg:lod2MultiSurface><gml:MultiSurface><gml:surfaceMember>"
            f"<gml:Polygon><gml:exterior><gml:LinearRing><gml:posList srsDimension=\"3\">{pos}</gml:posList>"
            f"</gml:LinearRing></gml:exterior></gml:Polygon></gml:surfaceMember></gml:MultiSurface>"
            f"</bldg:lod2MultiSurface></bldg:{kind}></bldg:boundedBy>")


def box_building(e0, n0, w, d, z0, wall_h, roof_h):
    """Gable-roof house, rings counter-clockwise seen from outside (CityGML convention)."""
    e1, n1 = e0 + w, n0 + d
    z1 = z0 + wall_h
    zr = z1 + roof_h
    nm = n0 + d / 2
    s = [_surface("GroundSurface", [(e0, n0, z0), (e0, n1, z0), (e1, n1, z0), (e1, n0, z0)])]
    s.append(_surface("WallSurface", [(e0, n0, z0), (e1, n0, z0), (e1, n0, z1), (e0, n0, z1)]))  # south
    s.append(_surface("WallSurface", [(e1, n1, z0), (e0, n1, z0), (e0, n1, z1), (e1, n1, z1)]))  # north
    s.append(_surface("WallSurface", [(e1, n0, z0), (e1, n1, z0), (e1, n1, z1), (e1, nm, zr), (e1, n0, z1)]))  # east
    s.append(_surface("WallSurface", [(e0, n1, z0), (e0, n0, z0), (e0, n0, z1), (e0, nm, zr), (e0, n1, z1)]))  # west
    s.append(_surface("RoofSurface", [(e0, n0, z1), (e1, n0, z1), (e1, nm, zr), (e0, nm, zr)]))
    s.append(_surface("RoofSurface", [(e1, n1, z1), (e0, n1, z1), (e0, nm, zr), (e1, nm, zr)]))
    return "\n".join(s)


def write_sample_gml(path: Path) -> Path:
    e, n = (float(v) for v in geodetic_to_utm(*ORIGIN, 32))
    house = box_building(e + 40, n + 10, 12, 8, GROUND, 6, 4)
    church = box_building(e - 15, n - 10, 30, 20, GROUND, 14, 8)
    path.write_text(HOUSE_GML.format(surfaces=house, church=church), encoding="utf-8")
    return path


class FakeProvider:
    name = "fake"
    utm_zone = 32
    attribution = "Testdaten"

    def __init__(self, cache_dir=None, log=None, **kw):
        self.cache = Path(cache_dir) / "fake"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.e0, self.n0 = (float(v) for v in geodetic_to_utm(*ORIGIN, 32))

    def terrain(self, box):
        box = box.snapped(1.0)
        w, h = int(box.width), int(box.height)
        east = box.e_min + np.arange(w) + 0.5
        north = box.n_max - np.arange(h) - 0.5
        ee, nn = np.meshgrid(east, north)
        # gentle slope towards north-east plus a 10 m hill 300 m south of the origin
        z = GROUND + 0.01 * (ee - self.e0) + 0.005 * (nn - self.n0)
        z += 10 * np.exp(-((ee - self.e0) ** 2 + (nn - self.n0 + 300) ** 2) / (2 * 60.0**2))
        return z.astype(np.float32), box

    def orthophoto(self, box, mpp):
        w, h = int(round(box.width / mpp)), int(round(box.height / mpp))
        img = np.zeros((h, w, 3), np.uint8)
        img[:] = (40, 160, 60)  # green
        # red square of 20 x 20 m centred at the origin
        j = ((self.e0 - box.e_min) / mpp)
        i = ((box.n_max - self.n0) / mpp)
        r = 10 / mpp
        img[int(i - r):int(i + r), int(j - r):int(j + r)] = (220, 30, 30)
        return img

    def lod2_files(self, box):
        return [write_sample_gml(self.cache / "sample.gml")]
