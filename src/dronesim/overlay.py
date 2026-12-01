"""Burned-in OSD: telemetry text, crosshair, minimap with the projected view cone."""

from __future__ import annotations

import math
from pathlib import Path as FsPath
from typing import Callable, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .sim import FrameState

_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
    "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
    "/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Menlo.ttc",
    "C:/Windows/Fonts/consola.ttf",
)


def load_font(size: int, path: str | None = None) -> ImageFont.ImageFont:
    for candidate in ([path] if path else []) + list(_FONT_CANDIDATES):
        if candidate and FsPath(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


#: (north grid, east grid) in metres -> RGB uint8 image of the same shape
BackgroundFn = Callable[[np.ndarray, np.ndarray], np.ndarray]


class Overlay:
    def __init__(self, width: int, height: int, *, hud: bool = True, minimap: bool = True,
                 path_ne: np.ndarray | None = None, poi_ne: Sequence[float] | None = None,
                 font_path: str | None = None, title: str = "DRONESIM", attribution: str | None = None,
                 minimap_background: BackgroundFn | None = None) -> None:
        self.width = int(width)
        self.height = int(height)
        self.hud = hud
        self.minimap = minimap and path_ne is not None
        self.title = title
        self.attribution = attribution
        scale = self.height / 720.0
        self._scale = scale
        self._font = load_font(max(10, int(round(17 * scale))), font_path)
        self._font_small = load_font(max(9, int(round(13 * scale))), font_path)
        self.poi_ne = None if poi_ne is None else (float(poi_ne[0]), float(poi_ne[1]))
        self._mm_bg: Image.Image | None = None
        if self.minimap:
            self._setup_minimap(np.asarray(path_ne, dtype=float), minimap_background)

    @property
    def enabled(self) -> bool:
        return self.hud or self.minimap or bool(self.attribution)

    def apply(self, img: np.ndarray, state: FrameState) -> np.ndarray:
        if not self.enabled:
            return img
        img = np.ascontiguousarray(img)
        if not img.flags.writeable:
            img = img.copy()
        texts = self._hud_layout(state) if self.hud else []
        if self.attribution:
            texts.append(self._attribution_item())
        for x0, y0, x1, y1 in (self._text_box(t) for t in texts):
            region = img[max(0, y0):y1, max(0, x0):x1]
            region >>= 1  # darken the background behind the text by 50 %
        pil = Image.fromarray(img)
        if self.minimap:
            self._draw_minimap(pil, state)
        d = ImageDraw.Draw(pil)
        for x, y, text, font, _ in texts:
            d.text((x, y), text, font=font, fill=(235, 255, 235))
        if self.hud:
            self._draw_crosshair(d)
        return np.asarray(pil)

    # -- text ----------------------------------------------------------------

    def _text_size(self, text: str, font) -> tuple[int, int, int, int]:
        return font.getbbox(text)

    def _text_box(self, item) -> tuple[int, int, int, int]:
        x, y, text, font, _ = item
        bx0, by0, bx1, _ = self._text_size(text, font)
        m = int(4 * self._scale)
        y0 = y + by0 - m
        # Boxes are exactly one line high, so stacked lines tile without overlap.
        return x + bx0 - m, y0, x + bx1 + m, y0 + int(24 * self._scale)

    def _attribution_item(self):
        sc = self._scale
        pad = int(14 * sc)
        bx = self._text_size(self.attribution, self._font_small)
        y = self.height - pad - int(48 * sc) if self.hud else self.height - pad - int(24 * sc)
        return (self.width - pad - (bx[2] - bx[0]), y, self.attribution, self._font_small, True)

    def _hud_layout(self, st: FrameState) -> list[tuple[int, int, str, object, bool]]:
        W, H = self.width, self.height
        sc = self._scale
        pad = int(14 * sc)
        lh = int(24 * sc)
        lat = st.platform.latitude
        lon = st.platform.longitude
        ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
        ts = st.timestamp_iso.replace("T", " ")[:23] + " UTC"
        top = [
            f"{self.title}  KLV ST0601   {ts}",
            f"POS {abs(lat):10.6f}{ns}  {abs(lon):11.6f}{ew}",
            f"ALT {st.platform.altitude_msl:7.1f} m MSL  {st.altitude_agl:6.1f} m AGL  GS {st.ground_speed:5.1f} m/s",
            f"HDG {st.heading:05.1f}  PIT {st.pitch:+05.1f}  ROL {st.roll:+05.1f}",
        ]
        if st.frame_center is not None:
            fc = st.frame_center
            tgt = (f"TGT {abs(fc.latitude):10.6f}{'N' if fc.latitude >= 0 else 'S'}  "
                   f"{abs(fc.longitude):11.6f}{'E' if fc.longitude >= 0 else 'W'}  RNG {st.slant_range:6.1f} m")
        else:
            tgt = "TGT ---  (Blick ueber Horizont)"
        bottom = [
            f"CAM AZ {st.camera_azimuth:05.1f}  EL {st.camera_elevation:+05.1f}   "
            f"REL AZ {st.sensor_rel_azimuth:05.1f} EL {st.sensor_rel_elevation:+05.1f} RL {st.sensor_rel_roll:05.1f}",
            f"FOV {st.hfov:5.1f} x {st.vfov:5.1f} deg",
            tgt,
        ]
        items = [(pad, pad + i * lh, t, self._font, False) for i, t in enumerate(top)]
        y0 = H - pad - len(bottom) * lh
        items += [(pad, y0 + i * lh, t, self._font, False) for i, t in enumerate(bottom)]
        info = f"LOOP {st.loop_index}  FRM {st.loop_frame:05d}/{st.frames_per_loop:05d}"
        bx = self._text_size(info, self._font_small)
        items.append((W - pad - (bx[2] - bx[0]), H - pad - lh, info, self._font_small, True))
        return items

    def _draw_crosshair(self, d: ImageDraw.ImageDraw) -> None:
        sc = self._scale
        cx, cy = self.width // 2, self.height // 2
        g, L = int(8 * sc), int(26 * sc)
        lw = max(1, int(2 * sc))
        for seg in ((cx - L, cy, cx - g, cy), (cx + g, cy, cx + L, cy),
                    (cx, cy - L, cx, cy - g), (cx, cy + g, cx, cy + L)):
            d.line(seg, fill=(0, 0, 0), width=lw + 2)
            d.line(seg, fill=(235, 255, 235), width=lw)

    # -- minimap -------------------------------------------------------------

    def _setup_minimap(self, path_ne: np.ndarray, background: BackgroundFn | None) -> None:
        size = int(round(self.height * 0.30))
        pts = path_ne[:, :2]
        if self.poi_ne is not None:
            pts = np.vstack([pts, [self.poi_ne]])
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        altitude = float(max(1.0, -path_ne[:, 2].min())) if path_ne.shape[1] > 2 else 100.0
        span = float(max(hi - lo)) + 3.0 * altitude + 50.0  # room for the view cone
        self._mm_size = size
        self._mm_center = (lo + hi) / 2.0
        self._mm_k = size / span
        self._mm_path = [self._mm_xy(p) for p in path_ne[:, :2]]
        if background is not None:
            px = np.arange(size) + 0.5
            ee = self._mm_center[1] + (px[None, :] - size / 2.0) / self._mm_k
            nn = self._mm_center[0] - (px[:, None] - size / 2.0) / self._mm_k
            rgb = background(np.broadcast_to(nn, (size, size)), np.broadcast_to(ee, (size, size)))
            dim = (np.asarray(rgb, np.float32) * 0.7).astype(np.uint8)
            self._mm_bg = Image.fromarray(dim).convert("RGBA")
            self._mm_bg.putalpha(225)

    def _mm_xy(self, ne) -> tuple[float, float]:
        k, c, half = self._mm_k, self._mm_center, self._mm_size / 2.0
        return half + (float(ne[1]) - c[1]) * k, half - (float(ne[0]) - c[0]) * k

    def _draw_minimap(self, pil: Image.Image, st: FrameState) -> None:
        size = self._mm_size
        mm = self._mm_bg.copy() if self._mm_bg is not None else Image.new("RGBA", (size, size), (10, 16, 22, 150))
        d = ImageDraw.Draw(mm)
        d.rectangle((0, 0, size - 1, size - 1), outline=(220, 230, 220, 200))
        d.line(self._mm_path + [self._mm_path[0]], fill=(235, 235, 235, 170), width=1)
        drone = self._mm_xy(st.position_ned)
        if all(c is not None for c in st.corners_ned):
            poly = [self._mm_xy(c) for c in st.corners_ned]
            cone = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            od = ImageDraw.Draw(cone)
            for p in poly:  # projected view cone edges
                od.line((drone, p), fill=(0, 230, 255, 110), width=1)
            od.polygon(poly, fill=(0, 230, 255, 70), outline=(0, 240, 255, 230))
            mm.alpha_composite(cone)
        if st.frame_center_ned is not None:
            fc = self._mm_xy(st.frame_center_ned)
            d.line((drone, fc), fill=(255, 255, 0, 220), width=1)
        if self.poi_ne is not None:
            px, py = self._mm_xy(self.poi_ne)
            d.ellipse((px - 3, py - 3, px + 3, py + 3), fill=(255, 210, 0, 255))
        h = math.radians(st.heading)
        tri = []
        for ang, rad in ((0.0, 9.0), (2.5, 6.0), (-2.5, 6.0)):
            tri.append((drone[0] + rad * math.sin(h + ang), drone[1] - rad * math.cos(h + ang)))
        d.polygon(tri, fill=(255, 60, 60, 255), outline=(0, 0, 0, 255))
        d.text((size - 16, 4), "N", font=self._font_small, fill=(255, 255, 255, 230))
        pad = int(14 * self._scale)
        pil.paste(mm, (self.width - size - pad, pad), mm)
