"""Switchable output modules of dronebridge (see ``config.toml``, section ``[outputs.*]``)."""

from __future__ import annotations

from .base import ModuleContext, ModuleHub, ModuleStatus, OutputModule
from .cot import CotModule
from .telemetry import JsonUdpModule, KlvUdpModule
from .video import RtmpVideoModule, RtspH264Module, RtspMp2tModule, SrtModule, UdpTsKlvModule

#: all modules in display order (first the feed types SitaWare HQ accepts: RTSP, RTMP, UDP)
MODULES: dict[str, type[OutputModule]] = {
    cls.name: cls
    for cls in (RtspMp2tModule, RtspH264Module, RtmpVideoModule, UdpTsKlvModule,  # accepted by SitaWare HQ
                CotModule, SrtModule, JsonUdpModule, KlvUdpModule)
}


def build_modules(cfg, ctx: ModuleContext, names: list[str] | None = None) -> list[OutputModule]:
    """Instantiate the enabled modules of ``cfg`` (or exactly ``names``)."""
    selected = names if names is not None else cfg.enabled_outputs()
    out = []
    for name in selected:
        if name not in MODULES:
            raise ValueError(f"unbekannte Ausgabe {name!r} (verfügbar: {', '.join(MODULES)})")
        out.append(MODULES[name]({**cfg.outputs[name], "enabled": True}, ctx))
    return out


__all__ = ["MODULES", "ModuleContext", "ModuleHub", "ModuleStatus", "OutputModule", "build_modules"]
