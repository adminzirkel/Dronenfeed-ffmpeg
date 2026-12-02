"""Helpers for test configurations."""

import textwrap


def default_on() -> list[str]:
    from dronesim.modules import MODULES

    return [n for n, cls in MODULES.items() if cls.DEFAULTS.get("enabled")]


def isolated(body: str) -> str:
    """Config text in which only the outputs configured in ``body`` run.

    The shipped defaults switch some outputs on (RTSP, RTMP); tests must not start them by accident.
    """
    body = textwrap.dedent(body)
    extra = "".join(f"\n[outputs.{n}]\nenabled = false\n" for n in default_on() if f"[outputs.{n}]" not in body)
    return body + extra
