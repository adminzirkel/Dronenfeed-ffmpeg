"""Common interface of the output modules and the hub that feeds them."""

from __future__ import annotations

import collections
import socket
import subprocess
import sys
import threading
import time
from abc import ABC
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, ClassVar, Sequence

from ..outputs import TelemetrySink, TsOutput, child_process_kwargs

STATE_OFF = "aus"
STATE_STARTING = "startet"
STATE_READY = "bereit"  # running, but nobody connected / nothing to report yet
STATE_RUNNING = "läuft"
STATE_ERROR = "Fehler"


def display_host(bind: str) -> str:
    """Address to show to users for a server bound to ``bind``."""
    if bind in ("", "0.0.0.0", "::"):
        from ..rtsp import local_ip

        return local_ip() or "127.0.0.1"
    return bind


def tcp_listener(host: str, port: int, backlog: int = 8) -> socket.socket:
    """Listening TCP socket. On Windows exclusive (SO_REUSEADDR would let others bind the same port)."""
    info = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)[0]
    sock = socket.socket(info[0], socket.SOCK_STREAM)
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(info[4])
        sock.listen(backlog)
    except OSError as exc:
        sock.close()
        raise OSError(f"Port {host}:{port} kann nicht geöffnet werden ({exc.strerror or exc})") from None
    return sock


def free_local_port() -> int:
    """A currently free TCP port on 127.0.0.1 (for internal helper processes)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class ModuleContext:
    bind: str = "0.0.0.0"
    ffmpeg: str = "ffmpeg"
    log: Callable[[str], None] = lambda msg: print(f"[dronebridge] {msg}", file=sys.stderr, flush=True)


@dataclass
class ModuleStatus:
    name: str
    title: str
    carries: str
    enabled: bool
    state: str = STATE_OFF
    detail: str = ""
    addresses: list[str] = field(default_factory=list)
    clients: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class OutputModule(ABC):
    """One output path. Subclasses set the class attributes and override what they need."""

    name: ClassVar[str] = ""
    title: ClassVar[str] = ""
    carries: ClassVar[str] = ""  # e.g. "Video + KLV", "nur Video", "Telemetrie"
    DEFAULTS: ClassVar[dict[str, Any]] = {"enabled": False}
    wants_ts: ClassVar[bool] = False
    wants_samples: ClassVar[bool] = False

    def __init__(self, options: dict[str, Any], ctx: ModuleContext) -> None:
        self.options = {**self.DEFAULTS, **options}
        self.ctx = ctx
        self.state = STATE_OFF
        self.detail = ""

    # -- lifecycle -------------------------------------------------------------------

    def start(self) -> None:
        self.state = STATE_RUNNING

    def stop(self) -> None:
        self.state = STATE_OFF

    def fail(self, exc: BaseException | str) -> None:
        self.state = STATE_ERROR
        self.detail = str(exc)
        self.ctx.log(f"Ausgabe {self.name}: Fehler: {exc}")

    # -- data ------------------------------------------------------------------------

    def write_ts(self, data: bytes) -> None:
        """MPEG-TS with H.264 video and synchronous KLV (whole 188-byte packets)."""

    def send_sample(self, state, klv: bytes) -> None:
        """One telemetry sample per frame (``FrameState`` and its ST 0601 packet)."""

    # -- reporting -------------------------------------------------------------------

    def addresses(self) -> list[str]:
        return []

    def clients(self) -> int | None:
        return None

    def status(self) -> ModuleStatus:
        return ModuleStatus(self.name, self.title, self.carries, bool(self.options.get("enabled")), self.state,
                            self.detail, self.addresses(), self.clients())


class ModuleHub(TsOutput, TelemetrySink):
    """Feeds the transport stream and the telemetry to all modules; one failing module never stops the others."""

    name = "Ausgabe-Module"
    critical = False

    def __init__(self, modules: Sequence[OutputModule], log: Callable[[str], None] | None = None) -> None:
        self.modules = list(modules)
        self.log = log or (lambda msg: print(f"[dronebridge] {msg}", file=sys.stderr, flush=True))
        self._ts = [m for m in self.modules if m.wants_ts]
        self._samples = [m for m in self.modules if m.wants_samples]

    @property
    def needs_video(self) -> bool:
        return bool(self._ts)

    def start_all(self) -> None:
        for m in self.modules:
            m.state = STATE_STARTING
            try:
                m.start()
            except Exception as exc:  # noqa: BLE001 - keep the other modules running
                m.fail(exc)
            else:
                addr = ", ".join(m.addresses())
                self.log(f"Ausgabe {m.name} ({m.carries}): {m.state}" + (f" - {addr}" if addr else ""))

    # TsOutput
    def write(self, data: bytes) -> None:
        for m in self._ts:
            if m.state == STATE_ERROR:
                continue
            try:
                m.write_ts(data)
            except Exception as exc:  # noqa: BLE001
                m.fail(exc)

    # TelemetrySink
    def send(self, state, klv: bytes) -> None:
        for m in self._samples:
            if m.state == STATE_ERROR:
                continue
            try:
                m.send_sample(state, klv)
            except Exception as exc:  # noqa: BLE001
                m.fail(exc)

    def close(self) -> None:
        for m in self.modules:
            try:
                m.stop()
            except Exception as exc:  # noqa: BLE001
                self.log(f"Ausgabe {m.name}: Fehler beim Beenden: {exc}")

    def statuses(self) -> list[ModuleStatus]:
        return [m.status() for m in self.modules]


class ProcessFeeder:
    """Feed a child process (ffmpeg) through stdin without ever blocking the caller.

    Data is queued; if the child does not read (e.g. an RTMP/SRT listener waiting
    for its client), the oldest data is dropped so the backlog stays below
    ``max_bytes`` (low latency once a client connects). If the child exits it is
    restarted after ``respawn_delay`` seconds (listeners serve one client at a time).
    """

    def __init__(self, cmd: list[str], *, name: str, log: Callable[[str], None], max_bytes: int = 1_000_000,
                 respawn: bool = True, respawn_delay: float = 1.0) -> None:
        self.cmd = list(cmd)
        self.name = name
        self.log = log
        self.max_bytes = max_bytes
        self.respawn = respawn
        self.respawn_delay = respawn_delay
        self.dropped_bytes = 0
        self.written_bytes = 0
        self.restarts = 0
        self.last_message = ""
        self._queue: collections.deque[bytes] = collections.deque()
        self._queued = 0
        self._cond = threading.Condition()
        self._stopping = False
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def running(self) -> bool:
        """The feeder thread still runs (a child is running or will be restarted)."""
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"feeder-{self.name}", daemon=True)
        self._thread.start()

    def feed(self, data: bytes) -> None:
        with self._cond:
            self._queue.append(data)
            self._queued += len(data)
            while self._queued > self.max_bytes and len(self._queue) > 1:
                old = self._queue.popleft()
                self._queued -= len(old)
                self.dropped_bytes += len(old)
            self._cond.notify()

    def stop(self, timeout: float = 5.0) -> None:
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        proc = self._proc
        # Terminate instead of closing stdin: the pump thread may be blocked in a write
        # (listener without client), and closing the pipe would wait for that write.
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _spawn(self) -> subprocess.Popen:
        proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                **child_process_kwargs())
        threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
        return proc

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                self.last_message = line

    def _run(self) -> None:
        while not self._stopping:
            try:
                self._proc = self._spawn()
            except OSError as exc:
                self.last_message = str(exc)
                self.log(f"Ausgabe {self.name}: Prozess konnte nicht starten: {exc}")
                return
            self._pump(self._proc)
            if self._stopping or not self.respawn:
                break
            self.restarts += 1
            time.sleep(self.respawn_delay)
            with self._cond:  # do not replay a stale backlog to the next client
                self.dropped_bytes += self._queued
                self._queue.clear()
                self._queued = 0

    def _pump(self, proc: subprocess.Popen) -> None:
        assert proc.stdin is not None
        while True:
            with self._cond:
                while not self._queue and not self._stopping and proc.poll() is None:
                    self._cond.wait(0.5)
                if self._stopping or proc.poll() is not None:
                    return
                chunk = self._queue.popleft()
                self._queued -= len(chunk)
            try:
                proc.stdin.write(chunk)
                proc.stdin.flush()
                self.written_bytes += len(chunk)
            except (BrokenPipeError, OSError, ValueError):
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return
