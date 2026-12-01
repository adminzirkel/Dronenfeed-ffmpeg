"""The feed loop: simulate -> render -> KLV -> encoder/outputs, endlessly or for N frames."""

from __future__ import annotations

import signal
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Sequence

from .encoder import TsEncoder
from .klv import encode_uas_local_set
from .outputs import TelemetrySink
from .render import Renderer
from .sim import Simulator


@dataclass
class FeedStats:
    frames: int = 0
    reused_frames: int = 0
    elapsed_s: float = 0.0
    render_ms_avg: float = 0.0


class Feed:
    def __init__(self, simulator: Simulator, renderer: Renderer, encoder: TsEncoder | None,
                 sinks: Sequence[TelemetrySink] = (), *, realtime: bool = True,
                 max_frames: int | None = None, log: Callable[[str], None] | None = None,
                 stats_interval_s: float = 10.0, stop_event: threading.Event | None = None) -> None:
        self.sim = simulator
        self.renderer = renderer
        self.encoder = encoder
        self.sinks = list(sinks)
        self.realtime = realtime
        self.max_frames = max_frames
        self.log = log or (lambda msg: print(f"[dronesim] {msg}", file=sys.stderr, flush=True))
        self.stats_interval_s = stats_interval_s
        self.stats = FeedStats()
        self._stop = stop_event or threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def _install_signal_handlers(self) -> list:
        previous = []
        if threading.current_thread() is not threading.main_thread():
            return previous
        signals = [signal.SIGINT, signal.SIGTERM]
        if hasattr(signal, "SIGBREAK"):  # Windows: Ctrl+Break / CTRL_BREAK_EVENT
            signals.append(signal.SIGBREAK)
        for sig in signals:
            try:
                previous.append((sig, signal.signal(sig, lambda *_: self.stop())))
            except (ValueError, OSError):
                pass
        return previous

    def run(self) -> FeedStats:
        previous = self._install_signal_handlers()
        fps = self.sim.fps
        frame_period = 1.0 / fps
        render_total = 0.0
        last_frame = None
        t0 = time.monotonic()
        next_report = t0 + self.stats_interval_s
        i = 0
        try:
            while not self._stop.is_set():
                if self.max_frames is not None and i >= self.max_frames:
                    break
                if self.realtime and i > 0:
                    lag = time.monotonic() - (t0 + i * frame_period)
                    if lag > 1.0:
                        # Output blocked (e.g. a tcp/srt listener waiting for its first client).
                        # Do not race through the backlog: shift the time base so the KLV
                        # Precision Time Stamps keep matching the wall clock.
                        t0 += lag
                        self.sim.start_time_us += int(round(lag * 1e6))
                        self.log(f"Ausgabe war {lag:.1f} s blockiert (wartet auf Empfänger?), Zeitbasis angepasst")
                state = self.sim.state(i)
                klv = encode_uas_local_set(state.to_st0601())

                behind = self.realtime and (time.monotonic() - (t0 + i * frame_period)) > 2 * frame_period
                if self.encoder is None:
                    frame = None  # telemetry-only outputs: no picture needed
                elif behind and last_frame is not None:
                    frame = last_frame  # keep timestamps aligned with the wall clock, metadata stays exact
                    self.stats.reused_frames += 1
                else:
                    t = time.perf_counter()
                    frame = self.renderer.render(state)
                    render_total += time.perf_counter() - t

                if self.encoder is not None:
                    self.encoder.submit(i, frame, klv)
                for sink in self.sinks:
                    sink.send(state, klv)
                last_frame = frame
                i += 1
                self.stats.frames = i

                now = time.monotonic()
                if now >= next_report:
                    rendered = max(1, i - self.stats.reused_frames)
                    self.log(
                        f"frame {i} (loop {state.loop_index}, {state.loop_frame}/{state.frames_per_loop}) "
                        f"{i / (now - t0):.1f} fps, render {1000 * render_total / rendered:.1f} ms"
                        + (f", reused {self.stats.reused_frames} frames (CPU too slow)" if self.stats.reused_frames else "")
                    )
                    next_report = now + self.stats_interval_s
                if self.realtime:
                    delay = t0 + i * frame_period - time.monotonic()
                    if delay > 0:
                        self._stop.wait(delay)
        finally:
            for sig, handler in previous:
                signal.signal(sig, handler)
            self.stats.elapsed_s = time.monotonic() - t0
            rendered = max(1, self.stats.frames - self.stats.reused_frames)
            self.stats.render_ms_avg = 1000 * render_total / rendered
        return self.stats
