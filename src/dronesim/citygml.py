"""Read LoD2 building models (CityGML 1.0, AdV profile) into triangle lists.

Each building is split into its boundary surfaces (roof, wall, ground,
closure). Planar polygons are triangulated with ear clipping. Interior
rings (holes) are ignored; they are rare in LoD2 models.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np

GML = "{http://www.opengis.net/gml}"
BLDG = "{http://www.opengis.net/citygml/building/1.0}"

ROOF, WALL, GROUND, CLOSURE = 1, 2, 3, 4
SURFACE_KINDS = {"RoofSurface": ROOF, "WallSurface": WALL, "GroundSurface": GROUND, "ClosureSurface": CLOSURE}


@dataclass
class BuildingMesh:
    """Triangles of one building in source coordinates (UTM easting, northing, height)."""

    id: str
    function: str
    name: str = ""
    triangles: list[np.ndarray] = field(default_factory=list)  # each (k, 3, 3)
    kinds: list[np.ndarray] = field(default_factory=list)  # each (k,)
    ground_height: float = float("nan")

    def arrays(self) -> tuple[np.ndarray, np.ndarray]:
        if not self.triangles:
            return np.zeros((0, 3, 3)), np.zeros(0, np.int8)
        return np.concatenate(self.triangles), np.concatenate(self.kinds).astype(np.int8)

    def centroid(self) -> np.ndarray:
        tris, _ = self.arrays()
        return tris.reshape(-1, 3).mean(axis=0)


# ---------------------------------------------------------------------------
# Triangulation
# ---------------------------------------------------------------------------


def polygon_normal(points: np.ndarray) -> np.ndarray:
    """Newell's method; returns the (unnormalised) normal of a 3D polygon."""
    p = points
    q = np.roll(points, -1, axis=0)
    return np.array(
        [
            np.sum((p[:, 1] - q[:, 1]) * (p[:, 2] + q[:, 2])),
            np.sum((p[:, 2] - q[:, 2]) * (p[:, 0] + q[:, 0])),
            np.sum((p[:, 0] - q[:, 0]) * (p[:, 1] + q[:, 1])),
        ]
    )


def _area2(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])


def _point_in_triangle(p, a, b, c) -> bool:
    d1 = _area2(p, a, b)
    d2 = _area2(p, b, c)
    d3 = _area2(p, c, a)
    neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
    pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
    return not (neg and pos)


def triangulate_polygon(points: np.ndarray) -> list[tuple[int, int, int]]:
    """Ear clipping for a simple planar 3D polygon (no closing duplicate point).

    Returns index triples that keep the winding of the input polygon.
    """
    n = len(points)
    if n < 3:
        return []
    if n == 3:
        return [(0, 1, 2)]
    normal = polygon_normal(points)
    axis = int(np.argmax(np.abs(normal)))
    keep = [i for i in range(3) if i != axis]
    pts2 = points[:, keep]
    # make the 2D projection counter-clockwise
    if normal[axis] < 0:
        pts2 = pts2[:, ::-1]
    idx = list(range(n))
    out: list[tuple[int, int, int]] = []
    guard = 0
    while len(idx) > 3 and guard < 4 * n * n:
        guard += 1
        m = len(idx)
        clipped = False
        for k in range(m):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % m]
            a, b, c = pts2[i0], pts2[i1], pts2[i2]
            if _area2(a, b, c) <= 1e-12:
                continue  # reflex or degenerate corner
            if any(_point_in_triangle(pts2[j], a, b, c) for j in idx if j not in (i0, i1, i2)):
                continue
            out.append((i0, i1, i2))
            del idx[k]
            clipped = True
            break
        if not clipped:
            # numerically awkward polygon: fall back to a fan for the rest
            out.extend((idx[0], idx[j], idx[j + 1]) for j in range(1, len(idx) - 1))
            return out
    if len(idx) == 3:
        out.append((idx[0], idx[1], idx[2]))
    return out


def _ring_points(ring: ET.Element) -> np.ndarray | None:
    pos_list = ring.find(f"{GML}posList")
    if pos_list is not None and pos_list.text:
        vals = np.array(pos_list.text.split(), dtype=float)
    else:
        pos = [p.text for p in ring.iter(f"{GML}pos") if p.text]
        if not pos:
            return None
        vals = np.array(" ".join(pos).split(), dtype=float)
    if vals.size % 3:
        return None
    pts = vals.reshape(-1, 3)
    if len(pts) > 1 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    # drop consecutive duplicates
    if len(pts) > 1:
        keep = np.ones(len(pts), bool)
        keep[1:] = np.any(np.abs(np.diff(pts, axis=0)) > 1e-6, axis=1)
        pts = pts[keep]
    return pts if len(pts) >= 3 else None


def _surface_triangles(surface: ET.Element) -> np.ndarray:
    tris = []
    for poly in surface.iter(f"{GML}Polygon"):
        ext = poly.find(f"{GML}exterior")
        ring = ext.find(f"{GML}LinearRing") if ext is not None else None
        if ring is None:
            continue
        pts = _ring_points(ring)
        if pts is None:
            continue
        for i, j, k in triangulate_polygon(pts):
            tris.append(pts[[i, j, k]])
    return np.array(tris) if tris else np.zeros((0, 3, 3))


def iter_buildings(path: str | Path) -> Iterator[BuildingMesh]:
    """Stream the buildings of a CityGML file, or of all ``.gml`` files in a ZIP archive."""
    if str(path).lower().endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.lower().endswith(".gml"):
                    with zf.open(name) as fh:
                        yield from _iter_buildings(fh)
        return
    with open(path, "rb") as fh:
        yield from _iter_buildings(fh)


def _iter_buildings(source) -> Iterator[BuildingMesh]:
    for _, elem in ET.iterparse(source, events=("end",)):
        if elem.tag != f"{BLDG}Building":
            continue
        bid = elem.get(f"{GML}id", "")
        function = (elem.findtext(f"{BLDG}function") or "").strip()
        name = (elem.findtext(f"{GML}name") or "").strip()
        b = BuildingMesh(bid, function, name)
        for bounded in elem.iter(f"{BLDG}boundedBy"):
            for child in bounded:
                kind = SURFACE_KINDS.get(child.tag.split("}")[-1])
                if kind is None:
                    continue
                tris = _surface_triangles(child)
                if len(tris):
                    b.triangles.append(tris)
                    b.kinds.append(np.full(len(tris), kind, np.int8))
                    if kind == GROUND:
                        z = float(tris[..., 2].min())
                        b.ground_height = z if np.isnan(b.ground_height) else min(b.ground_height, z)
        if np.isnan(b.ground_height) and b.triangles:
            b.ground_height = float(np.concatenate(b.triangles)[..., 2].min())
        elem.clear()
        if b.triangles:
            yield b


def load_buildings(paths: Iterable[str | Path], *, e_range: tuple[float, float] | None = None,
                   n_range: tuple[float, float] | None = None) -> list[BuildingMesh]:
    """Load buildings whose centroid lies within the given easting/northing ranges."""
    out = []
    for path in paths:
        for b in iter_buildings(path):
            c = b.centroid()
            if e_range and not (e_range[0] <= c[0] <= e_range[1]):
                continue
            if n_range and not (n_range[0] <= c[1] <= n_range[1]):
                continue
            out.append(b)
    return out
