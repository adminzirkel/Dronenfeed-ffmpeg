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
    scenario: str = "orbit"  # synthetic landscape: no geodata needed (offline)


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
    theme: str = "dunkel"  # "dunkel" (night) or "hell" (day)
    show_intro: bool = True  # first-steps banner in the app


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
        if self.app.theme not in ("dunkel", "hell"):
            raise ConfigError('[app] theme muss "dunkel" oder "hell" sein')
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

    def update_file(self, changes: dict[str, dict[str, Any]], path: str | Path | None = None) -> Path:
        """Apply ``changes`` ({"video": {"width": 960}, "outputs.cot": {"enabled": True}}) to this object
        and to the file, keeping the comments of the file. Writes a full file if there is none."""
        trial = BridgeConfig.from_dict(json.loads(json.dumps(self._as_dict())), self.path)
        for sec, kv in changes.items():
            if sec.startswith("outputs."):
                trial.outputs[sec.split(".", 1)[1]].update(kv)
            else:
                for k, v in kv.items():
                    setattr(getattr(trial, sec), k, v)
        trial.validate()
        p = Path(path or self.path or default_config_path())
        if p.is_file():
            text = update_toml_text(p.read_text(encoding="utf-8"), changes)
            BridgeConfig.from_dict(tomllib.loads(text), p)  # never write a file we cannot read back
            p.write_text(text, encoding="utf-8")
        else:
            trial.save(p)
        self.source, self.video, self.network, self.app, self.outputs = (
            trial.source, trial.video, trial.network, trial.app, trial.outputs)
        self.path = p
        return p

    def _as_dict(self) -> dict[str, Any]:
        return {**{k: asdict(getattr(self, k)) for k in self.SECTIONS}, "outputs": self.outputs}

    def save(self, path: str | Path | None = None) -> Path:
        p = Path(path or self.path or default_config_path())
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(self.to_toml(), encoding="utf-8")
        tmp.replace(p)
        self.path = p
        return p


def _split_comment(rest: str) -> tuple[str, str]:
    """``value  # comment`` -> (value, "  # comment"), ignoring ``#`` inside strings."""
    quote = None
    i = 0
    while i < len(rest):
        ch = rest[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            value = rest[:i].rstrip()
            return value, rest[len(value):]
        i += 1
    return rest.rstrip(), ""


def update_toml_text(text: str, changes: dict[str, dict[str, Any]]) -> str:
    """Change single values in a TOML text and keep everything else (comments, order, layout).

    ``changes`` maps a table name (``"video"``, ``"outputs.cot"``) to ``{key: value}``. Missing keys
    are appended to their table, missing tables at the end of the file.
    """
    import re

    pending = {sec: dict(kv) for sec, kv in changes.items() if kv}
    out: list[str] = []
    section = ""
    header = re.compile(r"^\s*\[([^\[\]]+)\]")
    assign = re.compile(r"^(\s*)([A-Za-z0-9_-]+)(\s*=\s*)(.*)$")

    def flush(sec: str) -> None:
        rest = pending.pop(sec, None)
        if not rest:
            return
        tail = []
        while out and not out[-1].strip():  # insert before the blank lines that end the table
            tail.append(out.pop())
        out.extend(f"{k} = {_toml_value(v)}" for k, v in rest.items())
        out.extend(reversed(tail))

    for line in text.splitlines():
        m = header.match(line)
        if m:
            flush(section)
            section = m.group(1).strip()
            out.append(line)
            continue
        m = assign.match(line)
        if m and m.group(2) in pending.get(section, {}):
            value, comment = _split_comment(m.group(4))
            new = _toml_value(pending[section].pop(m.group(2)))
            if comment.startswith(" ") and len(new) != len(value):  # keep comments aligned where possible
                comment = " " * max(1, len(comment) - len(comment.lstrip()) + len(value) - len(new)) + comment.lstrip()
            out.append(f"{m.group(1)}{m.group(2)}{m.group(3)}{new}{comment}")
            continue
        out.append(line)
    flush(section)
    for sec, rest in pending.items():
        if rest:
            out += ["", f"[{sec}]", *(f"{k} = {_toml_value(v)}" for k, v in rest.items())]
    return "\n".join(out) + "\n"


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
