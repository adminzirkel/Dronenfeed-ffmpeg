"""Desktop app "Drohnenfeed": start and stop the feed with one click (Tkinter).

The feed itself runs as a child process (``python -m dronesim stream``). The
window shows the stream address, the number of viewers and the log. Closing
the window (or the "Stopp" button) closes the child's stdin, which ends the
feed cleanly.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass, fields
from pathlib import Path

APP_NAME = "Drohnenfeed"
ASSETS = Path(__file__).resolve().parent / "assets"

RESOLUTIONS = {
    "1280 x 720 (HD)": (1280, 720),
    "1920 x 1080 (Full HD)": (1920, 1080),
    "960 x 540 (schonend)": (960, 540),
}

SCENARIO_LABELS = {
    "havelberg": "Havelberger Dom – echte Geodaten (3D)",
    "orbit": "Kreisflug – künstliche Landschaft",
    "figure8": "Liegende Acht – künstliche Landschaft",
    "patrol": "Patrouille mit Kameraschwenk – künstliche Landschaft",
    "survey": "Vermessungsflug, Kamera senkrecht – künstliche Landschaft",
}


def config_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "dronesim" / "gui.json"


@dataclass
class GuiSettings:
    scenario: str = "havelberg"
    resolution: str = "1280 x 720 (HD)"
    port: int = 554
    hud: bool = True
    autostart: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> "GuiSettings":
        path = path or config_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        settings = cls(**{k: v for k, v in data.items() if k in known})
        if settings.resolution not in RESOLUTIONS:
            settings.resolution = cls.resolution
        return settings

    def save(self, path: Path | None = None) -> None:
        path = path or config_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        except OSError:
            pass


def scenario_choices() -> list[tuple[str, str]]:
    from .scenario import load_preset, preset_names

    names = preset_names()
    ordered = (["havelberg"] if "havelberg" in names else []) + [n for n in names if n != "havelberg"]
    out = []
    for name in ordered:
        label = SCENARIO_LABELS.get(name)
        if label is None:
            try:
                label = f"{name} – {load_preset(name).description[:50]}"
            except Exception:  # noqa: BLE001
                label = name
        out.append((name, label))
    return out


def stream_url(port: int, host: str | None = None) -> str:
    if host is None:
        from .rtsp import local_ip

        host = local_ip() or "127.0.0.1"
    return f"rtsp://{host}{'' if int(port) == 554 else f':{int(port)}'}/drone"


def child_python() -> str:
    """The interpreter for the feed process (console python.exe, not pythonw.exe, on Windows)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        return str(exe.parent / "python.exe")
    return str(exe)


def _no_window_flags() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


class FeedController:
    """Runs ``dronesim stream`` as a child process and follows its log."""

    def __init__(self, python: str | None = None, extra_args: list[str] | None = None) -> None:
        self.python = python or child_python()
        self.extra_args = list(extra_args or [])
        self.proc: subprocess.Popen | None = None
        self.lines: queue.Queue[str] = queue.Queue()
        self.viewers = 0
        self.phase = "gestoppt"
        self.port_permission_error = False
        self._reader: threading.Thread | None = None

    def command(self, s: GuiSettings) -> list[str]:
        width, height = RESOLUTIONS.get(s.resolution, (1280, 720))
        cmd = [self.python, "-m", "dronesim", "stream", "-s", s.scenario,
               "-o", f"rtsp://0.0.0.0:{int(s.port)}/drone", "--width", str(width), "--height", str(height),
               "--stop-on-stdin-close", "--stats-interval", "30"]
        if not s.hud:
            cmd.append("--no-hud")
        return cmd + self.extra_args

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, s: GuiSettings) -> None:
        if self.running:
            return
        self.viewers = 0
        self.phase = "startet"
        self.port_permission_error = False
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        self.proc = subprocess.Popen(self.command(s), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, env=env, **_no_window_flags())
        self._reader = threading.Thread(target=self._read, args=(self.proc,), name="feed-log", daemon=True)
        self._reader.start()

    def stop(self, timeout: float = 10.0) -> int | None:
        proc = self.proc
        if proc is None:
            return None
        if proc.poll() is None:
            try:
                proc.stdin.close()  # the feed stops when its stdin closes
            except OSError:
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if self._reader is not None:
            self._reader.join(timeout=2)
        self.phase = "gestoppt"
        self.viewers = 0
        return proc.returncode

    def _read(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                self._update_state(line)
                self.lines.put(line)
        proc.wait()
        self.lines.put(f"[dronesim] Feed beendet (Code {proc.returncode})")

    def _update_state(self, line: str) -> None:
        if "spielt ab" in line:
            self.viewers += 1
        elif "RTSP: Client" in line and "getrennt" in line:
            self.viewers = max(0, self.viewers - 1)
        if "Lade Geodaten" in line:
            self.phase = "lädt Geodaten (beim ersten Start ca. 1 Minute)"
        elif "RTSP-Server läuft" in line:
            self.phase = "läuft"
        elif "Ports unter 1024" in line:
            self.port_permission_error = True


# ---------------------------------------------------------------------------
# Tk window
# ---------------------------------------------------------------------------


class App:
    def __init__(self, root, controller: FeedController, settings: GuiSettings) -> None:
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        self.tk, self.ttk = tk, ttk
        self.root = root
        self.ctl = controller
        self.settings = settings
        self.choices = scenario_choices()
        self._warned_port = False
        self._stopping = False

        root.title(APP_NAME)
        root.minsize(640, 460)
        style = ttk.Style(root)
        if sys.platform.startswith("linux") and "clam" in style.theme_names():
            style.theme_use("clam")
        frame = ttk.Frame(root, padding=14)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        title = ttk.Label(frame, text="Drohnenfeed – simulierter Drohnen-Videofeed", font=("TkDefaultFont", 13, "bold"))
        title.grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 10))

        ttk.Label(frame, text="Status:").grid(row=1, column=0, sticky="w")
        self.status = tk.StringVar(value="○ gestoppt")
        self.status_label = ttk.Label(frame, textvariable=self.status, font=("TkDefaultFont", 11, "bold"))
        self.status_label.grid(row=1, column=1, columnspan=3, sticky="w")

        ttk.Label(frame, text="Stream:").grid(row=2, column=0, sticky="w", pady=6)
        self.url = tk.StringVar(value=stream_url(settings.port))
        ttk.Entry(frame, textvariable=self.url, state="readonly", font=("TkFixedFont", 11)).grid(
            row=2, column=1, columnspan=2, sticky="ew", pady=6)
        ttk.Button(frame, text="Kopieren", command=self.copy_url).grid(row=2, column=3, sticky="e", padx=(6, 0))

        ttk.Label(frame, text="Szenario:").grid(row=3, column=0, sticky="w", pady=3)
        labels = [label for _, label in self.choices]
        self.scenario = tk.StringVar(value=self._label_for(settings.scenario))
        self.scenario_box = ttk.Combobox(frame, textvariable=self.scenario, values=labels, state="readonly")
        self.scenario_box.grid(row=3, column=1, columnspan=3, sticky="ew", pady=3)

        ttk.Label(frame, text="Auflösung:").grid(row=4, column=0, sticky="w", pady=3)
        self.resolution = tk.StringVar(value=settings.resolution)
        ttk.Combobox(frame, textvariable=self.resolution, values=list(RESOLUTIONS), state="readonly",
                     width=22).grid(row=4, column=1, sticky="w", pady=3)
        port_box = ttk.Frame(frame)
        port_box.grid(row=4, column=2, columnspan=2, sticky="e")
        ttk.Label(port_box, text="Port:").pack(side="left")
        self.port = tk.StringVar(value=str(settings.port))
        ttk.Spinbox(port_box, from_=1, to=65535, textvariable=self.port, width=7,
                    command=self._port_changed).pack(side="left", padx=(4, 0))
        self.port.trace_add("write", lambda *_: self._port_changed())

        opts = ttk.Frame(frame)
        opts.grid(row=5, column=0, columnspan=4, sticky="w", pady=(4, 8))
        self.hud = tk.BooleanVar(value=settings.hud)
        self.autostart = tk.BooleanVar(value=settings.autostart)
        ttk.Checkbutton(opts, text="Telemetrie einblenden", variable=self.hud).pack(side="left")
        ttk.Checkbutton(opts, text="Beim Öffnen automatisch starten", variable=self.autostart,
                        command=self._save).pack(side="left", padx=(16, 0))

        buttons = ttk.Frame(frame)
        buttons.grid(row=6, column=0, columnspan=4, sticky="w", pady=(0, 8))
        self.start_btn = ttk.Button(buttons, text="▶  Start", command=self.start)
        self.stop_btn = ttk.Button(buttons, text="■  Stopp", command=self.stop, state="disabled")
        self.preview_btn = ttk.Button(buttons, text="Vorschau", command=self.preview)
        self.start_btn.pack(side="left")
        self.stop_btn.pack(side="left", padx=6)
        self.preview_btn.pack(side="left")

        self.log = ScrolledText(frame, height=12, state="disabled", font=("TkFixedFont", 9), wrap="word")
        self.log.grid(row=7, column=0, columnspan=4, sticky="nsew")
        frame.rowconfigure(7, weight=1)

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(150, self.poll)

    # -- helpers ------------------------------------------------------------------

    def _label_for(self, name: str) -> str:
        for n, label in self.choices:
            if n == name:
                return label
        return self.choices[0][1] if self.choices else name

    def _name_for(self, label: str) -> str:
        for n, lab in self.choices:
            if lab == label:
                return n
        return "havelberg"

    def _port_value(self) -> int:
        try:
            port = int(self.port.get())
        except ValueError:
            return self.settings.port
        return port if 1 <= port <= 65535 else self.settings.port

    def _port_changed(self) -> None:
        self.url.set(stream_url(self._port_value()))

    def _collect(self) -> GuiSettings:
        return GuiSettings(scenario=self._name_for(self.scenario.get()), resolution=self.resolution.get(),
                           port=self._port_value(), hud=bool(self.hud.get()), autostart=bool(self.autostart.get()))

    def _save(self) -> None:
        self.settings = self._collect()
        self.settings.save()

    def append(self, line: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 3000:
            self.log.delete("1.0", f"{lines - 3000}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_running_ui(self, running: bool) -> None:
        self.start_btn.configure(state="disabled" if running else "normal")
        self.stop_btn.configure(state="normal" if running else "disabled")
        self.scenario_box.configure(state="disabled" if running else "readonly")

    # -- actions ------------------------------------------------------------------

    def start(self) -> None:
        if self.ctl.running or self._stopping:
            return
        self._save()
        self.url.set(stream_url(self.settings.port))
        self.append(f"[app] Starte Feed: Szenario '{self.settings.scenario}', {self.settings.resolution}, "
                    f"Port {self.settings.port}")
        try:
            self.ctl.start(self.settings)
        except OSError as exc:
            self.append(f"[app] Start fehlgeschlagen: {exc}")
            return
        self._set_running_ui(True)

    def stop(self) -> None:
        if not self.ctl.running or self._stopping:
            return
        self._stopping = True
        self.stop_btn.configure(state="disabled")
        self.status.set("◌ wird beendet ...")
        threading.Thread(target=self._stop_worker, daemon=True).start()

    def _stop_worker(self) -> None:
        self.ctl.stop()
        self._stopping = False

    def copy_url(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.url.get())
        self.append(f"[app] Adresse kopiert: {self.url.get()}")

    def preview(self) -> None:
        from .encoder import find_tool

        try:
            ffplay = find_tool("ffplay")
        except Exception:  # noqa: BLE001
            self.append("[app] Vorschau nicht möglich: ffplay wurde nicht gefunden (gehört zu FFmpeg).")
            return
        url = stream_url(self._port_value(), "127.0.0.1")
        subprocess.Popen([ffplay, "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp", "-fflags", "nobuffer",
                          "-flags", "low_delay", "-framedrop", "-window_title", "Drohnenfeed – Vorschau", url],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **_no_window_flags())
        self.append(f"[app] Vorschau geöffnet ({url}).")

    def poll(self) -> None:
        try:
            while True:
                self.append(self.ctl.lines.get_nowait())
        except queue.Empty:
            pass
        running = self.ctl.running
        if self._stopping:
            pass
        elif running:
            viewers = self.ctl.viewers
            text = f"● {self.ctl.phase}"
            if self.ctl.phase == "läuft":
                text += f" – {viewers} Zuschauer" if viewers != 1 else " – 1 Zuschauer"
            self.status.set(text)
        else:
            code = self.ctl.proc.returncode if self.ctl.proc is not None else None
            self.status.set("○ gestoppt" if code in (None, 0) else f"○ beendet mit Fehler (Code {code}) – siehe Protokoll")
        if not self._stopping:
            self._set_running_ui(running)
        if self.ctl.port_permission_error and not self._warned_port:
            self._warned_port = True
            self._port_hint()
        self.root.after(200, self.poll)

    def _port_hint(self) -> None:
        from tkinter import messagebox

        if sys.platform.startswith("linux"):
            hint = ("Port 554 darf unter Linux nur mit besonderer Berechtigung geöffnet werden.\n\n"
                    "Am einfachsten das Installationsskript 'install-linux.sh' noch einmal ausführen, "
                    "es richtet die Berechtigung ein.\n\nOder als Ausweichlösung Port 8554 verwenden.")
        else:
            hint = "Port 554 konnte nicht geöffnet werden. Als Ausweichlösung Port 8554 verwenden?"
        if messagebox.askyesno(APP_NAME, hint + "\n\nJetzt auf Port 8554 umstellen?"):
            self.port.set("8554")
            self._save()
            self.root.after(1500, self.start)

    def on_close(self) -> None:
        self._save()
        if self.ctl.running:
            self.status.set("◌ wird beendet ...")
            self.root.update_idletasks()
            self.ctl.stop(timeout=8)
        self.root.destroy()


def _set_icon(root) -> None:
    import tkinter as tk

    try:
        if sys.platform == "win32" and (ASSETS / "icon.ico").is_file():
            root.iconbitmap(default=str(ASSETS / "icon.ico"))
        img = tk.PhotoImage(file=str(ASSETS / "icon.png"))
        root.iconphoto(True, img)
        root._icon_ref = img  # keep a reference
    except Exception:  # noqa: BLE001 - icons are cosmetic
        pass


def main(argv: list[str] | None = None) -> int:
    try:
        import tkinter as tk
    except ImportError:
        print("Für die Desktop-Anwendung wird Tkinter benötigt (Linux: sudo apt install python3-tk).", file=sys.stderr)
        return 1
    if sys.platform == "win32":
        try:  # crisp text on high-DPI displays
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    root = tk.Tk(className=APP_NAME)
    _set_icon(root)
    settings = GuiSettings.load()
    app = App(root, FeedController(), settings)
    if settings.autostart:
        root.after(400, app.start)
    root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
