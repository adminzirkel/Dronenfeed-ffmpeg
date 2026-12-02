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
    "havelberg": "Havelberger Dom – echte Geodaten (3D, braucht beim ersten Start Internet)",
    "orbit": "Kreisflug – künstliche Landschaft",
    "figure8": "Liegende Acht – künstliche Landschaft",
    "patrol": "Patrouille mit Kameraschwenk – künstliche Landschaft",
    "survey": "Vermessungsflug, Kamera senkrecht – künstliche Landschaft",
}

STATE_SYMBOLS = {"läuft": "●", "bereit": "◌", "startet": "…", "Fehler": "✘", "aus": "○"}


def scenario_choices() -> list[tuple[str, str]]:
    from .scenario import load_preset, preset_names

    names = preset_names()
    first = [n for n in ("orbit", "figure8", "patrol", "survey") if n in names]
    ordered = first + [n for n in names if n not in first and n != "havelberg"] + \
        (["havelberg"] if "havelberg" in names else [])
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


def status_view(status: dict | None, enabled: bool, running: bool) -> tuple[str, str]:
    """Text and palette colour key for the status of one output."""
    if not enabled:
        return "aus", "off"
    if not running:
        return "gestoppt", "off"
    if status is None:
        return "startet …", "warn"
    state = status.get("state", "?")
    color = {"läuft": "ok", "bereit": "accent", "startet": "warn", "Fehler": "error"}.get(state, "off")
    parts = [state]
    if status.get("clients"):
        parts.append(f"{status['clients']} verbunden")
    if status.get("detail"):
        parts.append(str(status["detail"]))
    return " · ".join(parts), color


def format_status(status: dict | None, enabled: bool, running: bool) -> str:
    text, _ = status_view(status, enabled, running)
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
    """Port for the RTSP outputs if 554 cannot be opened (8554 unless another output uses it)."""
    used = {int(o["port"]) for n, o in cfg.outputs.items() if "port" in o and not n.startswith("rtsp_")}
    return next(p for p in (8554, 8555, 10554) if p not in used)


def rtsp_port_changes(cfg: BridgeConfig, old: int, new: int) -> dict:
    """Config changes that move all RTSP outputs from port ``old`` to ``new`` (they share one server)."""
    return {f"outputs.{n}": {"port": new} for n in ("rtsp_mp2t", "rtsp_h264") if int(cfg.outputs[n]["port"]) == old}


def needs_target(cfg: BridgeConfig, name: str) -> bool:
    """True if the output sends to a target that still points to this computer (no receiver set yet)."""
    from .gui_help import option_relevant

    opts = cfg.outputs[name]
    if "target" not in opts or not option_relevant(name, "target", opts):
        return False
    host = str(opts["target"]).rsplit(":", 1)[0].strip("[]")
    return host in ("", "127.0.0.1", "localhost", "::1")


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
        self.json_path: Path | None = None
        self.results: dict | None = None  # machine-readable result of the last run

    def command(self, config_path: Path, result_path: Path) -> list[str]:
        cmd = [*self.base, "selftest", "-c", str(config_path), "-o", str(result_path)]
        if self.json_path is not None:
            cmd += ["--json", str(self.json_path)]
        return cmd + self.extra_args

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def returncode(self) -> int | None:
        return None if self.proc is None else self.proc.poll()

    def start(self, config_path: Path, result_path: Path) -> None:
        if self.running:
            return
        import tempfile

        self.result_path = Path(result_path)
        self.result_line = ""
        self.results = None
        self.json_path = Path(tempfile.gettempdir()) / f"dronebridge-selftest-{os.getpid()}.json"
        self.json_path.unlink(missing_ok=True)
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
        if self.json_path is not None and self.json_path.is_file():
            try:
                self.results = json.loads(self.json_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.results = None
            self.json_path.unlink(missing_ok=True)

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

VIEWS = [("outputs", "Ausgaben", "outputs"), ("source", "Quelle", "source"), ("selftest", "Selbsttest", "test"),
         ("log", "Protokoll", "log"), ("help", "Hilfe", "book")]

INTRO_STEPS = ["Ausgaben einschalten", "Start drücken", "Adresse kopieren und in SitaWare HQ eintragen",
               "Ergebnis im Ergebnisblatt notieren"]


def short_detail(detail: str, limit: int = 26) -> str:
    """Compact form of a check detail for a table cell (the full text is shown below the table)."""
    for prefix in ("ffprobe (RTSP/TCP): ", "ffprobe (RTMP): ", "SRT (caller) "):
        if detail.startswith(prefix):
            detail = detail[len(prefix):]
    import re

    detail = detail.split(" (")[0].split(";")[0]
    for old, new in ((" Paketen gültig", " gültig"), (" KLV-PTS = Video-PTS", " gleich"), (" Bilder dekodiert", " Bilder"),
                     (" CoT-Meldungen", " Meldungen"), (" JSON-Nachrichten", " Nachrichten"),
                     (" UDP-Datagramme empfangen", " Datagramme")):
        detail = detail.replace(old, new)
    detail = re.sub(r"(\d+) von (\d+)", r"\1/\2", detail)
    detail = re.sub(r"(-?\d+\.\d{4})\d+", r"\1", detail)  # coordinates: 4 decimals are enough here
    return detail if len(detail) <= limit else detail[: limit - 1] + "…"


def render_topic(text, blocks: list, p: dict, f) -> None:
    """Write one help topic (list of blocks, see gui_help) into a Text widget."""
    from .gui_help import CHIP_COLORS
    from .gui_theme import mix

    text.configure(state="normal")
    text.delete("1.0", "end")
    text.tag_configure("h", font=f.h1, foreground=p["text"], spacing1=4, spacing3=10)
    text.tag_configure("h2", font=f.h2, foreground=p["text"], spacing1=12, spacing3=4)
    text.tag_configure("p", font=f.base, foreground=p["text"], spacing3=8, lmargin1=2, lmargin2=2)
    text.tag_configure("num", font=f.bold, foreground=p["accent"])
    text.tag_configure("step", font=f.base, foreground=p["text"], lmargin1=4, lmargin2=28, spacing3=6)
    text.tag_configure("bullet", font=f.base, foreground=p["text"], lmargin1=8, lmargin2=24, spacing3=4)
    text.tag_configure("note", font=f.base, foreground=p["text"], background=mix(p["card"], p["accent"], 0.14),
                       lmargin1=10, lmargin2=10, rmargin=10, spacing1=6, spacing3=10)
    text.tag_configure("code", font=f.mono, foreground=p["accent"], lmargin1=12, spacing3=8)
    for chip, key in CHIP_COLORS.items():
        text.tag_configure(f"chip_{chip}", font=f.tiny_bold, foreground=p[key],
                           background=mix(p["card"], p[key], 0.18))
    for kind, value in blocks:
        if kind in ("h", "h2", "p", "code"):
            text.insert("end", value + "\n", kind)
        elif kind == "steps":
            for i, step in enumerate(value, start=1):
                text.insert("end", f" {i}  ", ("num", "step"))
                text.insert("end", step + "\n", "step")
            text.insert("end", "\n", "p")
        elif kind == "bullets":
            for item in value:
                text.insert("end", "•  " + item + "\n", "bullet")
            text.insert("end", "\n", "p")
        elif kind == "note":
            text.insert("end", "ℹ  " + value + "\n", "note")
        elif kind == "chips":
            for chip in value:
                text.insert("end", f" {chip} ", f"chip_{chip}")
                text.insert("end", "  ")
            text.insert("end", "\n\n", "p")
    text.configure(state="disabled")


class OptionsDialog:
    """Settings of one output module (target, port, mode, ...), with help text under every field.

    Only the fields that matter for the chosen mode are shown (e.g. no port for CoT over UDP).
    """

    def __init__(self, app: "App", name: str, hint: str = "") -> None:
        import tkinter as tk
        from tkinter import ttk

        from .gui_help import OUTPUT_HELP, option_info
        from .gui_theme import ScrollFrame, Toggle
        from .modules import MODULES

        self.app, self.name = app, name
        p, f = app.p, app.f
        cls = MODULES[name]
        self.defaults = {k: v for k, v in cls.DEFAULTS.items() if k != "enabled"}
        current = app.cfg.outputs[name]
        self.win = tk.Toplevel(app.root)
        self.win.title(f"Einstellungen – {cls.title}")
        self.win.configure(background=p["card"])
        self.win.transient(app.root)
        self.win.resizable(False, False)
        body = ttk.Frame(self.win, style="Inner.TFrame", padding=(22, 18))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text=f"Einstellungen: {cls.title}", style="CardH2.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(body, text=OUTPUT_HELP[name]["short"], style="CardDim.TLabel", wraplength=560).grid(
            row=1, column=0, sticky="w", pady=(2, 8))
        notes = ([hint] if hint else []) + (["Der Feed läuft: Änderungen gelten beim nächsten Start."]
                                            if app.ctl.running else [])
        if notes:
            ttk.Label(body, text="\n".join(notes), style="Error.TLabel", wraplength=560, justify="left").grid(
                row=2, column=0, sticky="w", pady=(0, 6))
        self.scroll = ScrollFrame(body, p, bg=p["card"], style="Inner.TFrame", fit_width=False)
        self.scroll.outer.grid(row=3, column=0, sticky="nsew")
        grid = self.scroll.inner
        grid.columnconfigure(1, weight=1)
        self.fields: dict[str, dict] = {}
        self.has_adv = False
        self.adv_shown = False
        r = 0
        ordered = sorted(self.defaults, key=lambda k: option_info(name, k).get("advanced", False))
        for key in ordered:
            default = self.defaults[key]
            info = option_info(name, key)
            adv = info.get("advanced", False)
            if adv and not self.has_adv:
                self.has_adv = True
                self.adv_head = ttk.Label(grid, text="ERWEITERT", style="CardDim.TLabel", font=f.tiny_bold)
                self.adv_head.grid(row=r, column=0, columnspan=2, sticky="w", pady=(12, 0))
                r += 1
            value = current.get(key, default)
            label = ttk.Label(grid, text=info["label"], style="Card.TLabel")
            label.grid(row=r, column=0, sticky="nw", padx=(0, 18), pady=(9, 0))
            field: dict = {"default": default, "info": info, "advanced": adv}
            if isinstance(default, bool):
                toggle = Toggle(grid, p, value, scale=app.scale, command=lambda v: self.update_visibility())
                toggle.grid(row=r, column=1, sticky="w", pady=(9, 0))
                widget = toggle.canvas
                field["get"], field["set"] = toggle.get, toggle.set
            elif "choices" in info:
                labels = [lab for _, lab in info["choices"]]
                var = tk.StringVar(value=next((lab for v, lab in info["choices"] if v == value), labels[0]))
                widget = ttk.Combobox(grid, textvariable=var, values=labels, state="readonly", width=44)
                widget.grid(row=r, column=1, sticky="w", pady=(6, 0))
                widget.bind("<<ComboboxSelected>>", lambda e: self.update_visibility())
                field["get"] = lambda var=var, ch=info["choices"]: next(v for v, lab in ch if lab == var.get())
                field["set"] = lambda val, var=var, ch=info["choices"]: var.set(
                    next((lab for v, lab in ch if v == val), ch[0][1]))
            else:
                var = tk.StringVar(value=str(value))
                widget = ttk.Entry(grid, textvariable=var, width=46, font=f.mono)
                widget.grid(row=r, column=1, sticky="w", pady=(6, 0))
                field["get"] = var.get
                field["set"] = lambda val, var=var: var.set(str(val))
            hint = ttk.Label(grid, text=info["help"], style="CardDim.TLabel", wraplength=400, justify="left")
            hint.grid(row=r + 1, column=1, sticky="w", pady=(2, 0))
            error = ttk.Label(grid, text="", style="Error.TLabel")
            error.grid(row=r + 2, column=1, sticky="w")
            field["error"] = error
            field["widgets"] = [label, widget, hint, error]
            r += 3
            self.fields[key] = field
        row = 4
        if self.has_adv:
            self.adv_btn = ttk.Button(body, text="▸  Erweiterte Einstellungen anzeigen", style="Link.TButton",
                                      command=self.toggle_advanced)
            self.adv_btn.grid(row=row, column=0, sticky="w", pady=(8, 0))
        self.message = ttk.Label(body, text="", style="Error.TLabel")
        self.message.grid(row=5, column=0, sticky="w", pady=(6, 0))
        buttons = ttk.Frame(body, style="Inner.TFrame")
        buttons.grid(row=6, column=0, sticky="ew", pady=(12, 0))
        ttk.Button(buttons, text="Standardwerte", command=self.reset).pack(side="left")
        ttk.Button(buttons, text="Speichern", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(buttons, text="Abbrechen", command=self.close).pack(side="right", padx=8)
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.bind("<Return>", lambda e: self.save())
        self.update_visibility()
        x = app.root.winfo_rootx() + max(0, (app.root.winfo_width() - self.win.winfo_reqwidth()) // 2)
        y = app.root.winfo_rooty() + 50
        self.win.geometry(f"+{x}+{y}")
        try:
            self.win.grab_set()
        except Exception:  # noqa: BLE001 - not possible while another grab is active
            pass

    def current_values(self) -> dict:
        out = {}
        for key, field in self.fields.items():
            try:
                out[key] = field["get"]()
            except Exception:  # noqa: BLE001
                out[key] = field["default"]
        return out

    def visible_keys(self) -> list[str]:
        from .gui_help import option_relevant

        values = self.current_values()
        return [k for k, fld in self.fields.items()
                if option_relevant(self.name, k, values) and (self.adv_shown or not fld["advanced"])]

    def update_visibility(self) -> None:
        visible = set(self.visible_keys())
        for key, field in self.fields.items():
            for w in field["widgets"]:
                if key in visible:
                    w.grid()
                else:
                    w.grid_remove()
        if self.has_adv:
            if self.adv_shown and any(self.fields[k]["advanced"] for k in visible):
                self.adv_head.grid()
            else:
                self.adv_head.grid_remove()
        self.win.update_idletasks()
        inner = self.scroll.inner
        maxh = max(240, min(int(self.win.winfo_screenheight() * 0.62), 560))
        self.scroll.canvas.configure(width=inner.winfo_reqwidth(), height=min(inner.winfo_reqheight(), maxh))

    def toggle_advanced(self) -> None:
        self.adv_shown = not self.adv_shown
        self.adv_btn.configure(text=("▾  Erweiterte Einstellungen ausblenden" if self.adv_shown
                                     else "▸  Erweiterte Einstellungen anzeigen"))
        self.update_visibility()

    def values(self) -> tuple[dict, dict]:
        """(converted values, errors per key)."""
        from .gui_help import convert_option, validate_options

        values, errors = {}, {}
        for key, field in self.fields.items():
            try:
                values[key] = convert_option(field["default"], field["get"]())
            except ValueError as exc:
                errors[key] = str(exc)
        if not errors:
            errors = validate_options(self.name, values)
        return values, errors

    def save(self) -> bool:
        values, errors = self.values()
        for key, field in self.fields.items():
            field["error"].configure(text=("⚠ " + errors[key]) if key in errors else "")
        if errors:
            if any(self.fields[k]["advanced"] for k in errors) and not self.adv_shown:
                self.toggle_advanced()
            self.update_visibility()
            self.message.configure(text="Bitte die markierten Felder korrigieren.")
            return False
        if not self.app.save_config({f"outputs.{self.name}": values}):
            self.message.configure(text="Speichern fehlgeschlagen, siehe Protokoll.")
            return False
        self.app.refresh_addresses()
        self.app.flash(f"Einstellungen von {self.name} gespeichert")
        self.close()
        return True

    def reset(self) -> None:
        for field in self.fields.values():
            field["set"](field["default"])
        self.update_visibility()

    def close(self) -> None:
        try:
            self.win.grab_release()
        except Exception:  # noqa: BLE001
            pass
        self.win.destroy()
        self.app.dialog = None


class App:
    def __init__(self, root, controller: FeedController, cfg: BridgeConfig,
                 selftest: SelftestController | None = None) -> None:
        self.root = root
        self.ctl = controller
        self.st = selftest or SelftestController()
        self.cfg = cfg
        self.choices = scenario_choices()
        self.view = "outputs"
        self.help_topic = "start"
        self.log_lines: list[str] = []
        self.dialog: OptionsDialog | None = None
        self._warned_port = False
        self._stopping = False
        self._selftest_reported = True
        self._flash_after = None
        self._descriptions: dict[str, str] = {}
        root.title(f"{APP_NAME} – dronebridge")
        root.minsize(980, 640)
        try:
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            root.geometry(f"{min(1180, sw - 40)}x{min(780, sh - 80)}")
        except Exception:  # noqa: BLE001
            pass
        self.build()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<F1>", lambda e: self.open_help(self._context_topic()))
        root.bind("<F5>", lambda e: self.toggle_run())
        for i, (view, _, _) in enumerate(VIEWS, start=1):
            root.bind(f"<Control-Key-{i}>", lambda e, v=view: self.show(v))
        self.root.after(200, self.poll)

    # -- building -----------------------------------------------------------------------

    def build(self) -> None:
        """(Re)build the whole window, e.g. after switching day/night."""
        import tkinter as tk
        from tkinter import ttk

        from .gui_theme import PALETTES, Icons, apply_style, pick_fonts, ui_scale

        for child in list(self.root.winfo_children()):
            child.destroy()
        self.p = PALETTES.get(self.cfg.app.theme, PALETTES["dunkel"])
        self.f = pick_fonts(self.root)
        self.scale = ui_scale(self.root)
        self.icons = Icons(self.root)
        apply_style(self.root, self.p, self.f)
        self.tk, self.ttk = tk, ttk
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(1, weight=1)
        self._build_header()
        self._build_nav()
        self.content = ttk.Frame(self.root, padding=(22, 16, 22, 12))
        self.content.grid(row=1, column=1, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        self.views = {}
        for view, builder in (("outputs", self._build_outputs), ("source", self._build_source),
                              ("selftest", self._build_selftest), ("log", self._build_log), ("help", self._build_help)):
            frame = ttk.Frame(self.content)
            frame.grid(row=0, column=0, sticky="nsew")
            frame.columnconfigure(0, weight=1)
            builder(frame)
            self.views[view] = frame
        self._build_statusbar()
        self.show(self.view)
        self.refresh()

    def tip(self, widget, text) -> None:
        from .gui_theme import Tooltip

        Tooltip(widget, text, self.p, self.f.small)

    def _icon(self, name: str, color: str | None = None, size: int | None = None):
        return self.icons.get(name, color or self.p["dim"], size)

    def _build_header(self) -> None:
        tk, ttk, p, f = self.tk, self.ttk, self.p, self.f
        from .gui_theme import Pill, app_logo

        hdr = ttk.Frame(self.root, style="Header.TFrame", padding=(16, 10))
        hdr.grid(row=0, column=0, columnspan=2, sticky="ew")
        hdr.columnconfigure(2, weight=1)
        self._logo = app_logo(self.root, ASSETS / "icon.png", 34)
        tk.Label(hdr, image=self._logo, bg=p["header"], bd=0).grid(row=0, column=0, rowspan=2, padx=(0, 12))
        ttk.Label(hdr, text=APP_NAME, style="HeaderTitle.TLabel").grid(row=0, column=1, sticky="sw")
        ttk.Label(hdr, text="Video und Position für SitaWare HQ  ·  Testaufbau mit Simulator",
                  style="HeaderDim.TLabel").grid(row=1, column=1, sticky="nw")
        self.head_pill = Pill(hdr, p, f.bold, bg=p["header"], height=int(30 * self.scale), maxwidth=420,
                              fg=p["header_text"])
        self.head_pill.grid(row=0, column=3, rowspan=2, padx=(0, 12))
        self.tip(self.head_pill.canvas, lambda: "Zustand des Feeds. Grün = läuft, Zahl = verbundene Gegenstellen.")
        self.run_btn = ttk.Button(hdr, text="Start", style="Accent.TButton", compound="left",
                                  image=self._icon("play", "#ffffff"), command=self.toggle_run, width=8)
        self.run_btn.grid(row=0, column=4, rowspan=2, padx=(0, 10))
        self.tip(self.run_btn, "Feed mit den eingeschalteten Ausgaben starten bzw. stoppen (F5).")
        light = self.cfg.app.theme == "hell"
        theme_btn = ttk.Button(hdr, style="HeaderIcon.TButton", command=self.toggle_theme,
                               image=self._icon("moon" if light else "sun", p["header_text"], 20))
        theme_btn.grid(row=0, column=5, rowspan=2)
        self.tip(theme_btn, "Dunkle Darstellung (Nacht)" if light else "Helle Darstellung (Tag)")
        help_btn = ttk.Button(hdr, style="HeaderIcon.TButton", command=lambda: self.open_help(self._context_topic()),
                              image=self._icon("help", p["header_text"], 20))
        help_btn.grid(row=0, column=6, rowspan=2, padx=(4, 0))
        self.tip(help_btn, "Hilfe zum aktuellen Bereich (F1)")

    def _build_nav(self) -> None:
        tk, ttk, p, f = self.tk, self.ttk, self.p, self.f

        nav = ttk.Frame(self.root, style="Nav.TFrame", padding=(0, 12, 0, 8))
        nav.grid(row=1, column=0, sticky="ns")
        nav.rowconfigure(len(VIEWS), weight=1)
        self.nav_items = {}
        for i, (view, label, icon) in enumerate(VIEWS):
            row = tk.Frame(nav, bg=p["nav"], cursor="hand2")
            row.grid(row=i, column=0, sticky="ew", pady=1)
            bar = tk.Frame(row, width=4, bg=p["nav"])
            bar.pack(side="left", fill="y")
            lab = tk.Label(row, text=f"  {label}", compound="left", anchor="w", bg=p["nav"], fg=p["dim"],
                           font=f.base, padx=14, pady=int(9 * self.scale), width=14)
            lab.pack(side="left", fill="x", expand=True)
            for w in (row, lab):
                w.bind("<Button-1>", lambda e, v=view: self.show(v))
                w.bind("<Enter>", lambda e, v=view: self._nav_hover(v, True))
                w.bind("<Leave>", lambda e, v=view: self._nav_hover(v, False))
            self.nav_items[view] = (row, bar, lab, icon)
            self.tip(lab, f"{label} (Strg+{i + 1})")
        from . import __version__

        ttk.Label(nav, text=f"dronebridge {__version__}", background=p["nav"], foreground=p["faint"],
                  font=f.small).grid(row=len(VIEWS) + 1, column=0, sticky="sw", padx=18)

    def _nav_hover(self, view: str, inside: bool) -> None:
        if view == self.view:
            return
        row, bar, lab, _ = self.nav_items[view]
        from .gui_theme import mix

        bg = mix(self.p["nav"], self.p["text"], 0.06) if inside else self.p["nav"]
        for w in (row, bar, lab):
            w.configure(bg=bg)

    def _section_head(self, parent, title: str, subtitle: str, row: int = 0):
        ttk = self.ttk
        head = ttk.Frame(parent)
        head.grid(row=row, column=0, sticky="ew", pady=(0, 10))
        head.columnconfigure(0, weight=1)
        ttk.Label(head, text=title, style="H1.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(head, text=subtitle, style="Dim.TLabel", wraplength=760, justify="left").grid(
            row=1, column=0, sticky="w")
        return head

    def _card(self, parent, row: int, title: str | None = None, pady=(0, 12)):
        ttk = self.ttk
        card = ttk.Frame(parent, style="Card.TFrame", padding=(16, 12))
        card.grid(row=row, column=0, sticky="ew", pady=pady)
        card.columnconfigure(1, weight=1)
        card.columnconfigure(0, minsize=int(190 * self.scale))
        if title:
            ttk.Label(card, text=title, style="CardH2.TLabel").grid(row=0, column=0, columnspan=3, sticky="w",
                                                                    pady=(0, 8))
        return card

    # outputs ----------------------------------------------------------------------------

    def _build_outputs(self, frame) -> None:
        tk, ttk, p, f = self.tk, self.ttk, self.p, self.f
        from .gui_help import CHIP_COLORS, OUTPUT_HELP
        from .gui_theme import Chip, Pill, ScrollFrame, Toggle, mix  # noqa: F401

        head = self._section_head(frame, "Ausgaben", "Schalter = Ausgabe beim nächsten Start aktiv. Adresse mit dem "
                                  "Kopier-Knopf übernehmen und in SitaWare HQ eintragen.")
        prev = ttk.Button(head, text="Vorschau", compound="left", image=self._icon("eye", p["text"]),
                          command=self.preview)
        prev.grid(row=0, column=1, rowspan=2, sticky="e")
        self.tip(prev, "Stream in einem kleinen Player anzeigen (ffplay), z. B. zur Kontrolle des Bildes.")

        if self.cfg.app.show_intro:
            accent_bg = mix(p["card"], p["accent"], 0.12)
            intro = tk.Frame(frame, bg=accent_bg, highlightthickness=0)
            intro.grid(row=1, column=0, sticky="ew", pady=(0, 12))
            tk.Frame(intro, bg=p["accent"], width=4).pack(side="left", fill="y")
            inner = tk.Frame(intro, bg=accent_bg, padx=14, pady=10)
            inner.pack(side="left", fill="both", expand=True)
            top = tk.Frame(inner, bg=accent_bg)
            top.pack(fill="x")
            tk.Label(top, text="Erste Schritte", font=f.h2, bg=accent_bg, fg=p["text"]).pack(side="left")
            close = ttk.Button(top, style="BgIcon.TButton", image=self._icon("close", p["dim"], 14),
                               command=self.hide_intro)
            close.pack(side="right")
            self.tip(close, "Hinweis ausblenden (unter „Quelle“ wieder einschaltbar)")
            more = tk.Label(top, text="Kurzanleitung öffnen ›", font=f.small, bg=accent_bg, fg=p["accent"],
                            cursor="hand2")
            more.pack(side="right", padx=10)
            more.bind("<Button-1>", lambda e: self.open_help("start"))
            steps = tk.Frame(inner, bg=accent_bg)
            steps.pack(fill="x", pady=(6, 0))
            for i, text in enumerate(INTRO_STEPS, start=1):
                tk.Label(steps, text=f" {i} ", font=f.tiny_bold, bg=p["accent"], fg="#ffffff").pack(side="left")
                tk.Label(steps, text=f" {text}", font=f.small, bg=accent_bg, fg=p["text"]).pack(side="left",
                                                                                                padx=(0, 16))
            self.intro = intro

        scroll = ScrollFrame(frame, p)
        scroll.outer.grid(row=2, column=0, sticky="nsew")
        frame.rowconfigure(2, weight=1)
        scroll.inner.columnconfigure(0, weight=1)
        self.cards: dict[str, dict] = {}
        rows = output_rows(self.cfg)
        main = [r for r in rows if OUTPUT_HELP[r["name"]].get("group") == "sitaware"]
        more = [r for r in rows if r not in main]
        ttk.Label(scroll.inner, text="FÜR SITAWARE HQ  ·  RTSP, RTMP, UDP-FEED-DRIVER", style="Dim.TLabel",
                  font=f.tiny_bold).grid(row=0, column=0, sticky="w", pady=(0, 6))
        main_box = ttk.Frame(scroll.inner)
        main_box.grid(row=1, column=0, sticky="ew")
        main_box.columnconfigure(0, weight=1)
        self.more_shown = any(r["enabled"] for r in more)
        self.more_head = tk.Label(scroll.inner, text="", font=f.tiny_bold, bg=p["bg"], fg=p["dim"], cursor="hand2",
                                  anchor="w")
        self.more_head.grid(row=2, column=0, sticky="w", pady=(10, 6))
        self.more_head.bind("<Button-1>", lambda e: self.toggle_more())
        self.tip(self.more_head, "CoT, SRT, JSON und KLV: laut Rückmeldung nicht für die Videoeinbindung in "
                                 "SitaWare HQ. Bleiben bis zur Entscheidung verfügbar.")
        self.more_box = ttk.Frame(scroll.inner)
        self.more_box.grid(row=3, column=0, sticky="ew")
        self.more_box.columnconfigure(0, weight=1)
        self._more_count = len(more)
        self._update_more()
        for i, row in enumerate(main + more):
            name = row["name"]
            parent = main_box if row in main else self.more_box
            card = ttk.Frame(parent, style="Card.TFrame", padding=(14, 10))
            card.grid(row=i, column=0, sticky="ew", pady=(0, 8), padx=(0, 4))
            card.columnconfigure(1, weight=1)
            toggle = Toggle(card, p, row["enabled"], command=lambda v, n=name: self.set_enabled(n, v),
                            scale=self.scale)
            toggle.grid(row=0, column=0, rowspan=2, sticky="w", padx=(0, 14))
            self.tip(toggle.canvas, "Ausgabe ein- oder ausschalten (nur im gestoppten Zustand, gilt beim nächsten Start)")
            top = ttk.Frame(card, style="Inner.TFrame")
            top.grid(row=0, column=1, sticky="w")
            title = ttk.Label(top, text=row["title"], style="CardTitle.TLabel")
            title.pack(side="left")
            self.tip(title, OUTPUT_HELP[name]["short"])
            for chip in OUTPUT_HELP[name]["chips"]:
                Chip(top, p, chip, p[CHIP_COLORS[chip]], f.tiny_bold).pack(side="left", padx=(8, 0))
            bottom = ttk.Frame(card, style="Inner.TFrame")
            bottom.grid(row=1, column=1, sticky="ew", pady=(6, 0))
            bottom.columnconfigure(0, weight=1)
            addr = tk.StringVar(value=", ".join(row["addresses"]))
            entry = ttk.Entry(bottom, textvariable=addr, state="readonly", font=f.mono)
            entry.grid(row=0, column=0, sticky="ew")
            copy = ttk.Button(bottom, style="Icon.TButton", image=self._icon("copy", p["text"]),
                              command=lambda n=name: self.copy_address(n))
            copy.grid(row=0, column=1, padx=(6, 0))
            self.tip(copy, "Adresse in die Zwischenablage kopieren")
            gear = ttk.Button(bottom, style="Icon.TButton", image=self._icon("gear", p["text"]),
                              command=lambda n=name: self.open_options(n))
            gear.grid(row=0, column=2)
            self.tip(gear, "Einstellungen dieser Ausgabe: Ziel-IP, Port, Modus")
            info = ttk.Button(bottom, style="Icon.TButton", image=self._icon("help", p["text"]),
                              command=lambda n=name: self.open_help(f"out:{n}"))
            info.grid(row=0, column=3)
            self.tip(info, "Was ist das? Wie in SitaWare HQ testen?")
            right = ttk.Frame(card, style="Inner.TFrame")
            right.grid(row=0, column=2, rowspan=2, sticky="ne", padx=(16, 0))
            pill = Pill(right, p, f.small, height=int(24 * self.scale), maxwidth=int(300 * self.scale))
            pill.pack(anchor="e")
            test = tk.StringVar(value="")
            ttk.Label(right, textvariable=test, style="CardDim.TLabel").pack(anchor="e", pady=(6, 0))
            self.cards[name] = {"toggle": toggle, "address": addr, "pill": pill, "test": test, "copy": copy}

    # source -----------------------------------------------------------------------------

    def _build_source(self, frame) -> None:
        tk, ttk, p = self.tk, self.ttk, self.p
        from .gui_theme import THEME_LABELS, Toggle

        from .gui_theme import ScrollFrame

        self._section_head(frame, "Quelle und Einstellungen", "Woher Bild und Position kommen. Bisher nur der "
                           "Simulator; echte Drohnen folgen später.")
        self.source_note = ttk.Label(frame, text="", style="Dim.TLabel")
        self.source_note.grid(row=1, column=0, sticky="w", pady=(0, 6))
        scroll = ScrollFrame(frame, p)
        scroll.outer.grid(row=2, column=0, sticky="nsew")
        frame.rowconfigure(2, weight=1)
        scroll.inner.columnconfigure(0, weight=1)
        frame = scroll.inner

        sim = self._card(frame, 2, "Simulator")
        ttk.Label(sim, text="Szenario", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 16))
        self.scenario = tk.StringVar(value=self._label_for(self.cfg.source.scenario))
        self.scenario_box = ttk.Combobox(sim, textvariable=self.scenario, state="readonly", width=52,
                                         values=[label for _, label in self.choices])
        self.scenario_box.grid(row=1, column=1, sticky="w", pady=3)
        self.scenario_box.bind("<<ComboboxSelected>>", lambda e: self._source_changed())
        self.tip(self.scenario_box, "Welcher simulierte Flug gezeigt wird. Havelberger Dom nutzt echte Geodaten "
                                    "(beim ersten Start ca. 1 Minute Ladezeit).")
        self.scenario_desc = tk.StringVar(value=self._scenario_description(self.cfg.source.scenario))
        ttk.Label(sim, textvariable=self.scenario_desc, style="CardDim.TLabel", wraplength=620).grid(
            row=2, column=1, sticky="w", pady=(0, 8))
        ttk.Label(sim, text="Auflösung", style="Card.TLabel").grid(row=3, column=0, sticky="w")
        res = resolution_label(self.cfg.video.width, self.cfg.video.height)
        self.resolution = tk.StringVar(value=res)
        self.resolution_box = ttk.Combobox(sim, textvariable=self.resolution, state="readonly", width=24,
                                           values=list(RESOLUTIONS) + ([] if res in RESOLUTIONS else [res]))
        self.resolution_box.grid(row=3, column=1, sticky="w", pady=3)
        self.resolution_box.bind("<<ComboboxSelected>>", lambda e: self._source_changed())
        self.tip(self.resolution_box, "Bildgröße des Videos. Ohne Grafikkarte „schonend“ wählen.")
        ttk.Label(sim, text="Telemetrie im Bild", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=(6, 0))
        self.hud_toggle = Toggle(sim, p, self.cfg.video.hud, command=lambda v: self._source_changed(),
                                 scale=self.scale)
        self.hud_toggle.grid(row=4, column=1, sticky="w", pady=(6, 0))
        self.tip(self.hud_toggle.canvas, "Position, Höhe und Winkel als Text ins Videobild einblenden")

        net = self._card(frame, 3, "Netzwerk")
        ttk.Label(net, text="Bindeadresse", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 16))
        self.bind_var = tk.StringVar(value=self.cfg.network.bind)
        bind_entry = ttk.Entry(net, textvariable=self.bind_var, width=20, font=self.f.mono)
        bind_entry.grid(row=1, column=1, sticky="w")
        bind_entry.bind("<Return>", lambda e: self._bind_changed())
        bind_entry.bind("<FocusOut>", lambda e: self._bind_changed())
        self.tip(bind_entry, "0.0.0.0 = auf allen Netzwerkkarten erreichbar. Eine IP dieses Rechners begrenzt "
                             "die Server-Ausgaben auf diese Netzwerkkarte.")
        from .rtsp import local_ip

        ttk.Label(net, text=f"IP dieses Rechners: {local_ip() or 'unbekannt'}   ·   Keine Anmeldung an den "
                            "Ausgaben: Zugriff per Firewall begrenzen.", style="CardDim.TLabel").grid(
            row=2, column=1, sticky="w", pady=(4, 0))

        app = self._card(frame, 4, "Anwendung")
        ttk.Label(app, text="Beim Öffnen starten", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 16))
        auto = Toggle(app, p, self.cfg.app.autostart, scale=self.scale,
                      command=lambda v: self.save_config({"app": {"autostart": bool(v)}}))
        auto.grid(row=1, column=1, sticky="w", pady=3)
        self.tip(auto.canvas, "Feed automatisch starten, wenn die Anwendung geöffnet wird")
        ttk.Label(app, text="Hinweis „Erste Schritte“", style="Card.TLabel").grid(row=2, column=0, sticky="w")
        self.intro_toggle = Toggle(app, p, self.cfg.app.show_intro, scale=self.scale, command=self._intro_changed)
        self.intro_toggle.grid(row=2, column=1, sticky="w", pady=3)
        ttk.Label(app, text="Darstellung", style="Card.TLabel").grid(row=3, column=0, sticky="w")
        self.theme_var = tk.StringVar(value=THEME_LABELS[self.cfg.app.theme])
        theme_box = ttk.Combobox(app, textvariable=self.theme_var, state="readonly", width=24,
                                 values=list(THEME_LABELS.values()))
        theme_box.grid(row=3, column=1, sticky="w", pady=3)
        theme_box.bind("<<ComboboxSelected>>", lambda e: self.set_theme(
            next(k for k, v in THEME_LABELS.items() if v == self.theme_var.get())))
        cfgrow = ttk.Frame(app, style="Inner.TFrame")
        cfgrow.grid(row=4, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(cfgrow, text="config.toml öffnen", compound="left", image=self._icon("file", p["text"]),
                   command=self.open_config).pack(side="left")
        ttk.Label(cfgrow, text="  Alle Einstellungen als Textdatei (für Fortgeschrittene).",
                  style="CardDim.TLabel").pack(side="left")

    # selftest ---------------------------------------------------------------------------

    def _build_selftest(self, frame) -> None:
        tk, ttk, p = self.tk, self.ttk, self.p

        self._section_head(frame, "Selbsttest", "Prüft jede eingeschaltete Ausgabe wie ein Empfänger: Verbindung, "
                           "Bild, Positionsdaten (KLV), Zeitgleichheit, Position. Läuft auf eigenen Testadressen "
                           "und stört den laufenden Feed nicht.")
        bar = self._card(frame, 1)
        self.test_btn = ttk.Button(bar, text="Selbsttest starten", style="Accent.TButton", compound="left",
                                   image=self._icon("test", "#ffffff"), command=self.selftest)
        self.test_btn.grid(row=0, column=0, sticky="w")
        self.tip(self.test_btn, "Dauert je nach Szenario 20 Sekunden bis einige Minuten.")
        self.result_btn = ttk.Button(bar, text="Ergebnisblatt öffnen", compound="left",
                                     image=self._icon("file", p["text"]), command=self.open_result)
        self.result_btn.grid(row=0, column=2, sticky="e")
        self.tip(self.result_btn, "Ergebnisblatt (Markdown) mit Teil 2 zum Ausfüllen für den Test in SitaWare HQ")
        self.test_progress = ttk.Progressbar(bar, mode="indeterminate", length=220)
        self.test_progress.grid(row=0, column=1, sticky="w", padx=16)
        self.test_progress.grid_remove()
        self.test_state = tk.StringVar(value="Noch kein Selbsttest in dieser Sitzung.")
        ttk.Label(bar, textvariable=self.test_state, style="CardDim.TLabel").grid(row=1, column=0, columnspan=3,
                                                                                 sticky="w", pady=(8, 0))

        table = ttk.Frame(frame, style="Card.TFrame", padding=1)
        table.grid(row=2, column=0, sticky="nsew")
        frame.rowconfigure(2, weight=1)
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        cols = ("ergebnis", "verbindung", "video", "klv", "pts", "position")
        self.tree = ttk.Treeview(table, columns=cols, show="tree headings", selectmode="browse", height=8)
        self.tree.heading("#0", text="AUSGABE", anchor="w")
        k = self.scale
        self.tree.column("#0", width=int(205 * k), minwidth=int(150 * k), stretch=False)
        for col, text, width in zip(cols, ("ERGEBNIS", "VERBINDUNG", "VIDEO", "KLV", "PTS GLEICH", "POSITION"),
                                    (86, 118, 140, 118, 122, 150)):
            self.tree.heading(col, text=text, anchor="w")
            self.tree.column(col, width=int(width * k), minwidth=int(60 * k), anchor="w", stretch=(col == "position"))
        self.tree.tag_configure("ok", foreground=p["ok"])
        self.tree.tag_configure("fail", foreground=p["error"])
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_test_detail())
        self.test_detail = tk.StringVar(value="Zeile anklicken für Einzelheiten.")
        ttk.Label(frame, textvariable=self.test_detail, style="Dim.TLabel", wraplength=900, justify="left").grid(
            row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Label(frame, text="Teil 2 des Ergebnisblatts (Test in SitaWare HQ: Bild? Position auf Karte? "
                              "Bemerkung) bitte von Hand ausfüllen.", style="Dim.TLabel").grid(
            row=4, column=0, sticky="w", pady=(4, 0))
        self._fill_results()

    # log ----------------------------------------------------------------------------------

    def _build_log(self, frame) -> None:
        tk, ttk, p, f = self.tk, self.ttk, self.p, self.f

        head = self._section_head(frame, "Protokoll", "Meldungen des Feeds und des Selbsttests. Bei Problemen "
                                  "stehen hier die Einzelheiten.")
        btns = ttk.Frame(head)
        btns.grid(row=0, column=1, rowspan=2, sticky="e")
        ttk.Button(btns, text="Kopieren", compound="left", image=self._icon("copy", p["text"]),
                   command=self.copy_log).pack(side="left")
        ttk.Button(btns, text="Leeren", command=self.clear_log).pack(side="left", padx=(8, 0))
        box = ttk.Frame(frame, style="Card.TFrame", padding=1)
        box.grid(row=1, column=0, sticky="nsew")
        frame.rowconfigure(1, weight=1)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.log = tk.Text(box, state="disabled", font=f.mono, wrap="word", bg=p["input"], fg=p["text"],
                           insertbackground=p["text"], relief="flat", bd=0, highlightthickness=0, padx=10, pady=8,
                           selectbackground=p["select"])
        self.log.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=sb.set)
        self.log.tag_configure("app", foreground=p["accent"])
        self.log.tag_configure("error", foreground=p["error"])
        self.log.tag_configure("ok", foreground=p["ok"])
        self.log.configure(state="normal")
        for line in self.log_lines:
            self.log.insert("end", line + "\n", self._log_tag(line))
        self.log.see("end")
        self.log.configure(state="disabled")

    # help ---------------------------------------------------------------------------------

    def _build_help(self, frame) -> None:
        tk, ttk, p, f = self.tk, self.ttk, self.p, self.f
        from .gui_help import topics

        self._section_head(frame, "Hilfe", "Kurzanleitung, Erklärungen zu jeder Ausgabe und Lösungen für häufige "
                           "Probleme. Tipp: Mit der Maus auf einem Element verweilen zeigt eine kurze Erklärung.")
        body = ttk.Frame(frame)
        body.grid(row=1, column=0, sticky="nsew")
        frame.rowconfigure(1, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        self.topics = {tid: (title, blocks) for tid, title, blocks in topics()}
        self.topic_tree = ttk.Treeview(body, show="tree", selectmode="browse")
        self.topic_tree.column("#0", width=int(250 * self.scale))
        for tid, (title, _) in self.topics.items():
            self.topic_tree.insert("", "end", iid=tid, text=title)
        self.topic_tree.grid(row=0, column=0, sticky="ns", padx=(0, 12))
        self.topic_tree.bind("<<TreeviewSelect>>", lambda e: self._show_topic())
        box = ttk.Frame(body, style="Card.TFrame", padding=1)
        box.grid(row=0, column=1, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.help_text = tk.Text(box, wrap="word", bg=p["card"], fg=p["text"], relief="flat", bd=0,
                                 highlightthickness=0, padx=22, pady=16, cursor="arrow", font=f.base,
                                 selectbackground=p["select"])
        self.help_text.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.help_text.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.help_text.configure(yscrollcommand=sb.set)
        self.topic_tree.selection_set(self.help_topic)
        self._show_topic()

    def _show_topic(self) -> None:
        sel = self.topic_tree.selection()
        if not sel:
            return
        self.help_topic = sel[0]
        render_topic(self.help_text, self.topics[sel[0]][1], self.p, self.f)

    def _build_statusbar(self) -> None:
        ttk = self.ttk
        bar = ttk.Frame(self.root, style="Status.TFrame", padding=(16, 4))
        bar.grid(row=2, column=0, columnspan=2, sticky="ew")
        bar.columnconfigure(0, weight=1)
        self.status_msg = self.tk.StringVar(value=self._config_line())
        msg = ttk.Label(bar, textvariable=self.status_msg, style="Status.TLabel")
        msg.grid(row=0, column=0, sticky="w")
        self.tip(msg, lambda: f"Konfigurationsdatei: {self.cfg.path}")
        ttk.Label(bar, text="F1 Hilfe   ·   F5 Start/Stopp   ·   Strg+1…5 Bereiche", style="Status.TLabel").grid(
            row=0, column=1, sticky="e")

    # -- helpers ------------------------------------------------------------------------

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

    def _config_line(self) -> str:
        path = str(self.cfg.path)
        if len(path) > 70:
            path = "…" + path[-68:]
        return f"Konfiguration: {path}"

    def _scenario_description(self, name: str) -> str:
        if name not in self._descriptions:
            try:
                from .scenario import load_preset

                self._descriptions[name] = load_preset(name).description
            except Exception:  # noqa: BLE001
                self._descriptions[name] = ""
        return self._descriptions[name]

    def _context_topic(self) -> str:
        return {"outputs": "ausgaben", "source": "netzwerk", "selftest": "selbsttest", "log": "probleme"}.get(
            self.view, self.help_topic)

    def show(self, view: str) -> None:
        self.view = view
        self.views[view].tkraise()
        for v, (row, bar, lab, icon) in self.nav_items.items():
            sel = v == view
            bg = self.p["nav_sel"] if sel else self.p["nav"]
            row.configure(bg=bg)
            bar.configure(bg=self.p["accent"] if sel else bg)
            lab.configure(bg=bg, fg=self.p["text"] if sel else self.p["dim"], font=self.f.bold if sel else self.f.base,
                          image=self._icon(icon, self.p["accent"] if sel else self.p["dim"], 20))

    def open_help(self, topic: str = "start") -> None:
        self.show("help")
        if topic in self.topics:
            self.topic_tree.selection_set(topic)
            self.topic_tree.see(topic)
            self._show_topic()

    def flash(self, text: str, ms: int = 3500) -> None:
        self.status_msg.set(text)
        if self._flash_after is not None:
            try:
                self.root.after_cancel(self._flash_after)
            except Exception:  # noqa: BLE001
                pass
        self._flash_after = self.root.after(ms, lambda: self.status_msg.set(self._config_line()))

    def save_config(self, changes: dict) -> bool:
        try:
            self.cfg.update_file(changes)
        except (OSError, ConfigError) as exc:
            self.append(f"[app] Konfiguration nicht gespeichert: {exc}")
            return False
        return True

    def _save_source(self) -> bool:
        width, height = parse_resolution(self.resolution.get())
        return self.save_config({"source": {"scenario": self._name_for(self.scenario.get())},
                                 "video": {"width": width, "height": height, "hud": bool(self.hud_toggle.get())}})

    def _source_changed(self) -> None:
        self.scenario_desc.set(self._scenario_description(self._name_for(self.scenario.get())))
        if self._save_source():
            self.flash("Quelle gespeichert (gilt beim nächsten Start)")

    def _bind_changed(self) -> None:
        import ipaddress

        value = self.bind_var.get().strip()
        if value == self.cfg.network.bind:
            return
        try:
            ipaddress.ip_address(value)
        except ValueError:
            self.flash(f"„{value}“ ist keine gültige IP-Adresse")
            self.bind_var.set(self.cfg.network.bind)
            return
        if self.save_config({"network": {"bind": value}}):
            self.refresh_addresses()
            self.flash("Bindeadresse gespeichert (gilt beim nächsten Start)")

    def _intro_changed(self, value: bool) -> None:
        if self.save_config({"app": {"show_intro": bool(value)}}):
            self.build()
            self.show("source")

    def _update_more(self) -> None:
        arrow = "▾" if self.more_shown else "▸"
        self.more_head.configure(text=f"{arrow}  WEITERE AUSGABEN ({self._more_count})  ·  NICHT FÜR DIE "
                                      "VIDEOEINBINDUNG IN SITAWARE HQ")
        if self.more_shown:
            self.more_box.grid()
        else:
            self.more_box.grid_remove()

    def toggle_more(self) -> None:
        self.more_shown = not self.more_shown
        self._update_more()

    def hide_intro(self) -> None:
        if self.save_config({"app": {"show_intro": False}}):
            self.build()

    def set_theme(self, theme: str) -> None:
        if theme != self.cfg.app.theme and self.save_config({"app": {"theme": theme}}):
            self.build()

    def toggle_theme(self) -> None:
        self.set_theme("dunkel" if self.cfg.app.theme == "hell" else "hell")

    def refresh_addresses(self) -> None:
        for row in output_rows(self.cfg):
            self.cards[row["name"]]["address"].set(", ".join(row["addresses"]))

    def set_enabled(self, name: str, value: bool) -> None:
        if self.save_config({f"outputs.{name}": {"enabled": bool(value)}}):
            self.flash(f"{name} {'eingeschaltet' if value else 'ausgeschaltet'} (gilt beim nächsten Start)")
            self.refresh()
            if value and needs_target(self.cfg, name):
                self.open_options(name, hint="Bitte das Ziel eintragen: IP-Adresse des SitaWare-Rechners und Port "
                                             "(SitaWare UDP-Feed-Driver: 12345). Sonst gehen die Daten nur an "
                                             "diesen Rechner.")
        else:
            self.cards[name]["toggle"].set(not value)

    @staticmethod
    def _log_tag(line: str) -> str:
        if line.startswith("[app]"):
            return "app"
        low = line.lower()
        if "fehler" in low or "error" in low or "nicht gefunden" in low:
            return "error"
        if "in ordnung" in low or line.strip().startswith("OK "):
            return "ok"
        return ""

    def append(self, line: str) -> None:
        self.log_lines.append(line)
        if len(self.log_lines) > 3000:
            del self.log_lines[:500]
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n", self._log_tag(line))
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 3000:
            self.log.delete("1.0", f"{lines - 3000}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def copy_log(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(self.log_lines))
        self.flash("Protokoll kopiert")

    def clear_log(self) -> None:
        self.log_lines.clear()
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    # -- actions ------------------------------------------------------------------------

    def toggle_run(self) -> None:
        if self.ctl.running:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        if self.ctl.running or self._stopping:
            return
        if not self._save_source():
            return
        enabled = self.cfg.enabled_outputs()
        if not enabled:
            self.flash("Keine Ausgabe eingeschaltet – bitte mindestens einen Schalter setzen")
            self.append("[app] Keine Ausgabe eingeschaltet. Bitte unter „Ausgaben“ mindestens einen Schalter setzen.")
            self.show("outputs")
            return
        self.refresh_addresses()
        self.append(f"[app] Starte: Szenario '{self.cfg.source.scenario}', {self.resolution.get()}, "
                    f"Ausgaben: {', '.join(enabled)}")
        try:
            self.ctl.start(self.cfg.path)
        except OSError as exc:
            self.append(f"[app] Start fehlgeschlagen: {exc}")
            return
        self.refresh()

    def stop(self) -> None:
        if not self.ctl.running or self._stopping:
            return
        self._stopping = True
        self.refresh()
        threading.Thread(target=self._stop_worker, daemon=True).start()

    def _stop_worker(self) -> None:
        self.ctl.stop()
        self._stopping = False

    def copy_address(self, name: str) -> None:
        card = self.cards[name]
        text = card["address"].get()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        card["copy"].configure(image=self._icon("check", self.p["ok"]))
        self.root.after(1400, lambda: card["copy"].winfo_exists() and card["copy"].configure(
            image=self._icon("copy", self.p["text"])))
        self.flash(f"Adresse kopiert: {text}")

    def open_options(self, name: str, hint: str = "") -> None:
        if self.dialog is not None:
            try:
                self.dialog.close()
            except Exception:  # noqa: BLE001
                pass
        self.dialog = OptionsDialog(self, name, hint=hint)

    def preview(self) -> None:
        from .encoder import find_tool

        target = preview_target(self.cfg)
        if target is None:
            self.flash("Vorschau braucht eine eingeschaltete RTSP-Ausgabe oder RTMP im Modus listen")
            return
        if not self.ctl.running:
            self.flash("Vorschau: erst den Feed starten")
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
            self.flash("Keine Ausgabe eingeschaltet – der Selbsttest prüft die eingeschalteten Ausgaben")
            return
        path = default_result_path(self.cfg)
        self.append(f"[app] Selbsttest der Ausgaben {', '.join(self.cfg.enabled_outputs())} ...")
        try:
            self.st.start(self.cfg.path, path)
        except OSError as exc:
            self.append(f"[app] Selbsttest konnte nicht starten: {exc}")
            return
        self._selftest_reported = False
        self.show("selftest")
        self.refresh()

    def _fill_results(self) -> None:
        self.tree.delete(*self.tree.get_children())
        res = self.st.results
        for card in getattr(self, "cards", {}).values():
            card["test"].set("")
        if not res:
            return
        from .modules import MODULES

        def cell(r, label):
            c = next((c for c in r["checks"] if c["label"] == label), None)
            if c is None and label == "Verbindung":
                c = next((c for c in r["checks"] if c["label"] == "Werkzeug"), None)
            if c is None:
                return "–"
            if c["ok"] is None:
                return "– entfällt"
            return ("✔ " if c["ok"] else "✘ ") + short_detail(c["detail"])

        for r in res.get("results", []):
            title = MODULES[r["name"]].title if r["name"] in MODULES else r["name"]
            values = ("✔ OK" if r["ok"] else "✘ Fehler", cell(r, "Verbindung"), cell(r, "Video"), cell(r, "KLV"),
                      cell(r, "PTS gleich"), cell(r, "Position"))
            self.tree.insert("", "end", iid=r["name"], text=title, values=values, tags=("ok" if r["ok"] else "fail",))
            if r["name"] in getattr(self, "cards", {}):
                self.cards[r["name"]]["test"].set("Selbsttest: ✔ in Ordnung" if r["ok"] else "Selbsttest: ✘ Fehler")

    def _show_test_detail(self) -> None:
        sel = self.tree.selection()
        if not sel or not self.st.results:
            return
        r = next((r for r in self.st.results.get("results", []) if r["name"] == sel[0]), None)
        if r is None:
            return
        lines = [f"{c['label']}: {c['detail']}" for c in r["checks"]]
        if r.get("error"):
            lines.insert(0, f"Fehler: {r['error']}")
        self.test_detail.set(f"{sel[0]} – Testadresse {r.get('test_address', '')}\n" + "\n".join(lines))

    def open_result(self) -> None:
        from .selftest import default_result_path

        path = self.st.result_path if self.st.result_path and self.st.result_path.is_file() \
            else default_result_path(self.cfg)
        if path.is_file():
            open_path(path)
            self.flash(f"Ergebnisblatt geöffnet: {path}")
        else:
            self.flash("Noch kein Ergebnisblatt vorhanden – erst den Selbsttest ausführen")

    def open_config(self) -> None:
        if self.cfg.path is None or not Path(self.cfg.path).is_file():
            self._save_source()
        open_path(Path(self.cfg.path))
        self.append(f"[app] {self.cfg.path} geöffnet. Nach dem Ändern die Anwendung neu starten.")

    # -- periodic update ------------------------------------------------------------------

    def refresh(self) -> None:
        """Update all state-dependent parts of the window."""
        from .selftest import default_result_path

        p = self.p
        running = self.ctl.running
        if self._stopping:
            head, color = "WIRD BEENDET …", p["warn"]
        elif running:
            phase = self.ctl.phase
            if phase == "läuft":
                n = self.ctl.viewers
                head, color = f"LÄUFT  ·  {n} Verbindung{'en' if n != 1 else ''}", p["ok"]
            elif phase.startswith("lädt"):
                head, color = "LÄDT GEODATEN …", p["warn"]
            else:
                head, color = "STARTET …", p["warn"]
        else:
            code = self.ctl.proc.returncode if self.ctl.proc is not None else None
            head, color = ("GESTOPPT", p["off"]) if code in (None, 0) else (f"BEENDET MIT FEHLER ({code})", p["error"])
        self.head_pill.set(head, color)
        busy = running or self._stopping
        self.run_btn.configure(text="Stopp" if busy else "Start", style="Danger.TButton" if busy else "Accent.TButton",
                               image=self._icon("stop" if busy else "play", "#ffffff"),
                               state="disabled" if self._stopping else "normal")
        for name, card in self.cards.items():
            st = self.ctl.statuses.get(name)
            text, key = status_view(st, card["toggle"].get(), running)
            card["pill"].set(text, p[key])
            card["toggle"].set_enabled(not busy)
            if st and st.get("addresses"):
                card["address"].set(", ".join(st["addresses"]))
        for widget in (self.scenario_box, self.resolution_box):
            widget.configure(state="disabled" if busy else "readonly")
        self.hud_toggle.set_enabled(not busy)
        self.source_note.configure(text="Der Feed läuft: Szenario, Auflösung und Einblendung lassen sich nur im "
                                        "gestoppten Zustand ändern." if busy else "")
        if self.st.running:
            self.test_btn.configure(text="Selbsttest abbrechen", style="Danger.TButton",
                                    image=self._icon("stop", "#ffffff"))
            self.test_progress.grid()
            self.test_progress.start(12)
            self.test_state.set("Selbsttest läuft … (je nach Szenario 20 Sekunden bis einige Minuten)")
        else:
            self.test_btn.configure(text="Selbsttest starten", style="Accent.TButton",
                                    image=self._icon("test", "#ffffff"))
            self.test_progress.stop()
            self.test_progress.grid_remove()
        exists = default_result_path(self.cfg).is_file() or bool(self.st.result_path and self.st.result_path.is_file())
        self.result_btn.configure(state="normal" if exists else "disabled")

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
        if not self._selftest_reported and not self.st.running:
            self._selftest_reported = True
            verdict = self.st.verdict()
            name = self.st.result_path.name if self.st.result_path else "selftest-ergebnis.md"
            self.test_state.set(f"Letzter Selbsttest: {verdict}.  Ergebnisblatt: {name} (neben config.toml)")
            self._fill_results()
            self.flash(f"Selbsttest: {verdict}")
        try:
            self.refresh()
        except Exception as exc:  # noqa: BLE001 - never let the update loop die
            self.log_lines.append(f"[app] Anzeigefehler: {exc}")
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
        if messagebox.askyesno(APP_NAME, hint + f"\n\nRTSP-Ausgaben jetzt auf Port {alt} umstellen?"):
            if self.save_config(rtsp_port_changes(self.cfg, 554, alt)):
                self.refresh_addresses()
                self.stop()
                self.root.after(2500, self.start)

    def on_close(self) -> None:
        try:
            self._save_source()
        except Exception:  # noqa: BLE001
            pass
        self.st.cancel()
        if self.ctl.running:
            self.head_pill.set("WIRD BEENDET …", self.p["warn"])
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
