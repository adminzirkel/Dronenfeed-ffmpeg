"""Build a renderable 3D scene from real geodata (terrain, orthophotos, LoD2 buildings).

All geometry is expressed in the simulator's local NED frame (metres, origin at
the scenario origin, ``d = -(height - ground_altitude_msl)``). Texture
coordinates are UTM metres relative to ``utm_origin`` so they stay precise in
float32.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .citygml import ROOF, WALL, load_buildings
from .geo import LocalFrame, geodetic_to_local_array, local_to_geodetic_array
from .geodata import UtmBox, get_provider
from .utm import geodetic_to_utm, utm_to_geodetic

# Vertex layout shared by all meshes (float32):
# position(3) normal(3) tex_utm(2) wall_uv(2) color(3) kind(1)
VERTEX_FLOATS = 14
KIND_TERRAIN, KIND_ROOF, KIND_WALL, KIND_WALL_WINDOWS, KIND_FLAT, KIND_WALL_ARCHED = 0, 1, 2, 3, 4, 5

SCENE_CACHE_VERSION = 5


class Terrain:
    """Heightfield on a regular local north/east grid (heights relative to the origin ground)."""

    def __init__(self, heights_up: np.ndarray, n0: float, e0: float, spacing: float) -> None:
        self.h = np.asarray(heights_up, dtype=np.float64)  # [i (north), j (east)]
        self.n0 = float(n0)
        self.e0 = float(e0)
        self.spacing = float(spacing)
        self.h_min = float(self.h.min())
        self.h_max = float(self.h.max())

    def height(self, n, e) -> np.ndarray:
        """Bilinear terrain height (metres above the origin ground); clamped at the grid edge."""
        fi = (np.asarray(n, dtype=float) - self.n0) / self.spacing
        fj = (np.asarray(e, dtype=float) - self.e0) / self.spacing
        rows, cols = self.h.shape
        fi = np.clip(fi, 0.0, rows - 1.000001)
        fj = np.clip(fj, 0.0, cols - 1.000001)
        i0 = np.floor(fi).astype(int)
        j0 = np.floor(fj).astype(int)
        di = fi - i0
        dj = fj - j0
        h = self.h
        return ((h[i0, j0] * (1 - dj) + h[i0, j0 + 1] * dj) * (1 - di)
                + (h[i0 + 1, j0] * (1 - dj) + h[i0 + 1, j0 + 1] * dj) * di)

    def intersect(self, origin_ned, direction_ned, max_range: float = 30_000.0) -> np.ndarray | None:
        """First intersection of a ray with the terrain, or ``None``."""
        o = np.asarray(origin_ned, dtype=float)
        d = np.asarray(direction_ned, dtype=float)
        d = d / np.linalg.norm(d)
        z0 = -o[2]
        if z0 <= float(self.height(o[0], o[1])):
            return None  # camera below ground
        down = d[2]
        if down <= 1e-9:
            return None  # looking at or above the horizon (terrain is clamped, no hills beyond)
        s_start = max(0.0, (z0 - self.h_max) / down)
        s_end = min(max_range, (z0 - self.h_min) / down + self.spacing)
        if s_start >= s_end:
            return None
        step = self.spacing * 0.5
        s = np.arange(s_start, s_end + step, step)
        pts = o[None, :] + s[:, None] * d[None, :]
        below = -pts[:, 2] <= self.height(pts[:, 0], pts[:, 1])
        hits = np.flatnonzero(below)
        if hits.size == 0:
            return None
        k = hits[0]
        lo = s[k - 1] if k > 0 else s_start
        hi = s[k]
        for _ in range(24):
            mid = 0.5 * (lo + hi)
            p = o + mid * d
            if -p[2] <= float(self.height(p[0], p[1])):
                hi = mid
            else:
                lo = mid
        return o + hi * d


@dataclass
class OrthoTexture:
    image: np.ndarray  # (H, W, 3) uint8, row 0 = north
    box: tuple[float, float, float, float]  # e_min, n_min, e_max, n_max relative to utm_origin


@dataclass
class GeoScene:
    frame: LocalFrame
    ground_altitude_msl: float
    extent_m: float
    utm_zone: int
    utm_origin: tuple[float, float]
    terrain: Terrain
    terrain_vertices: np.ndarray
    terrain_indices: np.ndarray
    building_vertices: np.ndarray
    ring_vertices: np.ndarray
    ortho_fine: OrthoTexture
    ortho_coarse: OrthoTexture
    attribution: str
    building_count: int


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _local_to_utm(frame: LocalFrame, n, e, zone: int):
    ned = np.stack([np.asarray(n, float), np.asarray(e, float), np.zeros(np.shape(n))], axis=-1)
    lat, lon, _ = local_to_geodetic_array(frame, ned)
    return geodetic_to_utm(lat, lon, zone)


def _utm_to_local(frame: LocalFrame, east, north, zone: int):
    lat, lon = utm_to_geodetic(east, north, zone)
    ned = geodetic_to_local_array(frame, lat, lon)
    return ned[..., 0], ned[..., 1]


def _sample_dgm(dgm: np.ndarray, box: UtmBox, east, north) -> np.ndarray:
    """Bilinear sample of a 1 m DGM grid (pixel centres at +0.5 m, row 0 = north)."""
    fj = (np.asarray(east) - box.e_min) - 0.5
    fi = (box.n_max - np.asarray(north)) - 0.5
    rows, cols = dgm.shape
    fi = np.clip(fi, 0, rows - 1.000001)
    fj = np.clip(fj, 0, cols - 1.000001)
    i0 = np.floor(fi).astype(int)
    j0 = np.floor(fj).astype(int)
    di = fi - i0
    dj = fj - j0
    return ((dgm[i0, j0] * (1 - dj) + dgm[i0, j0 + 1] * dj) * (1 - di)
            + (dgm[i0 + 1, j0] * (1 - dj) + dgm[i0 + 1, j0 + 1] * dj) * di)


def _vertices(pos, normal, tex, wall_uv, color, kind) -> np.ndarray:
    n = len(pos)
    v = np.empty((n, VERTEX_FLOATS), np.float32)
    v[:, 0:3] = pos
    v[:, 3:6] = normal
    v[:, 6:8] = tex
    v[:, 8:10] = wall_uv
    v[:, 10:13] = color
    v[:, 13] = kind
    return v


BRICK = (0.56, 0.29, 0.21)
PLASTER = [(0.86, 0.84, 0.80), (0.90, 0.89, 0.86), (0.82, 0.76, 0.66), (0.80, 0.78, 0.74),
           (0.74, 0.72, 0.70), (0.86, 0.80, 0.70), (0.76, 0.78, 0.76), (0.84, 0.72, 0.62),
           (0.70, 0.66, 0.62), (0.92, 0.91, 0.88)]
INDUSTRIAL = [(0.68, 0.68, 0.68), (0.60, 0.61, 0.63), (0.72, 0.70, 0.66)]


def _wall_style(function: str, bid: str, height: float) -> tuple[tuple[float, float, float], int]:
    code = function.split("_")[-1] if function else ""
    rnd = int(hashlib.md5(bid.encode()).hexdigest()[:8], 16)
    if code.startswith("304") or code in ("3034",):  # churches, cloister/museum: brick
        jitter = 0.94 + 0.12 * ((rnd % 100) / 100)
        return tuple(c * jitter for c in BRICK), KIND_WALL_ARCHED
    if height < 4.0:
        return INDUSTRIAL[rnd % len(INDUSTRIAL)], KIND_WALL  # garages, sheds
    if code.startswith("1"):
        return PLASTER[rnd % len(PLASTER)], KIND_WALL_WINDOWS
    if code.startswith("2"):
        palette = PLASTER + INDUSTRIAL
        return palette[rnd % len(palette)], KIND_WALL_WINDOWS
    return PLASTER[rnd % len(PLASTER)], KIND_WALL_WINDOWS


# ---------------------------------------------------------------------------
# scene construction
# ---------------------------------------------------------------------------


def build_geo_scene(lat: float, lon: float, ground_altitude_msl: float, *, provider: str = "sachsen-anhalt",
                    extent_m: float = 900.0, ortho_fine_extent_m: float = 350.0, ortho_fine_mpp: float = 0.2,
                    ortho_coarse_mpp: float = 1.0, terrain_mesh_m: float = 4.0, buildings: bool = True,
                    cache_dir: Path | None = None, log: Callable[[str], None] | None = None) -> GeoScene:
    log = log or (lambda msg: print(f"[dronesim] {msg}", file=sys.stderr, flush=True))
    prov = get_provider(provider, cache_dir, log=log)
    zone = prov.utm_zone
    frame = LocalFrame(lat, lon, ground_altitude_msl)
    e0, n0 = (float(v) for v in geodetic_to_utm(lat, lon, zone))
    utm_origin = (round(e0, 1), round(n0, 1))
    # UTM grid north differs from true north by a couple of degrees: enlarge boxes a little
    pad = 1.06

    # --- terrain -------------------------------------------------------------------
    half = extent_m * pad + 20
    dgm, dgm_box = prov.terrain(UtmBox(e0 - half, n0 - half, e0 + half, n0 + half))

    def terrain_grid(spacing: float):
        steps = int(math.ceil(extent_m / spacing))
        axis = np.arange(-steps, steps + 1) * spacing
        nn, ee = np.meshgrid(axis, axis, indexing="ij")
        east, north = _local_to_utm(frame, nn, ee, zone)
        up = _sample_dgm(dgm, dgm_box, east, north) - ground_altitude_msl
        return axis, nn, ee, east, north, up

    axis_i, _, _, _, _, up_i = terrain_grid(2.0)
    terrain = Terrain(up_i, axis_i[0], axis_i[0], 2.0)

    axis_m, nn, ee, east, north, up = terrain_grid(terrain_mesh_m)
    gn, ge = np.gradient(up, terrain_mesh_m)  # d(up)/d(north), d(up)/d(east)
    normal = np.stack([-gn, -ge, -np.ones_like(up)], axis=-1)  # upward normal in NED
    normal /= np.linalg.norm(normal, axis=-1, keepdims=True)
    count = len(axis_m)
    tv = _vertices(
        np.stack([nn, ee, -up], -1).reshape(-1, 3),
        normal.reshape(-1, 3),
        np.stack([east - utm_origin[0], north - utm_origin[1]], -1).reshape(-1, 2),
        np.zeros((count * count, 2)), np.zeros((count * count, 3)), np.full(count * count, KIND_TERRAIN),
    )
    idx = np.arange(count * count, dtype=np.uint32).reshape(count, count)
    a, b, c, d = idx[:-1, :-1], idx[:-1, 1:], idx[1:, :-1], idx[1:, 1:]
    ti = np.concatenate([np.stack([a, b, d], -1).reshape(-1, 3), np.stack([a, d, c], -1).reshape(-1, 3)])

    # --- distant ring around the data extent ------------------------------------------
    edge = np.concatenate([up[0], up[-1], up[:, 0], up[:, -1]])
    ring_up = float(np.median(edge)) - 0.5
    lim, far = axis_m[-1], 25_000.0
    quads = [((-far, -far), (-lim, far)), ((lim, -far), (far, far)), ((-lim, -far), (lim, -lim)), ((-lim, lim), (lim, far))]
    ring = []
    for (n_a, e_a), (n_b, e_b) in quads:
        corners = np.array([[n_a, e_a], [n_a, e_b], [n_b, e_b], [n_a, e_a], [n_b, e_b], [n_b, e_a]])
        ring.append(np.column_stack([corners, np.full(6, -ring_up)]))
    ring_pos = np.concatenate(ring)

    # --- orthophotos ----------------------------------------------------------------
    def ortho(half_m: float, mpp: float) -> OrthoTexture:
        h = half_m * pad
        box = UtmBox(e0 - h, n0 - h, e0 + h, n0 + h).snapped(mpp * 10)
        img = prov.orthophoto(box, mpp)
        return OrthoTexture(img, (box.e_min - utm_origin[0], box.n_min - utm_origin[1],
                                  box.e_max - utm_origin[0], box.n_max - utm_origin[1]))

    coarse = ortho(extent_m, ortho_coarse_mpp)
    fine = ortho(min(ortho_fine_extent_m, extent_m), ortho_fine_mpp)
    mean_color = coarse.image.reshape(-1, 3).mean(axis=0) / 255.0
    rv = _vertices(ring_pos, np.tile([0, 0, -1.0], (len(ring_pos), 1)), np.zeros((len(ring_pos), 2)),
                   np.zeros((len(ring_pos), 2)), np.tile(mean_color, (len(ring_pos), 1)),
                   np.full(len(ring_pos), KIND_FLAT))

    # --- buildings ------------------------------------------------------------------
    bv = np.zeros((0, VERTEX_FLOATS), np.float32)
    n_buildings = 0
    if buildings:
        bv, n_buildings = _building_vertices(prov, frame, zone, utm_origin, e0, n0, extent_m, ground_altitude_msl,
                                             cache_dir, log)

    log(f"3D-Szene: Gelände {count}x{count} Punkte, {n_buildings} Gebäude ({len(bv) // 3} Dreiecke), "
        f"Luftbild {fine.image.shape[1]}x{fine.image.shape[0]} + {coarse.image.shape[1]}x{coarse.image.shape[0]} Pixel")
    return GeoScene(frame, ground_altitude_msl, extent_m, zone, utm_origin, terrain, tv, ti.astype(np.uint32), bv, rv,
                    fine, coarse, prov.attribution, n_buildings)


def _building_vertices(prov, frame, zone, utm_origin, e0, n0, extent_m, ground_msl, cache_dir, log):
    key = json.dumps([SCENE_CACHE_VERSION, prov.name, round(e0, 1), round(n0, 1), extent_m, ground_msl])
    cache_file = prov.cache / "scenes" / (hashlib.sha1(key.encode()).hexdigest()[:20] + ".npz")
    if cache_file.is_file():
        data = np.load(cache_file)
        return data["vertices"], int(data["count"])
    r = extent_m * 1.02
    files = prov.lod2_files(UtmBox(e0 - r, n0 - r, e0 + r, n0 + r))
    log(f"Verarbeite 3D-Gebäudemodelle ({len(files)} Kachel(n)) ...")
    blds = load_buildings(files, e_range=(e0 - r, e0 + r), n_range=(n0 - r, n0 + r))
    parts = []
    for b in blds:
        tris, kinds = b.arrays()
        sel = (kinds == ROOF) | (kinds == WALL)
        if not sel.any():
            continue
        tris, kinds = tris[sel], kinds[sel]
        height = float(tris[..., 2].max() - b.ground_height)
        color, wall_kind = _wall_style(b.function, b.id, height)
        flat = tris.reshape(-1, 3)
        n_loc, e_loc = _utm_to_local(frame, flat[:, 0], flat[:, 1], zone)
        pos = np.column_stack([n_loc, e_loc, -(flat[:, 2] - ground_msl)]).reshape(-1, 3, 3)
        # normals from winding (CityGML: counter-clockwise seen from outside). (E, N, U) -> (N, E, D)
        # is a proper rotation (det +1), so the cross product stays outward.
        nrm = np.cross(pos[:, 1] - pos[:, 0], pos[:, 2] - pos[:, 0])
        length = np.linalg.norm(nrm, axis=1, keepdims=True)
        ok = length[:, 0] > 1e-9
        pos, nrm, kinds, flat3 = pos[ok], nrm[ok] / length[ok], kinds[ok], tris[ok]
        # wall texture coordinates: u along the wall, v above the building ground
        tangent = np.stack([-nrm[:, 1], nrm[:, 0], np.zeros(len(nrm))], axis=1)  # horizontal, perpendicular to n
        tl = np.linalg.norm(tangent, axis=1, keepdims=True)
        tangent = np.where(tl > 1e-6, tangent / np.maximum(tl, 1e-9), [[0.0, 1.0, 0.0]])
        u = np.einsum("tvk,tk->tv", pos[:, :, :2], tangent[:, :2])
        v = flat3[..., 2] - b.ground_height
        kind_v = np.where(kinds == ROOF, KIND_ROOF, wall_kind)
        verts = _vertices(
            pos.reshape(-1, 3), np.repeat(nrm, 3, axis=0),
            np.column_stack([flat3[..., 0].ravel() - utm_origin[0], flat3[..., 1].ravel() - utm_origin[1]]),
            np.column_stack([u.ravel(), v.ravel()]), np.tile(color, (pos.shape[0] * 3, 1)), np.repeat(kind_v, 3),
        )
        parts.append(verts)
    vertices = np.concatenate(parts) if parts else np.zeros((0, VERTEX_FLOATS), np.float32)
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache_file, vertices=vertices, count=len(blds))
    return vertices, len(blds)


def sample_ortho(scene: GeoScene, nn: np.ndarray, ee: np.ndarray) -> np.ndarray:
    """Nearest-neighbour colour of the coarse orthophoto at local (north, east) positions."""
    east, north = _local_to_utm(scene.frame, nn, ee, scene.utm_zone)
    tex = scene.ortho_coarse
    e0, n0, e1, n1 = tex.box
    h, w = tex.image.shape[:2]
    j = np.clip(((east - scene.utm_origin[0] - e0) / (e1 - e0) * w).astype(int), 0, w - 1)
    i = np.clip(((n1 - (north - scene.utm_origin[1])) / (n1 - n0) * h).astype(int), 0, h - 1)
    return tex.image[i, j]
