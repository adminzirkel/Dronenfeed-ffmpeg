"""FFmpeg encoder process: raw RGB frames in, MPEG-TS with KLV metadata out.

    renderer --rgb24--> ffmpeg (H.264, MPEG-TS) --TS--> KlvInjector --TS+KLV--> outputs
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Sequence

import numpy as np

from .mpegts import KlvInjector
from .outputs import TsOutput, child_process_kwargs


class EncoderError(RuntimeError):
    pass


@dataclass
class EncoderSettings:
    ffmpeg: str = "ffmpeg"
    vcodec: str = "libx264"
    preset: str = "veryfast"
    bitrate: str = "4M"
    gop_seconds: float = 1.0
    pix_fmt: str = "yuv420p"
    loglevel: str = "warning"
    service_name: str = "DroneSim"
    service_provider: str = "dronesim"
    extra_output_args: list[str] = field(default_factory=list)


def _windows_tool_candidates(name: str) -> list[Path]:
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    exe = f"{name}.exe"
    found = [local / "Microsoft" / "WinGet" / "Links" / exe]
    found += sorted((local / "Microsoft" / "WinGet" / "Packages").glob(f"Gyan.FFmpeg*/*/bin/{exe}"))
    found += sorted((local / "Microsoft" / "WinGet" / "Packages").glob(f"*FFmpeg*/*/bin/{exe}"))
    program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
    found += [program_files / "ffmpeg" / "bin" / exe, Path("C:/ffmpeg/bin") / exe]
    return found


def find_tool(binary: str = "ffmpeg") -> str:
    """Locate ffmpeg/ffplay/ffprobe (PATH, and on Windows the usual winget locations)."""
    path = shutil.which(binary)
    if path:
        return path
    name = Path(binary).stem.lower()
    if sys.platform == "win32" and name in ("ffmpeg", "ffplay", "ffprobe"):
        for candidate in _windows_tool_candidates(name):
            if candidate.is_file():
                return str(candidate)
    raise EncoderError(
        f"{name} nicht gefunden. Installieren: Linux 'sudo apt install ffmpeg', "
        "Windows 'winget install Gyan.FFmpeg' (danach neu anmelden oder neues Fenster), "
        "oder den Pfad mit --ffmpeg angeben."
    )


find_ffmpeg = find_tool  # backwards compatible name


@functools.lru_cache(maxsize=8)
def available_encoders(ffmpeg: str) -> frozenset[str]:
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True,
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return frozenset(names)


def choose_vcodec(ffmpeg: str, requested: str) -> str:
    encoders = available_encoders(ffmpeg)
    if not encoders or requested in encoders:
        return requested
    if requested != "libx264":
        raise EncoderError(f"ffmpeg has no encoder {requested!r}")
    for fallback in ("libopenh264", "mpeg2video"):
        if fallback in encoders:
            print(f"[dronesim] libx264 not available, using {fallback}", file=sys.stderr)
            return fallback
    raise EncoderError("no usable video encoder found in ffmpeg")


def format_rate(fps: Fraction) -> str:
    return str(fps.numerator) if fps.denominator == 1 else f"{fps.numerator}/{fps.denominator}"


def build_encoder_command(settings: EncoderSettings, width: int, height: int, fps: Fraction,
                          vcodec: str | None = None) -> list[str]:
    vcodec = vcodec or settings.vcodec
    gop = max(1, int(round(float(fps) * settings.gop_seconds)))
    cmd = [
        settings.ffmpeg, "-hide_banner", "-nostats", "-loglevel", settings.loglevel,
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", f"{width}x{height}",
        "-framerate", format_rate(fps), "-i", "pipe:0",
        "-map", "0:v:0", "-c:v", vcodec,
    ]
    if vcodec in ("libx264", "libx265"):
        cmd += ["-preset", settings.preset, "-tune", "zerolatency"]
    if vcodec not in ("libx265",):
        cmd += ["-bf", "0"]
    cmd += [
        "-pix_fmt", settings.pix_fmt, "-g", str(gop),
        "-b:v", settings.bitrate, "-maxrate", settings.bitrate, "-bufsize", settings.bitrate,
        "-metadata", f"service_name={settings.service_name}",
        "-metadata", f"service_provider={settings.service_provider}",
        *settings.extra_output_args,
        "-flush_packets", "1", "-f", "mpegts", "pipe:1",
    ]
    return cmd


class TsEncoder:
    """Runs ffmpeg, inserts KLV and forwards the transport stream to the outputs."""

    def __init__(self, width: int, height: int, fps: Fraction | float, outputs: Sequence[TsOutput], *,
                 settings: EncoderSettings | None = None, klv_mode: str = "sync") -> None:
        self.width = width
        self.height = height
        self.fps = Fraction(fps).limit_denominator(100_000)
        self.outputs = list(outputs)
        self.settings = settings or EncoderSettings()
        self.injector = KlvInjector(self.fps, mode=klv_mode)
        self.bytes_out = 0
        self.frames_in = 0
        self.error: BaseException | None = None
        self._failed: set[int] = set()
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self.command: list[str] = []

    def start(self) -> None:
        self.settings.ffmpeg = find_ffmpeg(self.settings.ffmpeg)
        vcodec = choose_vcodec(self.settings.ffmpeg, self.settings.vcodec)
        self.command = build_encoder_command(self.settings, self.width, self.height, self.fps, vcodec)
        self._proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      **child_process_kwargs())
        self._reader = threading.Thread(target=self._read_loop, name="ts-reader", daemon=True)
        self._reader.start()

    def submit(self, frame_index: int, frame: np.ndarray, klv: bytes) -> None:
        """Register the KLV for ``frame_index`` and send the RGB frame to ffmpeg."""
        if self.error is not None:
            raise EncoderError(f"output failed: {self.error}") from self.error
        assert self._proc is not None and self._proc.stdin is not None, "call start() first"
        if frame.shape != (self.height, self.width, 3) or frame.dtype != np.uint8:
            raise ValueError(f"frame must be uint8 {self.height}x{self.width}x3, got {frame.dtype} {frame.shape}")
        self.injector.add(frame_index, klv)
        try:
            self._proc.stdin.write(memoryview(np.ascontiguousarray(frame)).cast("B"))
        except (BrokenPipeError, OSError) as exc:
            code = self._proc.poll()
            raise EncoderError(f"ffmpeg stopped accepting frames (exit code {code}); see its messages above") from exc
        self.frames_in += 1

    def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stdout = self._proc.stdout
        try:
            while True:
                chunk = stdout.read1(1 << 16)
                if not chunk:
                    break
                data = self.injector.feed(chunk)
                if data:
                    self._write(data)
        except BaseException as exc:  # noqa: BLE001 - surfaced to the main thread
            self.error = exc

    def _write(self, data: bytes) -> None:
        self.bytes_out += len(data)
        for i, out in enumerate(self.outputs):
            if i in self._failed:
                continue
            try:
                out.write(data)
            except (OSError, ValueError) as exc:
                self._failed.add(i)
                print(f"[dronesim] output {out.name} failed: {exc}", file=sys.stderr)
                if out.critical or len(self._failed) == len(self.outputs):
                    raise

    def close(self, timeout: float = 30.0) -> int:
        """Flush ffmpeg, drain the stream into the outputs and close them."""
        code = -1
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            try:
                code = self._proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                code = self._proc.wait()
        if self._reader is not None:
            self._reader.join(timeout=timeout)
        for out in self.outputs:
            try:
                out.close()
            except OSError:
                pass
        return code
