"""Scenario definition (flight path, gimbal, lens) and loading from TOML."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field, fields, replace
from importlib import resources
from pathlib import Path as FsPath
from typing import Any

import numpy as np

from .geo import LocalFrame
from .trajectory import Figure8Path, OrbitPath, Path, WaypointPath

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib


class ScenarioError(ValueError):
    pass


@dataclass
class Origin:
    lat: float = 52.4736  # Tempelhofer Feld, Berlin
    lon: float = 13.4010
    ground_altitude_msl: float = 50.0


@dataclass
class PathSpec:
    type: str = "orbit"  # orbit | figure8 | waypoints
    altitude_agl: float = 100.0
    center: Any = field(default_factory=lambda: {"north": 0.0, "east": 0.0})
    radius: float = 150.0
    clockwise: bool = True
    width: float = 500.0
    height: float = 200.0
    rotation_deg: float = 0.0
    waypoints: list = field(default_factory=list)


@dataclass
class GimbalSpec:
    mode: str = "poi"  # poi | fixed
    poi: Any = field(default_factory=lambda: {"north": 0.0, "east": 0.0, "altitude_agl": 0.0})
    azimuth_deg: float = 0.0  # fixed mode: relative to platform heading
    elevation_deg: float = -45.0  # fixed mode: world-stabilised, negative = down
    pan_amplitude_deg: float = 0.0
    pan_cycles: int = 1  # per loop, keeps the loop seamless


@dataclass
class LensSpec:
    hfov_deg: float = 45.0
    zoom_min_hfov_deg: float | None = None
    zoom_max_hfov_deg: float | None = None
    zoom_cycles: int = 1  # per loop


@dataclass
class MetadataSpec:
    mission_id: str = "DRONESIM"
    platform_designation: str = "DroneSim Quad"
    image_source_sensor: str = "EO"


@dataclass
class SceneSpec:
    """What the camera sees: synthetic landscape or real geodata (3D, OpenGL)."""

    type: str = "procedural"  # procedural | geo
    provider: str = "sachsen-anhalt"
    extent_m: float = 900.0  # half width of the loaded area around the origin
    ortho_fine_extent_m: float = 350.0
    ortho_fine_mpp: float = 0.2
    ortho_coarse_mpp: float = 1.0
    terrain_mesh_m: float = 4.0
    buildings: bool = True
    sun_azimuth_deg: float = 200.0
    sun_elevation_deg: float = 45.0
    visibility_m: float = 5000.0


@dataclass
class Scenario:
    name: str = "orbit"
    description: str = ""
    speed_mps: float = 10.0
    loop_duration_s: float | None = None
    heading: Any = "track"  # track | poi | fixed angle in degrees
    drag_per_s: float = 0.08
    origin: Origin = field(default_factory=Origin)
    path: PathSpec = field(default_factory=PathSpec)
    gimbal: GimbalSpec = field(default_factory=GimbalSpec)
    lens: LensSpec = field(default_factory=LensSpec)
    metadata: MetadataSpec = field(default_factory=MetadataSpec)
    scene: SceneSpec = field(default_factory=SceneSpec)

    # -- construction --------------------------------------------------------

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Scenario":
        sections = {"origin": Origin, "path": PathSpec, "gimbal": GimbalSpec, "lens": LensSpec,
                    "metadata": MetadataSpec, "scene": SceneSpec}
        kwargs: dict[str, Any] = {}
        top = {f.name for f in fields(cls)}
        for key, value in data.items():
            if key not in top:
                raise ScenarioError(f"unknown scenario key: {key!r}")
            if key in sections:
                if not isinstance(value, dict):
                    raise ScenarioError(f"[{key}] must be a table")
                allowed = {f.name for f in fields(sections[key])}
                unknown = set(value) - allowed
                if unknown:
                    raise ScenarioError(f"unknown key(s) in [{key}]: {', '.join(sorted(unknown))}")
                kwargs[key] = sections[key](**value)
            else:
                kwargs[key] = value
        scenario = cls(**kwargs)
        scenario.validate()
        return scenario

    @classmethod
    def from_toml(cls, path: str | FsPath) -> "Scenario":
        with open(path, "rb") as fh:
            return cls.from_dict(tomllib.load(fh))

    def validate(self) -> None:
        if self.path.type not in ("orbit", "figure8", "waypoints"):
            raise ScenarioError(f"unknown path type {self.path.type!r}")
        if self.gimbal.mode not in ("poi", "fixed"):
            raise ScenarioError(f"unknown gimbal mode {self.gimbal.mode!r}")
        if not (isinstance(self.heading, (int, float)) or self.heading in ("track", "poi")):
            raise ScenarioError("heading must be 'track', 'poi' or an angle in degrees")
        if self.speed_mps <= 0 and not self.loop_duration_s:
            raise ScenarioError("speed_mps must be > 0")
        if self.path.altitude_agl <= 0:
            raise ScenarioError("path.altitude_agl must be > 0")
        if not 1.0 <= self.lens.hfov_deg <= 170.0:
            raise ScenarioError("lens.hfov_deg must be within 1..170")
        zmin, zmax = self.lens.zoom_min_hfov_deg, self.lens.zoom_max_hfov_deg
        if (zmin is None) != (zmax is None):
            raise ScenarioError("set both zoom_min_hfov_deg and zoom_max_hfov_deg, or neither")
        if zmin is not None and not 1.0 <= zmin <= zmax <= 170.0:
            raise ScenarioError("zoom range must satisfy 1 <= min <= max <= 170")
        if self.path.type == "waypoints" and len(self.path.waypoints) < 3:
            raise ScenarioError("a waypoint path needs at least 3 waypoints")
        if self.scene.type not in ("procedural", "geo"):
            raise ScenarioError(f"unknown scene type {self.scene.type!r} (procedural | geo)")
        if self.scene.extent_m < 100:
            raise ScenarioError("scene.extent_m must be at least 100")

    def with_overrides(self, **overrides: Any) -> "Scenario":
        """Return a copy with dotted overrides, e.g. ``{"path.altitude_agl": 80}``."""
        s = replace(self, origin=replace(self.origin), path=replace(self.path), gimbal=replace(self.gimbal),
                    lens=replace(self.lens), metadata=replace(self.metadata), scene=replace(self.scene))
        for key, value in overrides.items():
            if value is None:
                continue
            target: Any = s
            parts = key.split(".")
            for part in parts[:-1]:
                target = getattr(target, part)
            if not hasattr(target, parts[-1]):
                raise ScenarioError(f"unknown scenario field {key!r}")
            setattr(target, parts[-1], value)
        s.validate()
        return s

    # -- geometry ------------------------------------------------------------

    def local_frame(self) -> LocalFrame:
        return LocalFrame(self.origin.lat, self.origin.lon, self.origin.ground_altitude_msl)

    def build_path(self, frame: LocalFrame) -> Path:
        p = self.path
        if p.type == "orbit":
            c = resolve_point(p.center, frame, p.altitude_agl)
            return OrbitPath((c[0], c[1]), p.radius, p.altitude_agl, p.clockwise)
        if p.type == "figure8":
            c = resolve_point(p.center, frame, p.altitude_agl)
            return Figure8Path((c[0], c[1]), p.width, p.height, p.altitude_agl, p.rotation_deg)
        pts = np.array([resolve_point(w, frame, p.altitude_agl) for w in p.waypoints])
        return WaypointPath(pts)

    def poi_ned(self, frame: LocalFrame) -> np.ndarray:
        return resolve_point(self.gimbal.poi, frame, 0.0)


def resolve_point(spec: Any, frame: LocalFrame, default_altitude_agl: float) -> np.ndarray:
    """Point given as ``{north, east}``, ``{lat, lon}`` or ``[north, east(, altitude_agl)]`` -> NED."""
    if isinstance(spec, (list, tuple)):
        if len(spec) not in (2, 3):
            raise ScenarioError(f"point must be [north, east] or [north, east, altitude_agl]: {spec!r}")
        alt = spec[2] if len(spec) == 3 else default_altitude_agl
        return np.array([float(spec[0]), float(spec[1]), -float(alt)])
    if isinstance(spec, dict):
        alt = float(spec.get("altitude_agl", default_altitude_agl))
        if "lat" in spec and "lon" in spec:
            ned = frame.from_geodetic(float(spec["lat"]), float(spec["lon"]))
            return np.array([ned[0], ned[1], -alt])
        if "north" in spec and "east" in spec:
            return np.array([float(spec["north"]), float(spec["east"]), -alt])
    raise ScenarioError(f"cannot interpret point {spec!r}")


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


def preset_names() -> list[str]:
    files = resources.files("dronesim").joinpath("scenarios")
    return sorted(f.name[:-5] for f in files.iterdir() if f.name.endswith(".toml"))


def load_preset(name: str) -> Scenario:
    res = resources.files("dronesim").joinpath("scenarios", f"{name}.toml")
    if not res.is_file():
        raise ScenarioError(f"unknown scenario {name!r} (available: {', '.join(preset_names())})")
    return Scenario.from_dict(tomllib.loads(res.read_text(encoding="utf-8")))


def load_scenario(name_or_path: str) -> Scenario:
    """Load a preset by name or a scenario TOML file by path."""
    if name_or_path.endswith(".toml") or FsPath(name_or_path).is_file():
        return Scenario.from_toml(name_or_path)
    return load_preset(name_or_path)
