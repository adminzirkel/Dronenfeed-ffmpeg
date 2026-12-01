"""Download and cache official open geodata of Saxony-Anhalt (LVermGeo ST).

* Digital orthophotos DOP20 (20 cm) via WMS
* Digital terrain model DGM1 (1 m) via WCS
* 3D building model LoD2 (CityGML, 2 x 2 km tiles) via the portal's tile download

All data: "© GeoBasis-DE / LVermGeo ST", licence Datenlizenz Deutschland –
Namensnennung – Version 2.0 (www.govdata.de/dl-de/by-2-0). Everything is
downloaded once and cached (``DRONESIM_CACHE`` or the user cache directory).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image

USER_AGENT = "dronesim/0.1 (drone feed simulator)"

ATTRIBUTION = "© GeoBasis-DE / LVermGeo ST, dl-de/by-2-0 (Daten verändert)"
LICENSE_URL = "https://www.govdata.de/dl-de/by-2-0"


class GeodataError(RuntimeError):
    pass


def default_cache_dir() -> Path:
    env = os.environ.get("DRONESIM_CACHE")
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "dronesim" / "cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "dronesim"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "dronesim"


@dataclass(frozen=True)
class UtmBox:
    """Axis-aligned box in UTM metres (easting/northing)."""

    e_min: float
    n_min: float
    e_max: float
    n_max: float

    @property
    def width(self) -> float:
        return self.e_max - self.e_min

    @property
    def height(self) -> float:
        return self.n_max - self.n_min

    def snapped(self, step: float) -> "UtmBox":
        return UtmBox(
            np.floor(self.e_min / step) * step, np.floor(self.n_min / step) * step,
            np.ceil(self.e_max / step) * step, np.ceil(self.n_max / step) * step,
        )

    def key(self) -> str:
        return f"{self.e_min:.1f}_{self.n_min:.1f}_{self.e_max:.1f}_{self.n_max:.1f}"


class SachsenAnhalt:
    """Data provider for the open geodata of the LVermGeo Sachsen-Anhalt."""

    name = "sachsen-anhalt"
    utm_zone = 32
    attribution = ATTRIBUTION

    WMS_URL = "https://www.geodatenportal.sachsen-anhalt.de/wss/service/ST_LVermGeo_DOP_WMS_OpenData/guest"
    DOP_LAYER = "lsa_lvermgeo_dop20_2"
    WCS_URL = "https://www.geodatenportal.sachsen-anhalt.de/ows_WCS_ST_DGM1"
    LOD2_PAGE = "https://www.geodatenportal.sachsen-anhalt.de/gfds/de/gdp-download-lod2.html"
    LOD2_PREPARE = "https://www.geodatenportal.sachsen-anhalt.de/gfds/de/mod/4,1965,501/ajax/1/prepare/?items={id}&format=zip"
    MAX_WMS_PIXELS = 4000
    WCS_TILE_M = 1000

    def __init__(self, cache_dir: Path | None = None, *, log: Callable[[str], None] | None = None,
                 timeout: float = 180.0) -> None:
        self.cache = Path(cache_dir or default_cache_dir()) / self.name
        self.cache.mkdir(parents=True, exist_ok=True)
        self.log = log or (lambda msg: print(f"[dronesim] {msg}", file=sys.stderr, flush=True))
        self.timeout = timeout

    # -- HTTP --------------------------------------------------------------------

    def _get(self, url: str, retries: int = 3) -> bytes:
        last: Exception | None = None
        for attempt in range(retries):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.read()
            except OSError as exc:  # URLError, HTTPError, timeouts
                last = exc
                time.sleep(2.0 * (attempt + 1))
        raise GeodataError(f"Download fehlgeschlagen: {url.split('?')[0]} ({last})")

    def _cached(self, kind: str, url: str, suffix: str) -> bytes:
        path = self.cache / kind / (hashlib.sha1(url.encode()).hexdigest()[:20] + suffix)
        if path.is_file():
            return path.read_bytes()
        data = self._get(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
        return data

    # -- orthophotos -------------------------------------------------------------

    def wms_url(self, box: UtmBox, width: int, height: int) -> str:
        params = {
            "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "LAYERS": self.DOP_LAYER, "STYLES": "",
            "CRS": f"EPSG:258{self.utm_zone}", "BBOX": f"{box.e_min:.2f},{box.n_min:.2f},{box.e_max:.2f},{box.n_max:.2f}",
            "WIDTH": str(width), "HEIGHT": str(height), "FORMAT": "image/jpeg",
        }
        return self.WMS_URL + "?" + urllib.parse.urlencode(params)

    def orthophoto(self, box: UtmBox, mpp: float) -> np.ndarray:
        """RGB image covering ``box`` (row 0 = north edge) at ``mpp`` metres per pixel."""
        width = int(round(box.width / mpp))
        height = int(round(box.height / mpp))
        out = np.zeros((height, width, 3), np.uint8)
        step = self.MAX_WMS_PIXELS
        tiles = [(r, c) for r in range(0, height, step) for c in range(0, width, step)]
        self.log(f"Luftbilder DOP20: {box.width:.0f} x {box.height:.0f} m, {mpp:g} m/Pixel ({len(tiles)} Abruf(e))")
        for r, c in tiles:
            h = min(step, height - r)
            w = min(step, width - c)
            tile_box = UtmBox(box.e_min + c * mpp, box.n_max - (r + h) * mpp,
                              box.e_min + (c + w) * mpp, box.n_max - r * mpp)
            data = self._cached("dop", self.wms_url(tile_box, w, h), ".jpg")
            try:
                img = Image.open(io.BytesIO(data)).convert("RGB")
            except OSError:
                raise GeodataError(f"WMS lieferte kein Bild: {data[:200]!r}") from None
            out[r : r + h, c : c + w] = np.asarray(img)[:h, :w]
        return out

    # -- terrain -------------------------------------------------------------------

    def wcs_url(self, box: UtmBox) -> str:
        return (f"{self.WCS_URL}?SERVICE=WCS&VERSION=2.0.1&REQUEST=GetCoverage&COVERAGEID=Coverage1"
                f"&FORMAT=image/tiff&SUBSET=x({box.e_min:.0f},{box.e_max:.0f})&SUBSET=y({box.n_min:.0f},{box.n_max:.0f})")

    @staticmethod
    def extract_tiff(data: bytes) -> bytes:
        """The WCS answers with multipart/related (GML + TIFF); return the TIFF part."""
        if data[:4] in (b"II*\x00", b"MM\x00*"):
            return data
        m = re.search(rb"--([^\r\n]+)\r?\n", data)
        if not m:
            raise GeodataError("unerwartete WCS-Antwort")
        for part in data.split(b"--" + m.group(1)):
            head, sep, body = part.partition(b"\r\n\r\n")
            if not sep:
                head, sep, body = part.partition(b"\n\n")
            if b"image/tiff" in head.lower():
                return body.rstrip(b"\r\n")
        raise GeodataError(f"WCS-Antwort enthält kein TIFF: {data[:300]!r}")

    def terrain(self, box: UtmBox) -> tuple[np.ndarray, UtmBox]:
        """DGM1 heights (DHHN2016, metres) on a 1 m grid and the (1 m snapped) box they cover.

        Row 0 = north edge, pixel centres at +0.5 m.
        """
        box = box.snapped(1.0)
        width, height = int(box.width), int(box.height)
        out = np.zeros((height, width), np.float32)
        t = self.WCS_TILE_M
        tiles = [(r, c) for r in range(0, height, t) for c in range(0, width, t)]
        self.log(f"Geländemodell DGM1: {box.width:.0f} x {box.height:.0f} m ({len(tiles)} Abruf(e))")
        for r, c in tiles:
            h = min(t, height - r)
            w = min(t, width - c)
            tile_box = UtmBox(box.e_min + c, box.n_max - r - h, box.e_min + c + w, box.n_max - r)
            tiff = self.extract_tiff(self._cached("dgm", self.wcs_url(tile_box), ".bin"))
            arr = np.asarray(Image.open(io.BytesIO(tiff)), dtype=np.float32)
            if arr.shape != (h, w):
                raise GeodataError(f"DGM-Kachel hat Größe {arr.shape}, erwartet {(h, w)}")
            out[r : r + h, c : c + w] = arr
        out[(out < -500) | (out > 5000)] = np.nan
        if np.isnan(out).any():
            out[np.isnan(out)] = np.nanmedian(out)
        return out, box

    # -- LoD2 buildings ------------------------------------------------------------

    def lod2_index(self) -> list[dict]:
        path = self.cache / "lod2_tiles.json"
        if path.is_file() and time.time() - path.stat().st_mtime < 180 * 86400:
            return json.loads(path.read_text())
        self.log("Lade Kachelübersicht der LoD2-Gebäudemodelle ...")
        page = self._get(self.LOD2_PAGE).decode("utf-8", errors="replace")
        m = re.search(r"MapDownloadSelector\(\s*'mapdownloader_content',\s*'(\{.*?\})'\s*,", page, re.S)
        if not m:
            raise GeodataError("Kachelübersicht der LoD2-Downloadseite nicht gefunden (Seite geändert?)")
        tiles = []
        for f in json.loads(m.group(1))["features"]:
            e0, n0, e1, n1 = f["geometry"]["bbox"]
            zone_prefix = self.utm_zone * 1_000_000
            tiles.append({"id": f["properties"]["id"], "label": f["properties"]["label"],
                          "bbox": [e0 - zone_prefix, n0, e1 - zone_prefix, n1]})
        path.write_text(json.dumps(tiles))
        return tiles

    def lod2_files(self, box: UtmBox) -> list[Path]:
        """ZIP archives (CityGML inside) of all LoD2 tiles intersecting ``box`` (downloaded on demand)."""
        files = []
        for tile in self.lod2_index():
            e0, n0, e1, n1 = tile["bbox"]
            if e1 <= box.e_min or e0 >= box.e_max or n1 <= box.n_min or n0 >= box.n_max:
                continue
            target = self.cache / "lod2" / f"{tile['label']}.zip"
            if not target.is_file():
                self.log(f"Lade 3D-Gebäudemodell LoD2, Kachel {tile['label']} ...")
                link = self._get(self.LOD2_PREPARE.format(id=tile["id"])).decode().strip()
                if not link.startswith("http"):
                    raise GeodataError(f"LoD2-Download nicht möglich: {link[:200]}")
                data = self._get(link)
                try:
                    with zipfile.ZipFile(io.BytesIO(data)) as zf:
                        if not any(n.lower().endswith(".gml") for n in zf.namelist()):
                            raise GeodataError(f"LoD2-Kachel {tile['label']} enthält keine CityGML-Datei")
                except zipfile.BadZipFile:
                    raise GeodataError(f"LoD2-Kachel {tile['label']}: ungültiges ZIP-Archiv") from None
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".part")
                tmp.write_bytes(data)
                tmp.replace(target)
            files.append(target)
        return files


PROVIDERS = {SachsenAnhalt.name: SachsenAnhalt}


def get_provider(name: str, cache_dir: Path | None = None, **kw):
    try:
        return PROVIDERS[name](cache_dir, **kw)
    except KeyError:
        raise GeodataError(f"unbekannter Geodaten-Anbieter {name!r} (verfügbar: {', '.join(PROVIDERS)})") from None
