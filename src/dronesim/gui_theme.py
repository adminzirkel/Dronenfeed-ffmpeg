"""Look of the desktop app: colour palettes (night/day), fonts, ttk styles, icons and small custom
widgets (toggle switch, status pill, chips, tooltips, scrollable frame).

Style: dark, flat, high-contrast surface as common in command-and-control software, with a header
bar, a navigation rail and clear status colours. No external theme packages (offline, no new
dependency); icons are drawn with Pillow at runtime.
"""

from __future__ import annotations

import base64
import io
import sys
from dataclasses import dataclass

PALETTES = {
    "dunkel": {
        "bg": "#14181d", "panel": "#1b2027", "card": "#222932", "card_hi": "#29313b", "input": "#11161b",
        "border": "#333d48", "text": "#e4e9ee", "dim": "#93a0ad", "faint": "#66727e",
        "header": "#0d1115", "header_text": "#eef2f5", "accent": "#2f9fe0", "accent_hi": "#4cb3ee",
        "accent_text": "#ffffff", "ok": "#3fbf6a", "warn": "#e2a829", "error": "#f05a52", "off": "#6b7682",
        "nav": "#171c22", "nav_sel": "#232b34", "select": "#1f4f73",
    },
    "hell": {
        "bg": "#eceff2", "panel": "#f6f7f9", "card": "#ffffff", "card_hi": "#f2f5f8", "input": "#f7f9fb",
        "border": "#d3d9df", "text": "#18212a", "dim": "#55636f", "faint": "#8a96a1",
        "header": "#18222c", "header_text": "#eef2f5", "accent": "#0b72b9", "accent_hi": "#1786d1",
        "accent_text": "#ffffff", "ok": "#1d8a43", "warn": "#a86a00", "error": "#cc2f2f", "off": "#8a96a1",
        "nav": "#e3e8ec", "nav_sel": "#ffffff", "select": "#cfe3f3",
    },
}
THEME_LABELS = {"dunkel": "Nacht (dunkel)", "hell": "Tag (hell)"}


def mix(c1: str, c2: str, t: float) -> str:
    """Colour between c1 (t=0) and c2 (t=1)."""
    a = [int(c1[i : i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i : i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


@dataclass
class Fonts:
    base: tuple
    small: tuple
    bold: tuple
    title: tuple
    h1: tuple
    h2: tuple
    mono: tuple
    tiny_bold: tuple


def pick_fonts(root) -> Fonts:
    import tkinter.font as tkfont

    fams = set(tkfont.families(root))
    sans = next((f for f in ("Segoe UI", "Noto Sans", "Cantarell", "Ubuntu", "DejaVu Sans", "Liberation Sans")
                 if f in fams), "TkDefaultFont")
    mono = next((f for f in ("Cascadia Mono", "Consolas", "Noto Sans Mono", "DejaVu Sans Mono", "Liberation Mono")
                 if f in fams), "TkFixedFont")
    return Fonts(base=(sans, 10), small=(sans, 9), bold=(sans, 10, "bold"), title=(sans, 15, "bold"),
                 h1=(sans, 14, "bold"), h2=(sans, 11, "bold"), mono=(mono, 10), tiny_bold=(sans, 8, "bold"))


def ui_scale(root) -> float:
    try:
        return max(1.0, round(root.winfo_fpixels("1i") / 96 * 4) / 4)
    except Exception:  # noqa: BLE001
        return 1.0


# -- ttk styles ------------------------------------------------------------------------------


def apply_style(root, p: dict, f: Fonts) -> None:
    from tkinter import ttk

    style = ttk.Style(root)
    style.theme_use("clam")
    root.configure(background=p["bg"])
    style.configure(".", background=p["bg"], foreground=p["text"], fieldbackground=p["input"],
                    bordercolor=p["border"], lightcolor=p["border"], darkcolor=p["border"], troughcolor=p["panel"],
                    focuscolor=p["accent"], selectbackground=p["select"], selectforeground=p["text"],
                    insertcolor=p["text"], font=f.base, relief="flat")
    for name, bg in (("TFrame", p["bg"]), ("Panel.TFrame", p["panel"]), ("Card.TFrame", p["card"]),
                     ("Header.TFrame", p["header"]), ("Nav.TFrame", p["nav"]), ("Status.TFrame", p["header"])):
        style.configure(name, background=bg)
    style.configure("Card.TFrame", bordercolor=p["border"], relief="solid", borderwidth=1)
    style.configure("Inner.TFrame", background=p["card"], relief="flat", borderwidth=0)
    labels = {
        "TLabel": (p["bg"], p["text"], f.base), "Dim.TLabel": (p["bg"], p["dim"], f.base),
        "H1.TLabel": (p["bg"], p["text"], f.h1), "H2.TLabel": (p["bg"], p["text"], f.h2),
        "Card.TLabel": (p["card"], p["text"], f.base), "CardDim.TLabel": (p["card"], p["dim"], f.small),
        "CardTitle.TLabel": (p["card"], p["text"], f.bold), "CardH2.TLabel": (p["card"], p["text"], f.h2),
        "Panel.TLabel": (p["panel"], p["text"], f.base), "PanelDim.TLabel": (p["panel"], p["dim"], f.small),
        "Header.TLabel": (p["header"], p["header_text"], f.base),
        "HeaderTitle.TLabel": (p["header"], p["header_text"], f.title),
        "HeaderDim.TLabel": (p["header"], mix(p["header_text"], p["header"], 0.4), f.small),
        "Status.TLabel": (p["header"], mix(p["header_text"], p["header"], 0.35), f.small),
        "Error.TLabel": (p["card"], p["error"], f.small),
    }
    for name, (bg, fg, font) in labels.items():
        style.configure(name, background=bg, foreground=fg, font=font)

    style.configure("TButton", background=p["card_hi"], foreground=p["text"], bordercolor=p["border"],
                    lightcolor=p["card_hi"], darkcolor=p["card_hi"], padding=(12, 6), font=f.base, focusthickness=0)
    style.map("TButton", background=[("disabled", p["card"]), ("pressed", p["border"]), ("active", p["border"])],
              foreground=[("disabled", p["faint"])], lightcolor=[("active", p["border"])],
              darkcolor=[("active", p["border"])])
    style.configure("Accent.TButton", background=p["accent"], foreground=p["accent_text"], bordercolor=p["accent"],
                    lightcolor=p["accent"], darkcolor=p["accent"], font=f.bold, padding=(16, 7))
    style.map("Accent.TButton", background=[("disabled", p["border"]), ("pressed", p["accent"]), ("active", p["accent_hi"])],
              lightcolor=[("active", p["accent_hi"])], darkcolor=[("active", p["accent_hi"])],
              foreground=[("disabled", p["faint"])])
    style.configure("Danger.TButton", background=p["error"], foreground="#ffffff", bordercolor=p["error"],
                    lightcolor=p["error"], darkcolor=p["error"], font=f.bold, padding=(16, 7))
    style.map("Danger.TButton", background=[("active", mix(p["error"], "#ffffff", 0.15))],
              lightcolor=[("active", mix(p["error"], "#ffffff", 0.15))],
              darkcolor=[("active", mix(p["error"], "#ffffff", 0.15))])
    for name, bg in (("Icon.TButton", p["card"]), ("HeaderIcon.TButton", p["header"]), ("BgIcon.TButton", p["bg"])):
        style.configure(name, background=bg, bordercolor=bg, lightcolor=bg, darkcolor=bg, padding=(5, 4))
        hi = mix(bg, p["text"], 0.12)
        style.map(name, background=[("active", hi), ("pressed", hi)], lightcolor=[("active", hi)],
                  darkcolor=[("active", hi)], bordercolor=[("active", hi)])
    style.configure("Link.TButton", background=p["card"], foreground=p["accent"], bordercolor=p["card"],
                    lightcolor=p["card"], darkcolor=p["card"], padding=(2, 0), font=f.small)
    style.map("Link.TButton", foreground=[("active", p["accent_hi"])], background=[("active", p["card"])])

    style.configure("TEntry", fieldbackground=p["input"], foreground=p["text"], bordercolor=p["border"],
                    lightcolor=p["input"], darkcolor=p["input"], padding=(6, 4))
    style.map("TEntry", bordercolor=[("focus", p["accent"])], lightcolor=[("focus", p["accent"])],
              fieldbackground=[("readonly", p["input"]), ("disabled", p["card"])],
              foreground=[("disabled", p["faint"])])
    style.configure("TCombobox", fieldbackground=p["input"], background=p["card_hi"], foreground=p["text"],
                    arrowcolor=p["dim"], bordercolor=p["border"], lightcolor=p["input"], darkcolor=p["input"],
                    padding=(6, 4))
    style.map("TCombobox", fieldbackground=[("readonly", p["input"]), ("disabled", p["card"])],
              foreground=[("readonly", p["text"]), ("disabled", p["faint"])],
              selectbackground=[("readonly", p["input"])], selectforeground=[("readonly", p["text"])],
              bordercolor=[("focus", p["accent"])], arrowcolor=[("disabled", p["faint"])])
    root.option_add("*TCombobox*Listbox.background", p["card"])
    root.option_add("*TCombobox*Listbox.foreground", p["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["select"])
    root.option_add("*TCombobox*Listbox.selectForeground", p["text"])
    root.option_add("*TCombobox*Listbox.font", f.base)
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    style.configure("Vertical.TScrollbar", background=p["card_hi"], troughcolor=p["bg"], bordercolor=p["bg"],
                    arrowcolor=p["dim"], lightcolor=p["card_hi"], darkcolor=p["card_hi"], gripcount=0, arrowsize=12)
    style.map("Vertical.TScrollbar", background=[("active", p["border"])])
    style.configure("Horizontal.TProgressbar", background=p["accent"], troughcolor=p["card_hi"],
                    bordercolor=p["card_hi"], lightcolor=p["accent"], darkcolor=p["accent"], thickness=6)
    style.configure("Treeview", background=p["card"], fieldbackground=p["card"], foreground=p["text"],
                    bordercolor=p["border"], rowheight=int(26 * ui_scale(root)), font=f.base)
    style.map("Treeview", background=[("selected", p["select"])], foreground=[("selected", p["text"])])
    style.configure("Treeview.Heading", background=p["card_hi"], foreground=p["dim"], bordercolor=p["border"],
                    lightcolor=p["card_hi"], darkcolor=p["card_hi"], font=f.tiny_bold, padding=(6, 4))
    style.map("Treeview.Heading", background=[("active", p["border"])])


# -- icons ------------------------------------------------------------------------------------

ICON_NAMES = ("copy", "gear", "help", "play", "stop", "sun", "moon", "outputs", "source", "test", "log", "book",
              "check", "cross", "close", "eye", "file")


def _draw_icon(name: str, color: str, size: int):
    from PIL import Image, ImageDraw, ImageFont

    k = 4  # supersampling
    s = size * k
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w = max(k, int(s * 0.09))
    c = color
    m = s * 0.14
    if name == "copy":
        d.rounded_rectangle([m + s * 0.2, m, s - m, s - m - s * 0.2], radius=s * 0.08, outline=c, width=w)
        d.rounded_rectangle([m, m + s * 0.2, s - m - s * 0.2, s - m], radius=s * 0.08, outline=c, width=w,
                            fill=None)
    elif name == "gear":
        import math

        cx = cy = s / 2
        pts = []
        for i in range(16):
            r = s * (0.44 if i % 2 == 0 else 0.33)
            a = math.pi * 2 * (i / 16)
            for da in (-0.12, 0.12):
                pts.append((cx + r * math.cos(a + da), cy + r * math.sin(a + da)))
        d.polygon(pts, fill=c)
        r = s * 0.14
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(0, 0, 0, 0))
    elif name in ("help", "book"):
        d.ellipse([m, m, s - m, s - m], outline=c, width=w)
        font = ImageFont.load_default(int(s * 0.55))
        text = "?" if name == "help" else "i"
        box = d.textbbox((0, 0), text, font=font)
        d.text(((s - (box[2] - box[0])) / 2 - box[0], (s - (box[3] - box[1])) / 2 - box[1]), text, fill=c, font=font)
    elif name == "play":
        d.polygon([(s * 0.28, s * 0.18), (s * 0.82, s * 0.5), (s * 0.28, s * 0.82)], fill=c)
    elif name == "stop":
        d.rounded_rectangle([s * 0.24, s * 0.24, s * 0.76, s * 0.76], radius=s * 0.06, fill=c)
    elif name == "sun":
        import math

        r = s * 0.17
        d.ellipse([s / 2 - r, s / 2 - r, s / 2 + r, s / 2 + r], fill=c)
        for i in range(8):
            a = math.pi / 4 * i
            d.line([(s / 2 + s * 0.28 * math.cos(a), s / 2 + s * 0.28 * math.sin(a)),
                    (s / 2 + s * 0.42 * math.cos(a), s / 2 + s * 0.42 * math.sin(a))], fill=c, width=w)
    elif name == "moon":
        d.ellipse([m, m, s - m, s - m], fill=c)
        d.ellipse([m + s * 0.24, m - s * 0.08, s - m + s * 0.2, s - m - s * 0.22], fill=(0, 0, 0, 0))
    elif name == "outputs":  # broadcast
        cx, cy = s / 2, s * 0.62
        r = s * 0.08
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c)
        for rr in (0.22, 0.38):
            R = s * rr
            d.arc([cx - R, cy - R, cx + R, cy + R], 215, 325, fill=c, width=w)
        d.line([(cx, cy), (cx, s * 0.9)], fill=c, width=w)
    elif name == "source":  # quadcopter
        for x, y in ((0.27, 0.27), (0.73, 0.27), (0.27, 0.73), (0.73, 0.73)):
            r = s * 0.15
            d.ellipse([s * x - r, s * y - r, s * x + r, s * y + r], outline=c, width=w)
        d.line([(s * 0.27, s * 0.27), (s * 0.73, s * 0.73)], fill=c, width=w)
        d.line([(s * 0.73, s * 0.27), (s * 0.27, s * 0.73)], fill=c, width=w)
        r = s * 0.1
        d.rounded_rectangle([s / 2 - r, s / 2 - r, s / 2 + r, s / 2 + r], radius=s * 0.03, fill=c)
    elif name in ("test", "check"):
        if name == "test":
            d.ellipse([m, m, s - m, s - m], outline=c, width=w)
        d.line([(s * 0.3, s * 0.52), (s * 0.44, s * 0.66), (s * 0.72, s * 0.36)], fill=c, width=int(w * 1.3),
               joint="curve")
    elif name in ("cross", "close"):
        a, b = s * 0.3, s * 0.7
        d.line([(a, a), (b, b)], fill=c, width=w)
        d.line([(b, a), (a, b)], fill=c, width=w)
    elif name == "log":
        for i, y in enumerate((0.3, 0.5, 0.7)):
            d.line([(s * 0.22, s * y), (s * (0.78 if i != 2 else 0.6), s * y)], fill=c, width=w)
    elif name == "eye":
        d.ellipse([s * 0.1, s * 0.28, s * 0.9, s * 0.72], outline=c, width=w)
        r = s * 0.12
        d.ellipse([s / 2 - r, s / 2 - r, s / 2 + r, s / 2 + r], fill=c)
    elif name == "file":
        d.polygon([(s * 0.24, m), (s * 0.6, m), (s * 0.78, s * 0.32), (s * 0.78, s - m), (s * 0.24, s - m)],
                  outline=c, width=w)
        for y in (0.5, 0.64, 0.78):
            d.line([(s * 0.34, s * y), (s * 0.66, s * y)], fill=c, width=max(1, w // 2 + 1))
    im = im.resize((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue())


class Icons:
    """PhotoImages of all icons in a given colour; created lazily and cached (keeps references)."""

    def __init__(self, root, size: int = 18) -> None:
        self.root = root
        self.size = int(size * ui_scale(root))
        self._cache: dict = {}

    def get(self, name: str, color: str, size: int | None = None):
        import tkinter as tk

        size = int(size * ui_scale(self.root)) if size else self.size
        key = (name, color, size)
        if key not in self._cache:
            self._cache[key] = tk.PhotoImage(master=self.root, data=_draw_icon(name, color, size))
        return self._cache[key]


def app_logo(root, path, size: int = 30):
    """The program icon scaled for the header (Pillow -> PNG -> PhotoImage)."""
    import tkinter as tk

    from PIL import Image

    try:
        im = Image.open(path).convert("RGBA").resize((int(size * ui_scale(root)),) * 2, Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return tk.PhotoImage(master=root, data=base64.b64encode(buf.getvalue()))
    except Exception:  # noqa: BLE001 - cosmetic
        return None


# -- widgets ----------------------------------------------------------------------------------


class Toggle:
    """Switch (on/off) drawn on a canvas. ``command`` is called after a click with the new value."""

    def __init__(self, parent, p: dict, value: bool = False, command=None, bg: str | None = None, scale: float = 1.0):
        import tkinter as tk

        self.p = p
        self.w, self.h = int(38 * scale), int(20 * scale)
        self.value = bool(value)
        self.enabled = True
        self.command = command
        self.canvas = tk.Canvas(parent, width=self.w, height=self.h, highlightthickness=0, bd=0,
                                bg=bg or p["card"], cursor="hand2")
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<space>", self._click)
        self.draw()

    def grid(self, **kw):
        self.canvas.grid(**kw)
        return self

    def pack(self, **kw):
        self.canvas.pack(**kw)
        return self

    def set(self, value: bool) -> None:
        self.value = bool(value)
        self.draw()

    def get(self) -> bool:
        return self.value

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self.canvas.configure(cursor="hand2" if enabled else "arrow")
        self.draw()

    def invoke(self) -> None:
        self._click()

    def _click(self, _event=None) -> None:
        if not self.enabled:
            return
        self.value = not self.value
        self.draw()
        if self.command:
            self.command(self.value)

    def draw(self) -> None:
        c, p, w, h = self.canvas, self.p, self.w, self.h
        c.delete("all")
        track = p["accent"] if self.value else p["border"]
        knob = "#ffffff" if self.value else mix(p["text"], p["card"], 0.25)
        if not self.enabled:
            track = mix(track, p["card"], 0.55)
            knob = mix(knob, p["card"], 0.45)
        r = h / 2
        c.create_oval(1, 1, h - 1, h - 1, fill=track, outline=track)
        c.create_oval(w - h + 1, 1, w - 1, h - 1, fill=track, outline=track)
        c.create_rectangle(r, 1, w - r, h - 1, fill=track, outline=track)
        x = w - h + 3 if self.value else 3
        c.create_oval(x, 3, x + h - 6, h - 3, fill=knob, outline=knob)


class Pill:
    """Rounded status label with a coloured dot: e.g. ``● läuft · 1 verbunden``."""

    def __init__(self, parent, p: dict, font, bg: str | None = None, height: int = 24, maxwidth: int = 330,
                 fg: str | None = None):
        import tkinter as tk
        import tkinter.font as tkfont

        self.p = p
        self.font = tkfont.Font(font=font)
        self.h = height
        self.maxwidth = maxwidth
        self.bg = bg or p["card"]
        self.fg = fg or p["text"]  # base text colour on this background
        self.canvas = tk.Canvas(parent, height=height, width=60, highlightthickness=0, bd=0, bg=self.bg)
        self.text = ""
        self.color = p["off"]

    def grid(self, **kw):
        self.canvas.grid(**kw)
        return self

    def pack(self, **kw):
        self.canvas.pack(**kw)
        return self

    def set(self, text: str, color: str) -> None:
        if text == self.text and color == self.color:
            return
        self.text, self.color = text, color
        c, h = self.canvas, self.h
        shown = text
        while self.font.measure(shown) + h + 16 > self.maxwidth and len(shown) > 4:
            shown = shown[:-2].rstrip() + "…" if not shown.endswith("…") else shown[:-2] + "…"
        tw = self.font.measure(shown)
        w = tw + h + 14
        c.configure(width=w)
        c.delete("all")
        fill = mix(self.bg, color, 0.18)
        r = h / 2
        c.create_oval(0, 0, h, h, fill=fill, outline=fill)
        c.create_oval(w - h, 0, w, h, fill=fill, outline=fill)
        c.create_rectangle(r, 0, w - r, h, fill=fill, outline=fill)
        d = 4
        c.create_oval(r - d + 3, h / 2 - d, r + d + 3, h / 2 + d, fill=color, outline=color)
        c.create_text(h + 4, h / 2, text=shown, anchor="w", fill=mix(color, self.fg, 0.35), font=self.font)


class Chip:
    """Small rounded tag (e.g. VIDEO, KLV, POSITION)."""

    def __init__(self, parent, p: dict, text: str, color: str, font, bg: str | None = None):
        import tkinter as tk
        import tkinter.font as tkfont

        fnt = tkfont.Font(font=font)
        h = fnt.metrics("linespace") + 4
        w = fnt.measure(text) + 12
        bg = bg or p["card"]
        self.canvas = tk.Canvas(parent, width=w, height=h, highlightthickness=0, bd=0, bg=bg)
        fill = mix(bg, color, 0.2)
        r = h / 2
        c = self.canvas
        c.create_oval(0, 0, h, h, fill=fill, outline=fill)
        c.create_oval(w - h, 0, w, h, fill=fill, outline=fill)
        c.create_rectangle(r, 0, w - r, h, fill=fill, outline=fill)
        c.create_text(w / 2, h / 2, text=text, fill=mix(color, p["text"], 0.25), font=fnt)

    def pack(self, **kw):
        self.canvas.pack(**kw)
        return self


class Tooltip:
    """Help text that appears when the mouse rests on a widget."""

    def __init__(self, widget, text, p: dict, font, delay: int = 450, wrap: int = 360) -> None:
        self.widget, self.text, self.p, self.font, self.delay, self.wrap = widget, text, p, font, delay, wrap
        self._after = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after = self.widget.after(self.delay, self._show)

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except Exception:  # noqa: BLE001
                pass
            self._after = None

    def _show(self) -> None:
        import tkinter as tk

        text = self.text() if callable(self.text) else self.text
        if not text or self._tip is not None:
            return
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.configure(background=self.p["border"])
        label = tk.Label(tip, text=text, justify="left", wraplength=self.wrap, font=self.font,
                         background=mix(self.p["card"], self.p["text"], 0.06), foreground=self.p["text"],
                         padx=10, pady=7, bd=0)
        label.pack(padx=1, pady=1)
        tip.update_idletasks()
        top = self.widget.winfo_toplevel()
        right = min(self.widget.winfo_screenwidth(), top.winfo_rootx() + top.winfo_width())
        if x + tip.winfo_reqwidth() > right - 8:
            x = max(8, right - tip.winfo_reqwidth() - 8)
        tip.wm_geometry(f"+{x}+{y}")
        self._tip = tip

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class ScrollFrame:
    """Vertically scrollable frame (``self.inner``); mouse wheel works while the pointer is over it."""

    def __init__(self, parent, p: dict, bg: str | None = None, style: str = "TFrame",
                 fit_width: bool = True) -> None:
        import tkinter as tk
        from tkinter import ttk

        bg = bg or p["bg"]
        self.outer = ttk.Frame(parent, style=style)
        self.canvas = tk.Canvas(self.outer, highlightthickness=0, bd=0, bg=bg)
        self.bar = ttk.Scrollbar(self.outer, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, style=style)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.bar.grid(row=0, column=1, sticky="ns")
        self.outer.rowconfigure(0, weight=1)
        self.outer.columnconfigure(0, weight=1)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        if fit_width:
            self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        for w in (self.canvas, self.inner):
            w.bind("<Enter>", self._bind_wheel, add="+")
            w.bind("<Leave>", self._unbind_wheel, add="+")

    def _on_scroll(self, first, last) -> None:
        self.bar.set(first, last)
        if float(first) <= 0.0 and float(last) >= 1.0:
            self.bar.grid_remove()
        else:
            self.bar.grid()

    def _bind_wheel(self, _e=None) -> None:
        self.canvas.bind_all("<MouseWheel>", self._wheel)
        self.canvas.bind_all("<Button-4>", lambda e: self.canvas.yview_scroll(-3, "units"))
        self.canvas.bind_all("<Button-5>", lambda e: self.canvas.yview_scroll(3, "units"))

    def _unbind_wheel(self, _e=None) -> None:
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.unbind_all(seq)

    def _wheel(self, event) -> None:
        step = -1 if event.delta > 0 else 1
        if sys.platform == "darwin":
            step = -event.delta
        self.canvas.yview_scroll(step * 3, "units")
