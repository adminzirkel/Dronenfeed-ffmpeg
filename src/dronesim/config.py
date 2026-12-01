"""Configuration file (``config.toml``) for dronebridge: source, video, network, output modules."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

CONFIG_ENV = "DRONEBRIDGE_CONFIG"
CONFIG_NAME = "config.toml"


class ConfigError(ValueError):
    pass


@dataclass
class SourceConfig:
    type: str = "sim"  # Phase 3+: replay, dji_cloud, ...
    scenario: str = "havelberg"


@dataclass
class VideoConfig:
    width: int = 1280
    height: int = 720
    fps: float = 25.0
    bitrate: str = "4M"
    hud: bool = True
    msaa: int = 4


@dataclass
class NetworkConfig:
    #: bind address of all server outputs (RTSP, SRT listener, RTMP listener); 0.0.0.0 = all interfaces
    bind: str = "0.0.0.0"


@dataclass
class AppConfig:
    autostart: bool = True


@dataclass
class BridgeConfig:
    source: SourceConfig = field(default_factory=SourceConfig)
    video: VideoConfig = field(default_factory=VideoConfig)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    app: AppConfig = field(default_factory=AppConfig)
    outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    path: Path | None = None

    SECTIONS = {"source": SourceConfig, "video": VideoConfig, "network": NetworkConfig, "app": AppConfig}

    # -- construction --------------------------------------------------------------

    @classmethod
    def default(cls) -> "BridgeConfig":
        cfg = cls()
        cfg.outputs = default_outputs()
        return cfg

    @classmethod
    def from_dict(cls, data: dict[str, Any], path: Path | None = None) -> "BridgeConfig":
        cfg = cls.default()
        cfg.path = path
        for key, value in data.items():
            if key in cls.SECTIONS:
                if not isinstance(value, dict):
                    raise ConfigError(f"[{key}] muss eine Tabelle sein")
                section_cls = cls.SECTIONS[key]
                allowed = {f.name for f in fields(section_cls)}
                unknown = set(value) - allowed
                if unknown:
                    raise ConfigError(f"unbekannte Einträge in [{key}]: {', '.join(sorted(unknown))}")
                setattr(cfg, key, section_cls(**{**asdict(getattr(cfg, key)), **value}))
            elif key == "outputs":
                if not isinstance(value, dict):
                    raise ConfigError("[outputs] muss eine Tabelle sein")
                for name, opts in value.items():
                    if name not in cfg.outputs:
                        raise ConfigError(f"unbekannte Ausgabe [outputs.{name}] (verfügbar: {', '.join(cfg.outputs)})")
                    if not isinstance(opts, dict):
                        raise ConfigError(f"[outputs.{name}] muss eine Tabelle sein")
                    unknown = set(opts) - set(cfg.outputs[name])
                    if unknown:
                        raise ConfigError(f"unbekannte Einträge in [outputs.{name}]: {', '.join(sorted(unknown))}")
                    cfg.outputs[name].update(opts)
            else:
                raise ConfigError(f"unbekannter Abschnitt [{key}]")
        cfg.validate()
        return cfg

    @classmethod
    def load(cls, path: str | Path | None = None) -> "BridgeConfig":
        """Load ``path`` (or the default location). A missing default file yields the defaults."""
        explicit = path is not None
        p = Path(path) if path else default_config_path()
        if not p.is_file():
            if explicit:
                raise ConfigError(f"Konfigurationsdatei nicht gefunden: {p}")
            cfg = cls.default()
            cfg.path = p
            return cfg
        try:
            data = tomllib.loads(p.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{p}: {exc}") from None
        return cls.from_dict(data, p)

    def validate(self) -> None:
        if self.video.width < 16 or self.video.height < 16:
            raise ConfigError("[video] width/height zu klein")
        if not 0 < float(self.video.fps) <= 240:
            raise ConfigError("[video] fps muss zwischen 0 und 240 liegen")
        for name, opts in self.outputs.items():
            if not isinstance(opts.get("enabled", False), bool):
                raise ConfigError(f"[outputs.{name}] enabled muss true oder false sein")

    # -- saving --------------------------------------------------------------------

    def enabled_outputs(self) -> list[str]:
        return [name for name, opts in self.outputs.items() if opts.get("enabled")]

    def to_toml(self) -> str:
        lines = ["# dronebridge - Konfiguration (von der Anwendung gespeichert)", ""]
        for key in self.SECTIONS:
            lines.append(f"[{key}]")
            for k, v in asdict(getattr(self, key)).items():
                lines.append(f"{k} = {_toml_value(v)}")
            lines.append("")
        for name, opts in self.outputs.items():
            lines.append(f"[outputs.{name}]")
            for k, v in opts.items():
                lines.append(f"{k} = {_toml_value(v)}")
            lines.append("")
        return "\n".join(lines)

    def save(self, path: str | Path | None = None) -> Path:
        p = Path(path or self.path or default_config_path())
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(self.to_toml(), encoding="utf-8")
        tmp.replace(p)
        self.path = p
        return p


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise ConfigError(f"Wert kann nicht gespeichert werden: {v!r}")


def default_outputs() -> dict[str, dict[str, Any]]:
    from .modules import MODULES

    return {name: dict(cls.DEFAULTS) for name, cls in MODULES.items()}


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def default_config_path() -> Path:
    """``DRONEBRIDGE_CONFIG``, else ``config.toml`` in the project/program folder."""
    env = os.environ.get(CONFIG_ENV)
    if env:
        return Path(env)
    return project_root() / CONFIG_NAME
