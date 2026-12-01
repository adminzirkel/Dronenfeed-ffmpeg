"""Desktop app "Drohnenfeed" (dronebridge): choose the outputs, start/stop, self test (Tkinter).

All settings live in ``config.toml`` (the app changes single values and keeps the comments). The
feed runs as a child process (``dronebridge run``); its ``@@STATUS`` lines give the state of every
output. Closing the window (or "Stopp") closes the child's stdin, which ends the feed cleanly. The
self test runs as a second child process (``dronebridge selftest``) on local test addresses, so it
can run while the feed is running.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from .config import BridgeConfig, ConfigError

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

STATE_SYMBOLS = {"läuft": "●", "bereit": "◌", "startet": "…", "Fehler": "✘", "aus": "○"}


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


def resolution_label(width: int, height: int) -> str:
    for label, size in RESOLUTIONS.items():
        if size == (int(width), int(height)):
            return label
    return f"{int(width)} x {int(height)}"


def parse_resolution(label: str) -> tuple[int, int]:
    if label in RESOLUTIONS:
        return RESOLUTIONS[label]
    w, _, h = label.partition("x")
    return int(w.split()[0]), int(h.split()[0])


def output_rows(cfg: BridgeConfig) -> list[dict]:
    """One row per output module: name, title, carries, enabled, addresses (as shown to users)."""
    from .modules import MODULES, build_modules
    from .modules.base import ModuleContext

    ctx = ModuleContext(bind=cfg.network.bind, log=lambda m: None)
    rows = []
    for name, cls in MODULES.items():
        try:
            addresses = build_modules(cfg, ctx, [name])[0].addresses()
        except Exception as exc:  # noqa: BLE001 - show the problem instead of failing
            addresses = [f"(ungültig: {exc})"]
        rows.append({"name": name, "title": cls.title, "carries": cls.carries,
                     "enabled": bool(cfg.outputs[name].get("enabled")), "addresses": addresses})
    return rows


def format_status(status: dict | None, enabled: bool, running: bool) -> str:
    """Text for the status column of one output."""
    if not enabled:
        return "○ aus"
    if not running:
        return "– gestoppt"
    if status is None:
        return "… startet"
    state = status.get("state", "?")
    text = f"{STATE_SYMBOLS.get(state, '•')} {state}"
    if status.get("clients"):
        n = status["clients"]
        text += f" ({n} verbunden)"
    if status.get("detail"):
        text += f" – {status['detail']}"
    return text


def preview_target(cfg: BridgeConfig) -> tuple[str, list[str]] | None:
    """Local URL and ffplay options of the first enabled output that ffplay can show next to others."""
    o = cfg.outputs
    if o["rtsp_mp2t"].get("enabled"):
        return f"rtsp://127.0.0.1:{int(o['rtsp_mp2t']['port'])}/{str(o['rtsp_mp2t']['path']).strip('/')}", \
            ["-rtsp_transport", "tcp"]
    if o["rtsp_h264"].get("enabled"):
        return f"rtsp://127.0.0.1:{int(o['rtsp_h264']['port'])}/{str(o['rtsp_h264']['path']).strip('/')}", \
            ["-rtsp_transport", "tcp"]
    r = o["rtmp_video"]
    if r.get("enabled") and r.get("mode") == "listen":
        return (f"rtmp://127.0.0.1:{int(r['port'])}/{str(r['app']).strip('/')}/{str(r['stream']).strip('/')}",
                ["-analyzeduration", "1000000"])
    return None


def fallback_rtsp_port(cfg: BridgeConfig) -> int:
    """Port for rtsp_mp2t if 554 cannot be opened (8554, unless rtsp_h264 uses it)."""
    used = {int(cfg.outputs["rtsp_h264"]["port"])} if cfg.outputs["rtsp_h264"].get("enabled") else set()
    return next(p for p in (8554, 8555, 10554) if p not in used)


def base_command() -> list[str]:
    from .selftest import self_command

    return self_command()


def _no_window_flags() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _child_env() -> dict:
    return dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")


def open_path(path: Path) -> None:
    """Open a file with the default program (Notepad for Markdown on Windows if nothing is associated)."""
    path = Path(path)
    if sys.platform == "win32":
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except OSError:
            subprocess.Popen(["notepad.exe", str(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


class FeedController:
    """Runs ``dronebridge run`` as a child process and follows its log and status lines."""

    def __init__(self, command: list[str] | None = None, extra_args: list[str] | None = None) -> None:
        self.base = list(command or base_command())
        self.extra_args = list(extra_args or [])
        self.proc: subprocess.Popen | None = None
        self.lines: queue.Queue[str] = queue.Queue()
        self.statuses: dict[str, dict] = {}
        self.frames = 0
        self.phase = "gestoppt"
        self.port_permission_error = False
        self._reader: threading.Thread | None = None

    def command(self, config_path: Path) -> list[str]:
        return [*self.base, "run", "-c", str(config_path), "--status-lines", "--stop-on-stdin-close",
                "--stats-interval", "30", *self.extra_args]

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def viewers(self) -> int:
        return sum(int(s.get("clients") or 0) for s in self.statuses.values())

    def start(self, config_path: Path) -> None:
        if self.running:
            return
        self.statuses, self.frames = {}, 0
        self.phase = "startet"
        self.port_permission_error = False
        self.proc = subprocess.Popen(self.command(config_path), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, env=_child_env(), **_no_window_flags())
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
        self.statuses = {}
        return proc.returncode

    def _read(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line and self.handle_line(line):
                self.lines.put(line)
        proc.wait()
        self.lines.put(f"[dronebridge] Feed beendet (Code {proc.returncode})")

    def handle_line(self, line: str) -> bool:
        """Update the state from one line of the child; False for status lines (not shown in the log)."""
        if line.startswith("@@STATUS "):
            try:
                data = json.loads(line[len("@@STATUS "):])
            except json.JSONDecodeError:
                return False
            self.statuses = {m["name"]: m for m in data.get("modules", [])}
            self.frames = int(data.get("frames", 0))
            if self.frames > 0 and self.phase != "läuft":
                self.phase = "läuft"
            return False
        if "Lade Geodaten" in line:
            self.phase = "lädt Geodaten (beim ersten Start ca. 1 Minute)"
        elif "Ports unter 1024" in line:
            self.port_permission_error = True
        return True


class SelftestController:
    """Runs ``dronebridge selftest`` as a child process."""

    def __init__(self, command: list[str] | None = None, extra_args: list[str] | None = None) -> None:
        self.base = list(command or base_command())
        self.extra_args = list(extra_args or [])
        self.proc: subprocess.Popen | None = None
        self.lines: queue.Queue[str] = queue.Queue()
        self.result_path: Path | None = None
        self.result_line = ""

    def command(self, config_path: Path, result_path: Path) -> list[str]:
        return [*self.base, "selftest", "-c", str(config_path), "-o", str(result_path), *self.extra_args]

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def returncode(self) -> int | None:
        return None if self.proc is None else self.proc.poll()

    def start(self, config_path: Path, result_path: Path) -> None:
        if self.running:
            return
        self.result_path = Path(result_path)
        self.result_line = ""
        self.proc = subprocess.Popen(self.command(config_path, result_path), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=_child_env(),
                                     **_no_window_flags())
        threading.Thread(target=self._read, args=(self.proc,), name="selftest-log", daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if not line:
                continue
            if line.startswith("Ergebnisblatt: "):
                self.result_path = Path(line[len("Ergebnisblatt: "):].strip())
            if "Ausgaben technisch in Ordnung" in line or line.startswith("Selbsttest abgebrochen"):
                self.result_line = line.strip("* ")
            self.lines.put(line)
        proc.wait()

    def cancel(self) -> None:
        if self.running:
            self.proc.terminate()

    def verdict(self) -> str:
        """Short result after the run, e.g. '8 von 8 Ausgaben in Ordnung'."""
        if self.proc is None or self.running:
            return ""
        path = self.result_path
        if path is not None and path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith("**Ergebnis:"):
                    return line.strip("* ").replace("Ergebnis: ", "").rstrip(".")
                if line.startswith("**Selbsttest abgebrochen:**"):
                    return "abgebrochen – " + line.split(":**", 1)[1].strip()
        return "fehlgeschlagen (siehe Protokoll)" if self.returncode else "fertig"


# ---------------------------------------------------------------------------
# Tk window
# ---------------------------------------------------------------------------


class App:
    def __init__(self, root, controller: FeedController, cfg: BridgeConfig,
                 selftest: SelftestController | None = None) -> None:
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        self.tk, self.ttk = tk, ttk
        self.root = root
        self.ctl = controller
        self.st = selftest or SelftestController()
        self.cfg = cfg
        self.choices = scenario_choices()
        self._warned_port = False
        self._stopping = False
        self._selftest_reported = True

        root.title(f"{APP_NAME} – dronebridge")
        root.minsize(900, 640)
        style = ttk.Style(root)
        if sys.platform.startswith("linux") and "clam" in style.theme_names():
            style.theme_use("clam")
        frame = ttk.Frame(root, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="Drohnenfeed – Video und Position für SitaWare HQ (Testaufbau)",
                  font=("TkDefaultFont", 13, "bold")).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        ttk.Label(frame, text="Status:").grid(row=1, column=0, sticky="w")
        self.status = tk.StringVar(value="○ gestoppt")
        ttk.Label(frame, textvariable=self.status, font=("TkDefaultFont", 11, "bold")).grid(
            row=1, column=1, columnspan=3, sticky="w")

        ttk.Label(frame, text="Szenario:").grid(row=2, column=0, sticky="w", pady=3)
        self.scenario = tk.StringVar(value=self._label_for(cfg.source.scenario))
        self.scenario_box = ttk.Combobox(frame, textvariable=self.scenario, state="readonly",
                                         values=[label for _, label in self.choices])
        self.scenario_box.grid(row=2, column=1, columnspan=3, sticky="ew", pady=3)

        ttk.Label(frame, text="Auflösung:").grid(row=3, column=0, sticky="w", pady=3)
        res = resolution_label(cfg.video.width, cfg.video.height)
        self.resolution = tk.StringVar(value=res)
        self.resolution_box = ttk.Combobox(frame, textvariable=self.resolution, state="readonly", width=22,
                                           values=list(RESOLUTIONS) + ([] if res in RESOLUTIONS else [res]))
        self.resolution_box.grid(row=3, column=1, sticky="w", pady=3)
        opts = ttk.Frame(frame)
        opts.grid(row=3, column=2, columnspan=2, sticky="e")
        self.hud = tk.BooleanVar(value=cfg.video.hud)
        self.autostart = tk.BooleanVar(value=cfg.app.autostart)
        self.hud_box = ttk.Checkbutton(opts, text="Telemetrie einblenden", variable=self.hud)
        self.hud_box.pack(side="left")
        ttk.Checkbutton(opts, text="Beim Öffnen starten", variable=self.autostart,
                        command=lambda: self._save({"app": {"autostart": bool(self.autostart.get())}})
                        ).pack(side="left", padx=(12, 0))

        box = ttk.LabelFrame(frame, text=" Ausgaben (Häkchen = aktiv, gilt beim nächsten Start) ", padding=8)
        box.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(8, 6))
        box.columnconfigure(2, weight=1)
        for col, head in enumerate(("Ausgabe", "Inhalt", "Adresse", "", "Status")):
            ttk.Label(box, text=head, font=("TkDefaultFont", 9, "bold")).grid(row=0, column=col, sticky="w", padx=3)
        self.rows: dict[str, dict] = {}
        for i, row in enumerate(output_rows(cfg), start=1):
            var = tk.BooleanVar(value=row["enabled"])
            check = ttk.Checkbutton(box, text=row["title"], variable=var,
                                    command=lambda n=row["name"]: self._toggle(n))
            check.grid(row=i, column=0, sticky="w", padx=3, pady=1)
            ttk.Label(box, text=row["carries"]).grid(row=i, column=1, sticky="w", padx=3)
            addr = tk.StringVar(value=", ".join(row["addresses"]))
            ttk.Entry(box, textvariable=addr, state="readonly", font=("TkFixedFont", 10)).grid(
                row=i, column=2, sticky="ew", padx=3)
            ttk.Button(box, text="Kopieren", width=9, command=lambda n=row["name"]: self.copy_address(n)).grid(
                row=i, column=3, padx=3)
            status = tk.StringVar(value=format_status(None, row["enabled"], False))
            ttk.Label(box, textvariable=status, width=34).grid(row=i, column=4, sticky="w", padx=3)
            self.rows[row["name"]] = {"var": var, "check": check, "address": addr, "status": status}

        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(0, 6))
        self.start_btn = ttk.Button(buttons, text="▶  Start", command=self.start)
        self.stop_btn = ttk.Button(buttons, text="■  Stopp", command=self.stop, state="disabled")
        self.preview_btn = ttk.Button(buttons, text="Vorschau", command=self.preview)
        self.selftest_btn = ttk.Button(buttons, text="Selbsttest", command=self.selftest)
        self.result_btn = ttk.Button(buttons, text="Ergebnisblatt öffnen", command=self.open_result)
        self.config_btn = ttk.Button(buttons, text="config.toml öffnen", command=self.open_config)
        for i, b in enumerate((self.start_btn, self.stop_btn, self.preview_btn, self.selftest_btn, self.result_btn,
                               self.config_btn)):
            b.pack(side="left", padx=(0 if i == 0 else 6, 0))
        self.selftest_status = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.selftest_status).grid(row=6, column=0, columnspan=4, sticky="w")

        self.log = ScrolledText(frame, height=10, state="disabled", font=("TkFixedFont", 9), wrap="word")
        self.log.grid(row=7, column=0, columnspan=4, sticky="nsew", pady=(4, 0))
        frame.rowconfigure(7, weight=1)

        self._update_result_button()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(150, self.poll)

    # -- helpers ------------------------------------------------------------------

    def _label_for(self, name: str) -> str:
        for n, label in self.choices:
            if n == name:
                return label
        return name

    def _name_for(self, label: str) -> str:
        for n, lab in self.choices:
            if lab == label:
                return n
        return label

    def _save(self, changes: dict) -> bool:
        try:
            self.cfg.update_file(changes)
        except (OSError, ConfigError) as exc:
            self.append(f"[app] Konfiguration nicht gespeichert: {exc}")
            return False
        return True

    def _save_source(self) -> bool:
        width, height = parse_resolution(self.resolution.get())
        return self._save({"source": {"scenario": self._name_for(self.scenario.get())},
                           "video": {"width": width, "height": height, "hud": bool(self.hud.get())}})

    def _refresh_addresses(self) -> None:
        for row in output_rows(self.cfg):
            self.rows[row["name"]]["address"].set(", ".join(row["addresses"]))

    def _toggle(self, name: str) -> None:
        value = bool(self.rows[name]["var"].get())
        if self._save({f"outputs.{name}": {"enabled": value}}):
            self.append(f"[app] Ausgabe {name} {'aktiviert' if value else 'deaktiviert'} (gilt beim nächsten Start)")
        else:
            self.rows[name]["var"].set(not value)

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
        for widget in (self.scenario_box, self.resolution_box):
            widget.configure(state="disabled" if running else "readonly")
        self.hud_box.configure(state="disabled" if running else "normal")
        for row in self.rows.values():
            row["check"].configure(state="disabled" if running else "normal")

    def _update_result_button(self) -> None:
        from .selftest import default_result_path

        exists = default_result_path(self.cfg).is_file() or (
            self.st.result_path is not None and self.st.result_path.is_file())
        self.result_btn.configure(state="normal" if exists else "disabled")

    # -- actions ------------------------------------------------------------------

    def start(self) -> None:
        if self.ctl.running or self._stopping:
            return
        if not self._save_source():
            return
        enabled = self.cfg.enabled_outputs()
        if not enabled:
            self.append("[app] Keine Ausgabe ausgewählt. Bitte mindestens ein Häkchen setzen.")
            return
        self._refresh_addresses()
        self.append(f"[app] Starte: Szenario '{self.cfg.source.scenario}', {self.resolution.get()}, "
                    f"Ausgaben: {', '.join(enabled)}")
        try:
            self.ctl.start(self.cfg.path)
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

    def copy_address(self, name: str) -> None:
        text = self.rows[name]["address"].get()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.append(f"[app] Adresse kopiert: {text}")

    def preview(self) -> None:
        from .encoder import find_tool

        target = preview_target(self.cfg)
        if target is None:
            self.append("[app] Vorschau braucht eine aktive RTSP-Ausgabe oder RTMP im Modus listen.")
            return
        try:
            ffplay = find_tool("ffplay")
        except Exception:  # noqa: BLE001
            self.append("[app] Vorschau nicht möglich: ffplay wurde nicht gefunden (gehört zu FFmpeg).")
            return
        url, opts = target
        subprocess.Popen([ffplay, "-hide_banner", "-loglevel", "error", *opts, "-fflags", "nobuffer",
                          "-flags", "low_delay", "-framedrop", "-window_title", f"{APP_NAME} – Vorschau", url],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **_no_window_flags())
        self.append(f"[app] Vorschau geöffnet ({url}).")

    def selftest(self) -> None:
        from .selftest import default_result_path

        if self.st.running:
            self.st.cancel()
            self.append("[app] Selbsttest abgebrochen.")
            return
        if not self._save_source():
            return
        if not self.cfg.enabled_outputs():
            self.append("[app] Keine Ausgabe ausgewählt. Der Selbsttest prüft die Ausgaben mit Häkchen.")
            return
        path = default_result_path(self.cfg)
        self.append(f"[app] Selbsttest der Ausgaben {', '.join(self.cfg.enabled_outputs())} "
                    "(eigene Testadressen auf diesem Rechner, stört den laufenden Feed nicht) ...")
        try:
            self.st.start(self.cfg.path, path)
        except OSError as exc:
            self.append(f"[app] Selbsttest konnte nicht starten: {exc}")
            return
        self._selftest_reported = False
        self.selftest_btn.configure(text="Selbsttest abbrechen")
        self.selftest_status.set("Selbsttest läuft ... (dauert je nach Szenario 20 s bis einige Minuten)")

    def open_result(self) -> None:
        from .selftest import default_result_path

        path = self.st.result_path if self.st.result_path and self.st.result_path.is_file() \
            else default_result_path(self.cfg)
        if path.is_file():
            open_path(path)
            self.append(f"[app] Ergebnisblatt geöffnet: {path}")
        else:
            self.append("[app] Noch kein Ergebnisblatt vorhanden. Erst den Selbsttest ausführen.")

    def open_config(self) -> None:
        if self.cfg.path is None or not Path(self.cfg.path).is_file():
            self._save_source()
        open_path(Path(self.cfg.path))
        self.append(f"[app] {self.cfg.path} geöffnet. Nach dem Ändern die Anwendung neu starten.")

    # -- periodic update ---------------------------------------------------------------

    def poll(self) -> None:
        for q in (self.ctl.lines, self.st.lines):
            try:
                while True:
                    line = q.get_nowait()
                    if line.startswith("[dronesim] "):
                        line = "[dronebridge] " + line[len("[dronesim] "):]
                    self.append(line)
            except queue.Empty:
                pass
        running = self.ctl.running
        if not self._stopping:
            if running:
                text = f"● {self.ctl.phase}"
                if self.ctl.phase == "läuft":
                    n = self.ctl.viewers
                    text += f" – {n} Verbindung{'en' if n != 1 else ''}"
                self.status.set(text)
            else:
                code = self.ctl.proc.returncode if self.ctl.proc is not None else None
                self.status.set("○ gestoppt" if code in (None, 0)
                                else f"○ beendet mit Fehler (Code {code}) – siehe Protokoll")
            self._set_running_ui(running)
        for name, row in self.rows.items():
            st = self.ctl.statuses.get(name)
            row["status"].set(format_status(st, bool(row["var"].get()), running))
            if st and st.get("addresses"):
                row["address"].set(", ".join(st["addresses"]))
        if not self._selftest_reported and not self.st.running:
            self._selftest_reported = True
            verdict = self.st.verdict()
            self.selftest_status.set(f"Selbsttest: {verdict}. Ergebnisblatt: {self.st.result_path}")
            self.selftest_btn.configure(text="Selbsttest")
            self._update_result_button()
        if self.ctl.port_permission_error and not self._warned_port:
            self._warned_port = True
            self._port_hint()
        self.root.after(250, self.poll)

    def _port_hint(self) -> None:
        from tkinter import messagebox

        alt = fallback_rtsp_port(self.cfg)
        if sys.platform.startswith("linux"):
            hint = ("Port 554 darf unter Linux nur mit besonderer Berechtigung geöffnet werden.\n\n"
                    "Am einfachsten das Installationsskript 'install-linux.sh' noch einmal ausführen, "
                    f"es richtet die Berechtigung ein.\n\nOder als Ausweichlösung Port {alt} verwenden.")
        else:
            hint = f"Port 554 konnte nicht geöffnet werden. Als Ausweichlösung Port {alt} verwenden?"
        if messagebox.askyesno(APP_NAME, hint + f"\n\nRTSP (MPEG-TS mit KLV) jetzt auf Port {alt} umstellen?"):
            if self._save({"outputs.rtsp_mp2t": {"port": alt}}):
                self._refresh_addresses()
                self.stop()
                self.root.after(2500, self.start)

    def on_close(self) -> None:
        self._save_source()
        self.st.cancel()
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
    try:
        cfg = BridgeConfig.load()
    except ConfigError as exc:
        from tkinter import messagebox

        root.withdraw()
        messagebox.showerror(APP_NAME, f"Die Konfigurationsdatei ist fehlerhaft:\n\n{exc}\n\n"
                                       "Bitte config.toml korrigieren (oder die mitgelieferte wiederherstellen).")
        root.destroy()
        return 2
    app = App(root, FeedController(), cfg)
    if cfg.app.autostart:
        root.after(400, app.start)
    root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
