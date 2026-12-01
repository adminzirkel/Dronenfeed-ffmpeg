"""Synthetic camera image: ray-cast flat ground with a procedural texture, HUD, minimap.

The image is rendered with the exact same camera model as the metadata.
A ground point announced in the KLV (frame center, corners) is the point
visible at that image position.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Sequence

import numpy as np
from .overlay import Overlay, load_font  # noqa: F401 - load_font re-exported for compatibility
from .sim import FrameState

# ---------------------------------------------------------------------------
# Ground texture
# ---------------------------------------------------------------------------


def _fractal_noise(rng: np.random.Generator, n: int, beta: float) -> np.ndarray:
    """Periodic 1/f^beta noise, zero mean, unit std."""
    white = rng.standard_normal((n, n))
    fy = np.fft.fftfreq(n)[:, None]
    fx = np.fft.rfftfreq(n)[None, :]
    k = np.sqrt(fx * fx + fy * fy)
    k[0, 0] = 1.0
    spec = np.fft.rfft2(white) / k**beta
    spec[0, 0] = 0.0
    out = np.fft.irfft2(spec, s=(n, n))
    return ((out - out.mean()) / out.std()).astype(np.float32)


def _upsample_periodic(a: np.ndarray, size: int) -> np.ndarray:
    n = a.shape[0]
    x = np.arange(size, dtype=np.float64) * n / size
    x0 = np.floor(x).astype(np.int64)
    w = (x - x0).astype(np.float32)
    x0 %= n
    x1 = (x0 + 1) % n
    a = a[:, x0] * (1 - w)[None, :] + a[:, x1] * w[None, :]
    return a[x0, :] * (1 - w)[:, None] + a[x1, :] * w[:, None]


class GroundTexture:
    """Tileable aerial-looking texture with mip levels.

    Texel ``(i, j)`` of level 0 covers east ``[(j - S/2) r, (j + 1 - S/2) r)`` and
    north ``((S/2 - i - 1) r, (S/2 - i) r]``. The world origin is at the texture
    centre, and the texture repeats every ``S * r`` metres.
    """

    PALETTE = np.array(
        [
            [118, 146, 74],   # meadow
            [96, 132, 62],    # green crop
            [168, 152, 98],   # wheat
            [186, 168, 112],  # ripe grain
            [122, 98, 72],    # ploughed soil
            [146, 120, 88],   # dry soil
            [134, 156, 84],   # young crop
            [190, 182, 92],   # rapeseed
        ],
        dtype=np.float32,
    )

    def __init__(self, size: int = 2048, meters_per_pixel: float = 0.5, seed: int = 7,
                 grid_spacing_m: float | None = 100.0, marker: bool = True) -> None:
        if size & (size - 1) or size < 256:
            raise ValueError("texture size must be a power of two >= 256")
        self.size = size
        self.mpp = float(meters_per_pixel)
        self.period_m = size * self.mpp
        rng = np.random.default_rng(seed)
        img = self._generate(rng, grid_spacing_m, marker)
        self.levels = [img]
        while self.levels[-1].shape[0] > 16:
            a = self.levels[-1].astype(np.uint16)
            m = (a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2] + 2) // 4
            self.levels.append(m.astype(np.uint8))

    # -- generation ----------------------------------------------------------

    def _generate(self, rng: np.random.Generator, grid: float | None, marker: bool) -> np.ndarray:
        S, r = self.size, self.mpp
        P = self.period_m
        east = ((np.arange(S, dtype=np.float32) - S / 2 + 0.5) * r)[None, :]
        north = ((S / 2 - np.arange(S, dtype=np.float32) - 0.5) * r)[:, None]

        low = _upsample_periodic(_fractal_noise(rng, 256, 1.8), S)
        low2 = _upsample_periodic(_fractal_noise(rng, 256, 2.0), S)
        mid = _upsample_periodic(_fractal_noise(rng, 512, 1.2), S)
        warp_e = 6.0 * _upsample_periodic(_fractal_noise(rng, 128, 2.0), S)
        warp_n = 6.0 * _upsample_periodic(_fractal_noise(rng, 128, 2.0), S)
        fine = rng.standard_normal((S, S)).astype(np.float32)

        # Agricultural parcels with field stripes
        cell = P / 16.0
        ncell = 16
        we, wn = east + warp_e, north + warp_n
        cx = np.floor(we / cell).astype(np.int64) % ncell
        cy = np.floor(wn / cell).astype(np.int64) % ncell
        colors = self.PALETTE[rng.integers(0, len(self.PALETTE), size=(ncell, ncell))]
        colors *= rng.uniform(0.9, 1.1, size=(ncell, ncell, 1)).astype(np.float32)
        orient = rng.integers(0, 2, size=(ncell, ncell)).astype(bool)
        spacing = rng.uniform(2.5, 5.0, size=(ncell, ncell)).astype(np.float32)
        img = colors[cy, cx]
        along = np.where(orient[cy, cx], we, wn)
        stripes = 1.0 + 0.07 * np.sin(2.0 * np.pi * along / spacing[cy, cx])
        img *= (stripes * (1.0 + 0.07 * mid) * (1.0 + 0.03 * fine))[..., None]

        # Farm tracks along parcel borders
        fe = np.abs(((we / cell) + 0.5) % 1.0 - 0.5) * cell
        fn = np.abs(((wn / cell) + 0.5) % 1.0 - 0.5) * cell
        track = np.minimum(fe, fn) < 1.2
        img[track] = np.array([156, 140, 108], np.float32) * (1.0 + 0.05 * fine[track])[:, None]

        # Forest and water
        forest = low > 1.0
        canopy = 0.75 + 0.18 * np.clip(fine, -2, 2) + 0.12 * mid
        img[forest] = np.array([50, 82, 46], np.float32) * canopy[forest][:, None]
        water = low2 < -1.6
        img[water] = np.array([58, 88, 118], np.float32) * (1.0 + 0.04 * mid[water])[:, None]

        # Roads: one north-south and one east-west road per tile
        road_e = -0.29 * P + 15.0 * np.sin(2 * np.pi * north / P)
        road_n = 0.21 * P + 10.0 * np.sin(2 * np.pi * east / P)
        de = np.abs(((east - road_e) / P + 0.5) % 1.0 - 0.5) * P
        dn = np.abs(((north - road_n) / P + 0.5) % 1.0 - 0.5) * P
        asphalt = np.array([86, 86, 90], np.float32)
        img[de < 4.0] = asphalt
        img[dn < 4.0] = asphalt
        dash_ns = (de < 0.3) & ((north % 12.0) < 6.0)
        dash_ew = (dn < 0.3) & ((east % 12.0) < 6.0)
        img[dash_ns | dash_ew] = (230, 230, 225)

        # Village at the road crossing
        self._buildings(img, rng, (-0.29 * P, 0.21 * P))

        # Survey grid
        if grid:
            ge = np.abs(((east / grid) + 0.5) % 1.0 - 0.5) * grid < r * 0.5
            gn = np.abs(((north / grid) + 0.5) % 1.0 - 0.5) * grid < r * 0.5
            img[ge | gn] *= 0.78

        # Target marker at the origin (point of interest of the default scenarios)
        if marker:
            rad = np.hypot(east, north)
            img[(rad > 11.0) & (rad < 12.5)] = (245, 245, 245)
            cross = ((np.abs(east) < 0.6) | (np.abs(north) < 0.6)) & (rad < 20.0) & (rad > 3.0)
            img[cross] = (245, 245, 245)
            img[rad < 1.8] = (220, 40, 40)

        return np.clip(img, 0, 255).astype(np.uint8)

    def _buildings(self, img: np.ndarray, rng: np.random.Generator, center_en: tuple[float, float]) -> None:
        S, r = self.size, self.mpp
        roofs = np.array([[150, 72, 56], [126, 124, 128], [92, 90, 96], [168, 98, 70], [110, 60, 50]], np.float32)
        ce, cn = center_en
        for _ in range(70):
            e = ce + rng.uniform(-140, 140)
            n = cn + rng.uniform(-140, 140)
            if abs(e - ce) < 10 or abs(n - cn) < 10:
                continue  # keep the roads free
            w, h = rng.uniform(8, 22), rng.uniform(8, 18)
            j0 = int((e - w / 2) / r + S / 2)
            j1 = int((e + w / 2) / r + S / 2)
            i0 = int(S / 2 - (n + h / 2) / r)
            i1 = int(S / 2 - (n - h / 2) / r)
            if not (0 <= i0 < i1 < S - 8 and 0 <= j0 < j1 < S - 8):
                continue
            off = int(2.5 / r)
            img[i0 + off : i1 + off, j0 + off : j1 + off] *= 0.55  # shadow towards south-east
            color = roofs[rng.integers(0, len(roofs))] * rng.uniform(0.9, 1.1)
            img[i0:i1, j0:j1] = color
            mid = (j0 + j1) // 2
            img[i0:i1, mid : mid + 1] *= 0.8  # roof ridge


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------


class Renderer:
    SKY_HORIZON = np.array([196, 206, 214], np.float32)
    SKY_ZENITH = np.array([92, 138, 196], np.float32)

    def __init__(self, width: int, height: int, texture: GroundTexture | None = None, *,
                 hud: bool = True, minimap: bool = True, path_ne: np.ndarray | None = None,
                 poi_ne: Sequence[float] | None = None, visibility_m: float = 4000.0,
                 font_path: str | None = None, title: str = "DRONESIM", threads: int | None = None) -> None:
        self.width = int(width)
        self.height = int(height)
        self.texture = texture or GroundTexture()
        self.visibility = float(visibility_m)
        self._u = (((np.arange(self.width) + 0.5) - self.width / 2) / (self.width / 2)).astype(np.float32)
        self._v = (((np.arange(self.height) + 0.5) - self.height / 2) / (self.height / 2)).astype(np.float32)
        self.overlay = Overlay(self.width, self.height, hud=hud, minimap=minimap, path_ne=path_ne, poi_ne=poi_ne,
                               font_path=font_path, title=title)
        if threads is None:
            threads = min(4, os.cpu_count() or 1)
        threads = max(1, int(threads))
        edges = np.linspace(0, self.height, threads + 1).astype(int)
        self._bands = [(int(a), int(b)) for a, b in zip(edges[:-1], edges[1:]) if b > a]
        self._pool = ThreadPoolExecutor(threads, thread_name_prefix="render") if threads > 1 else None

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None

    # -- scene ---------------------------------------------------------------

    def render_scene(self, state: FrameState) -> np.ndarray:
        img = np.empty((self.height, self.width, 3), np.uint8)
        bands = self._bands
        if self._pool is None or len(bands) == 1:
            for r0, r1 in bands:
                self._render_rows(state, r0, r1, img)
        else:
            list(self._pool.map(lambda b: self._render_rows(state, b[0], b[1], img), bands))
        return img

    def _render_rows(self, state: FrameState, r0: int, r1: int, out: np.ndarray) -> None:
        W = self.width
        cam = state.camera
        R = state.r_cam_to_ned.astype(np.float32)
        X = self._u * np.float32(cam.tan_half_h)
        Y = self._v[r0:r1] * np.float32(cam.tan_half_v)
        dN = R[0, 0] + R[0, 1] * X[None, :] + R[0, 2] * Y[:, None]
        dE = R[1, 0] + R[1, 1] * X[None, :] + R[1, 2] * Y[:, None]
        dD = R[2, 0] + R[2, 1] * X[None, :] + R[2, 2] * Y[:, None]
        eps = np.float32(1e-4)
        ground = dD > eps
        alt = np.float32(state.altitude_agl)
        s = alt / np.maximum(dD, eps)
        gN = np.float32(state.position_ned[0]) + s * dN
        gE = np.float32(state.position_ned[1]) + s * dE

        # Per-row level of detail and haze, sampled in the centre column.
        # (The gimbal never rolls the camera, so the horizon is horizontal.)
        c = W // 2
        norm_c = np.sqrt(dN[:, c] ** 2 + dE[:, c] ** 2 + dD[:, c] ** 2)
        dist = s[:, c] * norm_c
        sin_graze = np.clip(dD[:, c] / norm_c, 0.02, 1.0)
        pix_angle = 2.0 * cam.tan_half_h / W
        footprint = dist * pix_angle / np.sqrt(sin_graze)
        tex = self.texture
        nlev = len(tex.levels)
        level = np.clip(np.floor(np.log2(np.maximum(footprint / tex.mpp, 1.0))), 0, nlev - 1).astype(int)
        haze = 1.0 - np.exp(-dist / self.visibility)
        haze[~ground[:, c]] = 1.0

        n = r1 - r0
        img = np.empty((n, W, 3), np.uint8)
        row = 0
        while row < n:
            lvl = level[row]
            end = row + 1
            while end < n and level[end] == lvl:
                end += 1
            t = tex.levels[lvl]
            size = t.shape[0]
            inv = np.float32(1.0 / (tex.mpp * (1 << lvl)))
            jj = (np.floor(gE[row:end] * inv).astype(np.int32) + size // 2) & (size - 1)
            ii = (size // 2 - 1 - np.floor(gN[row:end] * inv).astype(np.int32)) & (size - 1)
            img[row:end] = t[ii, jj]
            row = end

        # Atmospheric haze towards the horizon colour
        f = (haze * 256).astype(np.int16)[:, None, None]
        hz = self.SKY_HORIZON.astype(np.int16)[None, None, :]
        img = (img + (((hz - img.astype(np.int16)) * f) >> 8)).astype(np.uint8)

        # Sky
        sky = ~ground
        if sky.any():
            norm = np.sqrt(dN * dN + dE * dE + dD * dD)
            sin_el = np.clip(-dD / norm, 0.0, 1.0)
            tt = np.clip(sin_el / 0.45, 0.0, 1.0) ** 0.7
            sky_col = (self.SKY_HORIZON[None, None, :] * (1 - tt[..., None])
                       + self.SKY_ZENITH[None, None, :] * tt[..., None])
            img[sky] = sky_col[sky].astype(np.uint8)
        out[r0:r1] = img

    def render(self, state: FrameState) -> np.ndarray:
        return self.overlay.apply(self.render_scene(state), state)
