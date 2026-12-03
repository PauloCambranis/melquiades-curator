"""Tkinter GUI for the curation panel. All data logic lives in model.py."""

from __future__ import annotations

import json
import math
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont

from melquiades import model
from melquiades.model import Session
from melquiades.vim import Vim

STEPS = ["1 Inspect", "2 Entities", "3 Relations"]
LOCKED_BG, EDIT_BG = "#f7f7f5", "#ffffff"
ACCENT = "#2b6cb0"
ARROW = "#ff1a1a"  # relation arrow in step 3
DATA_FILETYPES = [("Data files", "*.csv *.tsv *.txt *.jsonl *.ndjson"), ("CSV / TSV", "*.csv *.tsv"),
                  ("Text, one document per line", "*.txt"), ("JSON Lines", "*.jsonl *.ndjson"), ("All files", "*")]
SETTINGS = Path.home() / ".config" / "melquiades" / "settings.json"
OLD_SETTINGS = Path.home() / ".config" / "bert-curator" / "settings.json"  # before the rename
ZOOM_MIN, ZOOM_MAX = -4, 24
PANEL_WIDTH = 440  # right panel width at zoom 0; scales with zoom


def load_settings() -> dict:
    for path in (SETTINGS, OLD_SETTINGS):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {}


def save_settings(settings: dict) -> None:
    try:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(settings), encoding="utf-8")
    except OSError:
        pass  # zoom simply isn't remembered


def grow(size: int, n: int) -> int:
    """Grow a Tk font size by n; negative Tk sizes are pixels, so grow away from 0."""
    return size + n if size >= 0 else size - n


def darken(color: str, factor: float = 0.55) -> str:
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % (int(r * factor), int(g * factor), int(b * factor))


def mention_names(doc) -> dict[int, str]:
    """Entity id -> its text, numbered in reading order when the text occurs more than
    once ("IciA protein #2"), so repeated mentions can be told apart in the lists."""
    total, seen, names = {}, {}, {}
    ordered = doc.sorted_entities()
    for e in ordered:
        total[e.text] = total.get(e.text, 0) + 1
    for e in ordered:
        seen[e.text] = seen.get(e.text, 0) + 1
        names[e.id] = f"{e.text} #{seen[e.text]}" if total[e.text] > 1 else e.text
    return names


def arrow_rects(points: list[tuple[float, float]], radius: float, heads: tuple[bool, bool],
                thickness: int = 2, head_size: int = 5) -> list[tuple[int, int, int, int]]:
    """Rasterize a polyline with rounded corners, plus downward arrowheads at the
    start and/or end, into as few (x, y, width, height) rectangles as possible.

    Tk cannot draw see-through shapes over a Text widget, so the arrow is built from
    small opaque frames that cover only its own pixels.
    """
    def lerp(a, b, f):
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f

    def toward(a, b, dist):
        length = math.dist(a, b)
        return lerp(a, b, dist / length) if length else a

    # Sample the path: straight runs, and a quadratic curve around each corner.
    samples, prev = [], points[0]
    for i in range(1, len(points)):
        corner = points[i]
        if i < len(points) - 1:
            nxt = points[i + 1]
            r = min(radius, math.dist(prev, corner) / 2, math.dist(corner, nxt) / 2)
            a, b = toward(corner, prev, r), toward(corner, nxt, r)
        else:
            a = b = corner
        n = max(1, int(math.dist(prev, a) * 2))
        samples += [lerp(prev, a, k / n) for k in range(n + 1)]
        if a != b:
            n = max(1, int((math.dist(a, corner) + math.dist(corner, b)) * 2))
            for k in range(n + 1):
                f = k / n
                samples.append(lerp(lerp(a, corner, f), lerp(corner, b, f), f))
        prev = b
    pixels = {(int(round(x)) + dx, int(round(y)) + dy)
              for x, y in samples for dx in range(thickness) for dy in range(thickness)}
    # Arrowheads point down, onto the entity: wide at the top, one pixel at the tip.
    for (x, y), on in zip((points[0], points[-1]), heads):
        if on:
            cx, tip = int(round(x)) + thickness // 2, int(round(y)) + 1
            for k in range(head_size + 1):
                pixels |= {(cx + dx, tip - k) for dx in range(-k, k + 1)}
    # Rows -> horizontal runs -> stack identical runs of consecutive rows.
    runs: dict[int, list[tuple[int, int]]] = {}
    for y in sorted({py for _, py in pixels}):
        xs = sorted(px for px, py in pixels if py == y)
        start = last = xs[0]
        for x in xs[1:] + [None]:
            if x is not None and x == last + 1:
                last = x
                continue
            runs.setdefault(y, []).append((start, last))
            if x is not None:
                start = last = x
    rects, open_ = [], {}
    for y in sorted(runs):
        still = {}
        for run in runs[y]:
            if run in open_ and open_[run][1] + open_[run][3] == y:
                x0, y0, w, h = open_[run]
                still[run] = (x0, y0, w, h + 1)
            else:
                still[run] = (run[0], y, run[1] - run[0] + 1, 1)
        rects += [r for k, r in open_.items() if k not in still]
        open_ = still
    return rects + list(open_.values())


class ReadOnlyText(tk.Text):
    """A Text widget that can refuse edits while keeping selection and the cursor.

    `state="disabled"` would also block keyboard selection, so instead the widget
    command is proxied and insert/delete are swallowed while `readonly` is set.
    """

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.readonly = False
        self._orig = self._w + "_orig"
        self.tk.call("rename", self._w, self._orig)
        self.tk.createcommand(self._w, self._dispatch)

    def _dispatch(self, op, *args):
        if self.readonly and op in ("insert", "delete", "replace"):
            return ""
        try:
            result = self.tk.call((self._orig, op) + args)
        except tk.TclError:
            return ""
        if (op in ("insert", "delete", "replace")
                or (op == "mark" and args[:2] == ("set", "insert"))
                or (op == "tag" and args[:1] in (("add",), ("remove",)) and args[1:2] == ("sel",))):
            self.event_generate("<<CursorChange>>", when="tail")
        return result

    def set_content(self, text: str) -> None:
        ro, self.readonly = self.readonly, False
        self.delete("1.0", "end")
        self.insert("1.0", text)
        self.edit_reset()
        self.readonly = ro

    def content(self) -> str:
        return self.get("1.0", "end-1c")

    def offset(self, index: str) -> int:
        return len(self.get("1.0", index))

    @staticmethod
    def index_of(offset: int) -> str:
        return f"1.0+{offset}c"


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.session: Session | None = None
        self.session_path: str | None = None
        self.dirty = False
        self.active_etype: str | None = None
        self.active_rtype: str | None = None
        self.pending_head: int | None = None
        self._keep_rel: int | None = None  # relation to reselect when the step 3 panel is rebuilt
        self.hover_eid: int | None = None

        base = tkfont.nametofont("TkDefaultFont")
        size = base.cget("size")
        self.font_text = base.copy()
        self.font_bold = base.copy()
        self.font_bold.configure(weight="bold")
        self.font_head = base.copy()
        self.font_head.configure(weight="bold")
        # Every font with its unzoomed size; zoom scales them all together.
        self._fonts = [(tkfont.nametofont(n), tkfont.nametofont(n).cget("size"))
                       for n in ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont")]
        self._fonts += [(self.font_text, grow(size, 4)), (self.font_bold, grow(size, 4)),
                        (self.font_head, grow(size, 2))]
        self._base_linespace = base.metrics("linespace")
        self.settings = load_settings()
        self.zoom = max(ZOOM_MIN, min(ZOOM_MAX, int(self.settings.get("zoom", 0))))

        self._build()
        self.apply_zoom()
        self.render()

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        root = self.root
        root.title("Melquiades")
        root.geometry("1280x780")
        root.minsize(900, 560)
        style = ttk.Style()
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("TButton", width=0, padding=(10, 3))
        style.configure("Accent.TButton", foreground="white", background=ACCENT)
        style.map("Accent.TButton", background=[("active", darken(ACCENT, 0.8)), ("disabled", "#9bb3cc")])
        style.configure("Active.TButton", foreground="white", background="#c05621")
        style.map("Active.TButton", background=[("active", "#9c4221")])

        bar = ttk.Frame(root, padding=(8, 6))
        bar.pack(side="top", fill="x")
        for label, cmd in [("Open data", self.open_csv), ("Open session", self.open_session),
                           ("Save session", self.save_session), ("Export", self.export_dialog)]:
            ttk.Button(bar, text=label, command=cmd).pack(side="left", padx=(0, 4))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(bar, text="< Prev", command=lambda: self.go(-1)).pack(side="left")
        self.nav_label = ttk.Label(bar, text="No document", anchor="center")
        self.nav_label.pack(side="left", padx=4)
        ttk.Button(bar, text="Next >", command=lambda: self.go(+1)).pack(side="left")
        self.jump = ttk.Entry(bar, width=6)
        self.jump.pack(side="left", padx=(10, 2))
        self.jump.bind("<Return>", self.jump_to)
        ttk.Button(bar, text="Go", command=self.jump_to).pack(side="left")

        self.status = ttk.Label(root, text="", padding=(8, 4), relief="sunken", anchor="w")
        self.status.pack(side="bottom", fill="x")

        panes = ttk.PanedWindow(root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8, pady=(0, 6))

        left = ttk.Frame(panes)
        self.text = ReadOnlyText(
            left, wrap="word", undo=True, font=self.font_text, padx=14, pady=12, width=40,
            spacing2=4, spacing3=8, exportselection=False, relief="flat",
            highlightthickness=1, selectbackground="#3b82f6", selectforeground="white",
            inactiveselectbackground="#93c5fd")
        info = ttk.Frame(left, padding=(2, 4, 2, 0))
        info.pack(side="bottom", fill="x")
        self.vim_var = tk.BooleanVar(value=bool(self.settings.get("vim", False)))
        ttk.Checkbutton(info, text="Vim keys", variable=self.vim_var,
                        command=self.toggle_vim).pack(side="right", padx=(10, 0))
        self.hints_var = tk.BooleanVar(value=bool(self.settings.get("hints", True)))
        self.all_mentions_var = tk.BooleanVar(value=bool(self.settings.get("all_mentions", False)))
        ttk.Checkbutton(info, text="Entity hints", variable=self.hints_var,
                        command=self.toggle_hints).pack(side="right", padx=(10, 0))
        self.random_var = tk.BooleanVar(value=False)
        self.random_check = ttk.Checkbutton(info, text="Random order", variable=self.random_var,
                                            command=self.toggle_random, state="disabled")
        self.random_check.pack(side="right", padx=(10, 0))
        self.mode_label = ttk.Label(info, text="", font=self.font_head)
        self.mode_label.pack(side="right")
        # Packed last so a long info line gets cut instead of pushing the options away.
        self.info_label = ttk.Label(info, text="", foreground="#444")
        self.info_label.pack(side="left", fill="x", expand=True)
        self.variant_bar = ttk.Frame(left, padding=(0, 0, 0, 4))
        self.variant_bar.pack(side="top", fill="x")
        sb = ttk.Scrollbar(left, command=self.text.yview)
        # The relation arrow is positioned in pixels, so it follows scrolling and resizing.
        self.text.configure(yscrollcommand=lambda *a: (sb.set(*a), self.schedule_arrow()))
        self.text.bind("<Configure>", lambda _e: self.schedule_arrow(), add="+")
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        panes.add(left, weight=3)
        self.vim = Vim(self.text, editable=lambda: bool(self.doc) and not self.doc.locked,
                       on_mode=lambda label: self.mode_label.configure(text=label))
        self.vim.enable(self.vim_var.get())
        self._info_pending = False
        self.text_doc: model.Doc | None = None  # the document the editor is showing
        self.hints: list[model.Hint] = []
        self.variant_name = ""  # which variant of the current row is shown ("" = the original)
        self.selected_rel: int | None = None  # relation shown with an arrow in step 3
        self.arrow_frames: list[tk.Frame] = []
        self._arrow_pending = False
        self.text.bind("<<CursorChange>>", self.schedule_info)

        right = ttk.Frame(panes, padding=(10, 0, 0, 0))
        panes.add(right, weight=0)  # window resizes go to the text, the panel keeps its width
        self.panes = panes
        steps = ttk.Frame(right)
        steps.pack(side="top", fill="x")
        self.step_labels = []
        for name in STEPS:
            lbl = tk.Label(steps, text=name, padx=8, pady=3, font=self.font_head)
            lbl.pack(side="left", padx=(0, 4))
            self.step_labels.append(lbl)
        # Step buttons are pinned at the bottom; everything above them scrolls.
        self.nav = ttk.Frame(right)
        self.nav.pack(side="bottom", fill="x", pady=(8, 4))
        body = ttk.Frame(right)
        body.pack(fill="both", expand=True, pady=(4, 0))
        self.canvas = tk.Canvas(body, width=PANEL_WIDTH, highlightthickness=0, borderwidth=0,
                                background=ttk.Style().lookup("TFrame", "background"))
        psb = ttk.Scrollbar(body, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=psb.set)
        psb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.panel = ttk.Frame(self.canvas, padding=(0, 0, 10, 0))
        window = self.canvas.create_window(0, 0, window=self.panel, anchor="nw")
        self.panel.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        root.bind_all("<Button-4>", lambda e: self.panel_wheel(e, -1), add="+")
        root.bind_all("<Button-5>", lambda e: self.panel_wheel(e, +1), add="+")
        root.bind_all("<MouseWheel>", lambda e: self.panel_wheel(e, -1 if e.delta > 0 else 1), add="+")

        self.text.tag_configure("overlap", underline=True)
        self.text.tag_configure("hover", font=self.font_bold, foreground="white")
        self.text.tag_configure("head", font=self.font_bold, relief="raised", borderwidth=2)
        for tag in ("rel_head", "rel_tail"):
            self.text.tag_configure(tag, font=self.font_bold, foreground="white")
        self.text.bind("<Return>", self.on_return)
        self.text.bind("<KP_Enter>", self.on_return)
        self.text.bind("<<Modified>>", self.on_modified)
        for n in range(1, 10):
            self.text.bind(str(n), lambda e, n=n: self.on_number(n))
        root.bind("<Escape>", self.on_escape)
        for widget in (root, self.text):
            widget.bind("<Control-Return>", self.advance)
            widget.bind("<Control-KP_Enter>", self.advance)
        root.bind("<Control-s>", lambda e: self.save_session())
        root.bind("<Alt-Left>", lambda e: self.go(-1))
        root.bind("<Alt-Right>", lambda e: self.go(+1))
        for seq in ("<Control-plus>", "<Control-equal>", "<Control-KP_Add>"):
            root.bind(seq, lambda e: self.set_zoom(self.zoom + 1))
        for seq in ("<Control-minus>", "<Control-KP_Subtract>"):
            root.bind(seq, lambda e: self.set_zoom(self.zoom - 1))
        for seq in ("<Control-0>", "<Control-KP_0>", "<Control-KP_Insert>"):
            root.bind(seq, lambda e: self.set_zoom(0))
        # On the text widget itself too, so Ctrl+wheel zooms instead of scrolling.
        for widget in (root, self.text):
            widget.bind("<Control-MouseWheel>", lambda e: self.wheel_zoom(e.delta))
            widget.bind("<Control-Button-4>", lambda e: self.wheel_zoom(1))
            widget.bind("<Control-Button-5>", lambda e: self.wheel_zoom(-1))
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------------------------------------------------------------- zoom
    def apply_zoom(self) -> None:
        for f, size in self._fonts:
            f.configure(size=grow(size, self.zoom))
        linespace = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        self.scale = linespace / self._base_linespace
        ttk.Style().configure("Treeview", rowheight=linespace + 8)
        self.canvas.configure(width=int(PANEL_WIDTH * self.scale))
        if self.panes.winfo_ismapped():
            total = self.panes.winfo_width()
            self.panes.sashpos(0, max(200, total - int((PANEL_WIDTH + 30) * self.scale)))
        self.refresh()  # rebuild the panel so list columns pick up the new scale

    def set_zoom(self, zoom: int):
        zoom = max(ZOOM_MIN, min(ZOOM_MAX, zoom))
        if zoom != self.zoom:
            self.zoom = zoom
            self.apply_zoom()
            self.settings["zoom"] = zoom
            save_settings(self.settings)
        self.say(f"Zoom {zoom:+d}  (text size {abs(self.font_text.actual('size'))}).  "
                 "Ctrl+plus / Ctrl+minus / Ctrl+0")
        return "break"

    def wheel_zoom(self, delta: int):
        if delta:
            self.set_zoom(self.zoom + (1 if delta > 0 else -1))
        return "break"

    # ------------------------------------------------------------- helpers
    @property
    def original(self) -> model.Doc | None:
        return self.session.doc(self.session.current_index) if self.session and len(self.session) else None

    @property
    def doc(self) -> model.Doc | None:
        """The document being worked on: the original row or one of its variants."""
        d = self.original
        if d and self.variant_name:
            return next((v for v in d.variants if v.variant == self.variant_name), d)
        return d

    def say(self, msg: str) -> None:
        self.status.configure(text=msg)

    def touch(self) -> None:
        self.dirty = True
        self._update_title()

    def _update_title(self) -> None:
        name = Path(self.session_path).name if self.session_path else (
            Path(self.session.csv_path).name if self.session else "")
        self.root.title(f"{'* ' if self.dirty else ''}{name} — Melquiades" if name else "Melquiades")

    def autosave(self) -> None:
        if self.session and self.session_path and self.dirty:
            self._write_session(self.session_path)

    def _write_session(self, path: str) -> None:
        self.sync_text()
        model.save_session(self.session, path)
        self.session_path = path
        self.dirty = False
        self._update_title()

    def sync_text(self) -> None:
        """Copy editor contents into the document while it is still editable."""
        d = self.text_doc  # not self.doc: the index may already point at the next document
        if d and not d.locked:
            t = self.text.content()
            if t != d.text:
                d.text = t
                self.touch()

    def _clear_panel(self) -> ttk.Frame:
        for w in self.panel.winfo_children() + self.nav.winfo_children():
            w.destroy()
        return self.panel

    def panel_wheel(self, event, direction: int) -> None:
        """Mouse wheel over the side panel scrolls it (lists and the text scroll themselves)."""
        if event.state & 0x4:  # Ctrl+wheel is zoom
            return
        w = event.widget
        if isinstance(w, (ttk.Treeview, tk.Text)) or not str(w).startswith(str(self.canvas)):
            return
        self.canvas.yview_scroll(direction * 2, "units")

    def _tree(self, parent, columns: list[tuple[str, str, int]], height: int) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, pady=(2, 6))
        tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings",
                            height=height, selectmode="browse")
        for cid, title, width in columns:
            tree.heading(cid, text=title, anchor="w")
            tree.column(cid, width=int(width * self.scale), anchor="w", stretch=cid == columns[0][0])
        sb = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        for n in range(1, 10):
            tree.bind(str(n), lambda e, n=n: self.on_number(n))
        tree.bind("<Control-Return>", self.advance)  # before the tree's own <Return>
        tree.bind("<Control-KP_Enter>", self.advance)
        return tree

    def _type_controls(self, row, active: bool, extract, rename, delete) -> ttk.Frame:
        """Second line of an entity/relation type row: Extract, Rename, delete."""
        controls = ttk.Frame(row)
        controls.pack(fill="x", pady=(2, 0))
        ttk.Button(controls, text="x", command=delete).pack(side="right", padx=(4, 0))
        ttk.Button(controls, text="Rename", command=rename).pack(side="right", padx=(4, 0))
        ttk.Button(controls, text="Extracting..." if active else "Extract", width=12,
                   style="Active.TButton" if active else "TButton", command=extract).pack(side="right")
        return controls

    def _header(self, parent, title: str, hint: str) -> None:
        ttk.Label(parent, text=title, font=self.font_head).pack(anchor="w", pady=(6, 0))
        lbl = ttk.Label(parent, text=hint, foreground="#555", wraplength=int(400 * self.scale))
        lbl.pack(anchor="w", fill="x", pady=(2, 8))
        lbl.bind("<Configure>", lambda e: lbl.configure(wraplength=max(e.width - 4, 100)))

    # -------------------------------------------------------------- render
    def render(self) -> None:
        """Load the current document into the editor and rebuild everything."""
        d = self.doc
        self.selected_rel = None
        self.clear_arrow()
        self.pending_head = None
        self.hover_eid = None
        self.canvas.yview_moveto(0)
        self.text_doc = d
        if not d:
            self.text.readonly = False
            self.text.set_content("")
            self.text.readonly = True
            self.text.configure(background=LOCKED_BG)
            self.nav_label.configure(text="No document")
            self.render_variant_bar()
            self.vim.reset()
            self.update_info()
            panel = self._clear_panel()
            self._header(panel, "Welcome", "Open a CSV file to start a new session, or open a saved "
                         "session (.curation.json) to continue where you left off.")
            ttk.Button(panel, text="Open data file...", style="Accent.TButton", command=self.open_csv).pack(fill="x", pady=2)
            ttk.Button(panel, text="Open session...", command=self.open_session).pack(fill="x", pady=2)
            self._update_steps(0)
            return
        self.text.readonly = False
        self.text.set_content(d.text)
        self.text.readonly = d.locked
        self.text.configure(background=LOCKED_BG if d.locked else EDIT_BG)
        self.text.edit_modified(False)
        self.vim.reset()
        self.render_variant_bar()
        self.update_nav_label()
        self.refresh()
        self.update_info()

    def update_nav_label(self) -> None:
        d = self.doc
        mark = " (done)" if d.done else ""
        order = " · random" if self.session.random_order else ""
        variant = f" · variant {d.variant}" if d.variant else ""
        self.nav_label.configure(
            text=f"Doc {self.session.current_index + 1} / {len(self.session)}{variant}{mark}{order}")

    def render_variant_bar(self) -> None:
        """Tabs above the text: the original, its variants, and + Variant."""
        bar = self.variant_bar
        for w in bar.winfo_children():
            w.destroy()
        orig = self.original
        if not orig:
            return
        ttk.Label(bar, text="Version:", foreground="#555").pack(side="left", padx=(0, 6))
        for d in [orig, *orig.variants]:
            label = (d.variant or "Original") + ("  ✓" if d.done else "")
            ttk.Button(bar, text=label, style="Accent.TButton" if d is self.doc else "TButton",
                       command=lambda n=d.variant: self.show_variant(n)).pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="+ Variant", command=self.new_variant).pack(side="left", padx=(6, 0))
        if self.doc.variant:
            ttk.Button(bar, text="Delete variant", command=self.delete_variant).pack(side="right")

    def show_variant(self, name: str) -> None:
        if name == self.variant_name:
            return
        self.sync_text()
        self.variant_name = name
        self.render()

    def new_variant(self) -> None:
        orig, source = self.original, self.doc
        self.sync_text()
        taken = {v.variant for v in orig.variants}
        default = next(f"v{n}" for n in range(1, len(taken) + 2) if f"v{n}" not in taken)
        while True:
            ans = VariantDialog(self.root, default, source).result
            if not ans:
                return
            try:
                v = self.session.add_variant(orig, source, *ans)
                break
            except ValueError as e:
                messagebox.showerror("New variant", str(e), parent=self.root)
                default = ans[0]
        self.variant_name = v.variant
        self.touch()
        self.render()
        self.autosave()
        carried = f" {len(v.entities)} entities" + (f" and {len(v.relations)} relations" if v.relations else "")
        self.say(f"Variant '{v.variant}' ({v.doc_id}) created with{carried if v.entities else ' no entities'}. "
                 "Edit the text, then lock it.")

    def delete_variant(self) -> None:
        d = self.doc
        if not messagebox.askyesno("Delete variant", f"Delete the variant '{d.variant}' ({d.doc_id}) and its "
                                   "annotations? The original is not affected.", icon="warning", parent=self.root):
            return
        self.session.delete_variant(self.original, d.variant)
        self.variant_name = ""
        self.touch()
        self.render()
        self.autosave()
        self.say(f"Variant '{d.variant}' deleted.")

    def refresh(self) -> None:
        """Rebuild highlights and the step panel without touching the text."""
        d = self.doc
        if not d:
            return
        self._update_steps(d.step)
        gap = int(16 * self.scale) if d.step == 3 else 0  # room above each line for relation arrows
        self.text.configure(spacing1=gap, spacing2=gap or 4)
        self.highlight()
        {1: self.panel_inspect, 2: self.panel_entities, 3: self.panel_relations}[d.step]()

    def _update_steps(self, step: int) -> None:
        for i, lbl in enumerate(self.step_labels, start=1):
            on = i == step
            lbl.configure(background=ACCENT if on else ttk.Style().lookup("TFrame", "background"),
                          foreground="white" if on else "#888")

    def highlight(self) -> None:
        t = self.text
        for tag in t.tag_names():
            if tag.startswith(("ent:", "hint:")):
                t.tag_delete(tag)
        for tag in ("overlap", "hover", "head", "rel_head", "rel_tail"):
            t.tag_remove(tag, "1.0", "end")
        self.hover_eid = None
        self.hints = []
        self.selected_rel = None
        self.clear_arrow()
        d = self.doc
        if not d or not d.locked:
            return
        colors = {et.name: et.color for et in self.session.entity_types}
        # Hints: text marked as an entity somewhere in the session. Only an underline in
        # the most frequent type's colour, below every other tag; nothing is added.
        if d.step == 2 and self.hints_var.get():
            self.hints = model.find_hints(d.text, self.session.known_spans(), d.entities)
            for h in self.hints:
                etype = next(iter(h.types))
                tag = f"hint:{etype}"
                t.tag_configure(tag, underline=True, underlinefg=darken(colors.get(etype, "#999999")))
                t.tag_add(tag, t.index_of(h.start), t.index_of(h.end))
                t.tag_lower(tag)
        # One tag per entity, longest first so nested spans get higher priority.
        for e in sorted(d.entities, key=lambda e: -(e.end - e.start)):
            tag = f"ent:{e.id}"
            t.tag_configure(tag, background=colors.get(e.type, "#ddd"))
            t.tag_add(tag, t.index_of(e.start), t.index_of(e.end))
        # Underline characters covered by more than one entity.
        cover = [0] * (len(d.text) + 1)
        for e in d.entities:
            cover[e.start] += 1
            cover[e.end] -= 1
        depth, start = 0, None
        for i, c in enumerate(cover):
            depth += c
            if depth >= 2 and start is None:
                start = i
            elif depth < 2 and start is not None:
                t.tag_add("overlap", t.index_of(start), t.index_of(i))
                start = None
        for tag in ("overlap", "rel_head", "rel_tail", "head", "hover", "sel"):
            t.tag_raise(tag)
        if self.pending_head is not None:
            self._tag_entity("head", self.pending_head)

    def _tag_entity(self, tag: str, eid: int) -> None:
        e = self.doc.entity(eid)
        self.text.tag_add(tag, self.text.index_of(e.start), self.text.index_of(e.end))

    # -------------------------------------------------------------- step 1
    def panel_inspect(self) -> None:
        p = self._clear_panel()
        d = self.doc
        self._header(p, "Step 1 · Inspect text",
                     "Edit the text freely (Ctrl+Z / Ctrl+Shift+Z to undo / redo). When it looks right, "
                     "lock it to start marking entities. Character offsets are taken from the locked text.")
        info = f"Document id: {d.doc_id}   ·   {len(d.text)} characters"
        ttk.Label(p, text=info, foreground="#555").pack(anchor="w", pady=(0, 10))
        if d.entities:
            rels = f" and {len(d.relations)} relations" if d.relations else ""
            lbl = ttk.Label(p, text=f"This variant carries {len(d.entities)} entities{rels}. When you lock the "
                            "text they move with your edits; any entity whose own text you change is dropped.",
                            foreground="#555", wraplength=int(400 * self.scale))
            lbl.pack(anchor="w", fill="x", pady=(0, 10))
            lbl.bind("<Configure>", lambda e: lbl.configure(wraplength=max(e.width - 4, 100)))
        ttk.Button(p, text="Reset to original" if not d.variant else "Reset to the variant's starting text",
                   command=self.reset_text).pack(fill="x", pady=2)
        ttk.Button(self.nav, text="Lock text  ->  Step 2  (Ctrl+Enter)", style="Accent.TButton",
                   command=self.lock_text).pack(side="right")
        self.say("Step 1: edit the text, then lock it.")
        self.text.focus_set()

    def on_modified(self, _event=None) -> None:
        # <<Modified>> is queued, so it may arrive after a document switch; compare
        # the real content instead of trusting the flag.
        if self.text.edit_modified():
            self.text.edit_modified(False)
            self.sync_text()

    def reset_text(self) -> None:
        d = self.doc
        if messagebox.askyesno("Reset text", "Discard your edits to this document?", parent=self.root):
            self.text.set_content(d.original_text)
            d.text = d.original_text
            self.touch()

    def lock_text(self) -> None:
        d = self.doc
        carried = len(d.entities)
        dropped = d.lock(self.text.content())
        self.touch()
        self.autosave()
        self.render()
        if dropped:
            self.say(f"{carried - len(dropped)} entities kept; dropped because their text was edited: "
                     + ", ".join(f"'{e.text}' ({e.type})" for e in dropped))
        elif carried:
            self.say(f"All {carried} carried entities kept. Check them, then go on to relations.")

    def unlock_text(self) -> None:
        d = self.doc
        if d.entities and not messagebox.askyesno(
                "Unlock text", f"Unlocking deletes this document's {len(d.entities)} entities and "
                f"{len(d.relations)} relations. Continue?", icon="warning", parent=self.root):
            return
        d.unlock()
        self.touch()
        self.render()

    # -------------------------------------------------------------- step 2
    def panel_entities(self) -> None:
        p = self._clear_panel()
        d = self.doc
        self._header(p, "Step 2 · Entities",
                     "Create entity types, press Extract on one, then select text (mouse or Shift+arrows) "
                     "and press Add or Enter. Keys 1-9 switch the active type.")
        ttk.Button(p, text="+ Entity type", command=self.new_entity_type).pack(fill="x", pady=(0, 6))

        counts = {}
        for e in d.entities:
            counts[e.type] = counts.get(e.type, 0) + 1
        for i, et in enumerate(self.session.entity_types):
            active = et.name == self.active_etype
            row = ttk.Frame(p)
            row.pack(fill="x", pady=(0, 6))
            line = ttk.Frame(row)
            line.pack(fill="x")
            tk.Label(line, text=f" {i + 1} " if i < 9 else "   ", background=et.color,
                     font=self.font_head).pack(side="left", padx=(0, 6))
            ttk.Label(line, text=et.name, font=self.font_head if active else None).pack(side="left")
            ttk.Label(line, text=f"{counts.get(et.name, 0)} here", foreground="#666").pack(side="right")
            self._type_controls(row, active, lambda n=et.name: self.toggle_etype(n),
                                lambda n=et.name: self.rename_entity_type(n),
                                lambda n=et.name: self.delete_entity_type(n))

        self.add_btn = ttk.Button(p, text=f"Add selection as {self.active_etype}  (Enter)"
                                  if self.active_etype else "Add selection", style="Accent.TButton",
                                  command=self.add_entity,
                                  state="normal" if self.active_etype else "disabled")
        self.add_btn.pack(fill="x", pady=(8, 10))

        ttk.Label(p, text=f"Entities in this document ({len(d.entities)})", font=self.font_head).pack(anchor="w")
        tree = self._tree(p, [("text", "Text", 200), ("type", "Type", 90), ("span", "Span", 80)], 6)
        for e in d.sorted_entities():
            tree.insert("", "end", iid=str(e.id), values=(e.text, e.type, f"{e.start}-{e.end}"))
        tree.bind("<Delete>", lambda _e: self.delete_selected_entity(tree))
        tree.bind("<<TreeviewSelect>>", lambda _e: self._show_selected_entity(tree))
        ttk.Button(p, text="Delete selected entity", command=lambda: self.delete_selected_entity(tree)).pack(
            fill="x")

        nav = self.nav
        ttk.Button(nav, text="<- Unlock", command=self.unlock_text).pack(side="left")
        ttk.Button(nav, text="Relations  (Ctrl+Enter)", style="Accent.TButton",
                   command=lambda: self.set_step(3)).pack(side="right")

        if self.active_etype:
            self.say(f"Extracting {self.active_etype}: select a span, then press Add or Enter.  Esc stops.")
        elif self.session.entity_types:
            self.say("Press Extract on an entity type (or keys 1-9).")
        else:
            self.say("Create your first entity type with '+ Entity type'.")
        self.text.focus_set()

    def new_entity_type(self) -> None:
        name = simpledialog.askstring("New entity type", "Name (e.g. Person, Song):", parent=self.root)
        if name is None:
            return
        try:
            et = self.session.add_entity_type(name)
        except ValueError as e:
            messagebox.showerror("Entity type", str(e), parent=self.root)
            return
        self.active_etype = et.name
        self.touch()
        self.refresh()

    def toggle_etype(self, name: str) -> None:
        self.active_etype = None if self.active_etype == name else name
        self.refresh()

    def rename_entity_type(self, name: str) -> None:
        new = simpledialog.askstring("Rename entity type", f"New name for '{name}':",
                                     initialvalue=name, parent=self.root)
        if new is None:
            return
        try:
            new = self.session.rename_entity_type(name, new)
        except ValueError as e:
            messagebox.showerror("Rename entity type", str(e), parent=self.root)
            return
        if self.active_etype == name:
            self.active_etype = new
        self.touch()
        self.refresh()
        self.say(f"Renamed '{name}' to '{new}' in every document.")

    def delete_entity_type(self, name: str) -> None:
        used = self.session.entity_type_usage(name)
        msg = f"Delete entity type '{name}'?"
        if used:
            msg += f"\n\nThis also deletes its {used} entities (and their relations) in every document."
        if not messagebox.askyesno("Delete entity type", msg, icon="warning", parent=self.root):
            return
        self.session.delete_entity_type(name)
        if self.active_etype == name:
            self.active_etype = None
        self.touch()
        self.refresh()

    def add_entity(self) -> None:
        d = self.doc
        if not self.active_etype:
            self.say("Press Extract on an entity type first.")
            return
        ranges = self.text.tag_ranges("sel")
        if not ranges:
            self.say("Select some text first.")
            return
        start, end = self.text.offset(ranges[0]), self.text.offset(ranges[1])
        try:
            e = d.add_entity(self.active_etype, start, end)
        except ValueError as err:
            self.say(str(err))
            return
        self.text.tag_remove("sel", "1.0", "end")
        self.touch()
        self.refresh()
        self.say(f"Added '{e.text}' as {e.type}.")

    def _selected_eid(self, tree: ttk.Treeview) -> int | None:
        sel = tree.selection()
        return int(sel[0]) if sel else None

    def _show_selected_entity(self, tree: ttk.Treeview) -> None:
        eid = self._selected_eid(tree)
        if eid is not None:
            self.text.see(self.text.index_of(self.doc.entity(eid).start))

    def delete_selected_entity(self, tree: ttk.Treeview) -> None:
        eid = self._selected_eid(tree)
        if eid is None:
            return
        self.doc.delete_entity(eid)
        self.touch()
        self.refresh()

    def on_return(self, _event=None):
        d = self.doc
        if d and d.step == 2:
            self.add_entity()
            return "break"
        if d and d.step == 3:
            return "break"
        return None  # step 1: normal newline

    def on_number(self, n: int):
        d = self.doc
        if not d or d.step == 1:
            return None
        types = self.session.entity_types if d.step == 2 else self.session.relation_types
        if n <= len(types):
            if d.step == 2:
                self.active_etype = types[n - 1].name
            else:
                self.active_rtype = types[n - 1].name
                self.pending_head = None
            self.refresh()
        return "break"

    def on_escape(self, _event=None) -> None:
        d = self.doc
        if not d:
            return
        if d.step == 3 and self.pending_head is not None:
            self.pending_head = None
        elif d.step == 3:
            self.active_rtype = None
        elif d.step == 2:
            self.active_etype = None
        self.refresh()

    # -------------------------------------------------------------- step 3
    def panel_relations(self) -> None:
        p = self._clear_panel()
        d = self.doc
        self._header(p, "Step 3 · Relations",
                     "Create relation types, press Extract on one, then click a head entity and a "
                     "tail entity in the list (or select a row and press Enter). Esc cancels.")

        ttk.Label(p, text="Entities (reading order)", font=self.font_head).pack(anchor="w")
        tree = self._tree(p, [("text", "Text", 210), ("type", "Type", 100)], 6)
        colors = {et.name: et.color for et in self.session.entity_types}
        for et, color in colors.items():
            tree.tag_configure(f"t:{et}", background=color)
        tree.tag_configure("head", background="#c05621", foreground="white")
        name = mention_names(d)
        for e in d.sorted_entities():
            tags = ("head",) if e.id == self.pending_head else (f"t:{e.type}",)
            tree.insert("", "end", iid=str(e.id), values=(name[e.id], e.type), tags=tags)
        tree.bind("<Motion>", lambda ev: self.hover(tree.identify_row(ev.y)))
        tree.bind("<Leave>", lambda ev: self.hover(""))
        tree.bind("<ButtonRelease-1>", lambda ev: self.pick(tree.identify_row(ev.y)))
        tree.bind("<Return>", lambda ev: self.pick(tree.focus()))
        tree.bind("<<TreeviewSelect>>", lambda ev: self.hover(tree.focus()))
        if tree.get_children():
            tree.focus(tree.get_children()[0])

        ttk.Button(p, text="+ Relation type", command=self.new_relation_type).pack(fill="x", pady=(4, 6))
        counts = {}
        for r in d.relations:
            counts[r.type] = counts.get(r.type, 0) + 1
        self._bidir_vars = []
        for i, rt in enumerate(self.session.relation_types):
            active = rt.name == self.active_rtype
            row = ttk.Frame(p)
            row.pack(fill="x", pady=(0, 6))
            line = ttk.Frame(row)
            line.pack(fill="x")
            ttk.Label(line, text=f"{i + 1}" if i < 9 else " ", foreground="#888", width=2).pack(side="left")
            ttk.Label(line, text=rt.name, font=self.font_head if active else None).pack(side="left")
            ttk.Label(line, text=f"{counts.get(rt.name, 0)} here", foreground="#666").pack(side="right")
            var = tk.BooleanVar(value=rt.bidirectional)
            self._bidir_vars.append(var)
            controls = self._type_controls(row, active, lambda n=rt.name: self.toggle_rtype(n),
                                           lambda n=rt.name: self.rename_relation_type(n),
                                           lambda n=rt.name: self.delete_relation_type(n))
            ttk.Checkbutton(controls, text="bidirectional", variable=var,
                            command=lambda rt=rt, v=var: self.set_bidirectional(rt, v.get())).pack(side="left")

        ttk.Checkbutton(p, text="New relations: link all mentions (same text and type)",
                        variable=self.all_mentions_var, command=self.toggle_all_mentions).pack(anchor="w")
        ttk.Label(p, text=f"Relations in this document ({len(d.relations)})",
                  font=self.font_head).pack(anchor="w", pady=(10, 0))
        rtree = self._tree(p, [("rel", "Relation", 340)], 5)
        for r in d.relations:
            h, t = d.entity(r.head), d.entity(r.tail)
            left = "<-" if self.session.relation_type(r.type).bidirectional else "-"
            rtree.insert("", "end", iid=str(r.id), values=(f"{name[h.id]}  {left}[{r.type}]->  {name[t.id]}",))
        rtree.bind("<Delete>", lambda _e: self.delete_selected_relation(rtree))
        rtree.bind("<<TreeviewSelect>>", lambda _e: self.show_relation(rtree.selection()))
        keep, self._keep_rel = self._keep_rel, None
        if keep is not None and rtree.exists(str(keep)):
            rtree.selection_set(str(keep))  # still selected after "Link all mentions"
        ttk.Button(p, text="Link all mentions of the selected relation",
                   command=lambda: self.link_all_mentions(rtree)).pack(fill="x", pady=(0, 2))
        ttk.Button(p, text="Delete selected relation",
                   command=lambda: self.delete_selected_relation(rtree)).pack(fill="x")

        nav = self.nav
        ttk.Button(nav, text="<- Step 2", command=lambda: self.set_step(2)).pack(side="left")
        ttk.Button(nav, text="Finish  (Ctrl+Enter)", style="Accent.TButton",
                   command=self.finish_doc).pack(side="right")

        if self.active_rtype and self.pending_head is not None:
            self.say(f"{self.active_rtype}: {d.entity(self.pending_head).text}  ->  pick the tail...   (Esc cancels)")
        elif self.active_rtype:
            self.say(f"{self.active_rtype}: pick the head entity.")
        elif self.session.relation_types:
            self.say("Press Extract on a relation type (or keys 1-9).")
        else:
            self.say("Create a relation type with '+ Relation type'.")
        tree.focus_set()

    def show_relation(self, selection) -> None:
        """Highlight the head and tail of the selected relation and draw an arrow."""
        t, d = self.text, self.doc
        for tag in ("rel_head", "rel_tail"):
            t.tag_remove(tag, "1.0", "end")
        self.selected_rel = int(selection[0]) if selection else None
        if self.selected_rel is None:
            self.clear_arrow()
            return
        r = next(r for r in d.relations if r.id == self.selected_rel)
        for tag, eid in (("rel_head", r.head), ("rel_tail", r.tail)):
            e = d.entity(eid)
            t.tag_configure(tag, background=darken(self.session.entity_type(e.type).color))
            t.tag_add(tag, t.index_of(e.start), t.index_of(e.end))
        t.see(t.index_of(d.entity(r.tail).start))
        t.see(t.index_of(d.entity(r.head).start))
        self.schedule_arrow()

    def schedule_arrow(self) -> None:
        if not self._arrow_pending:
            self._arrow_pending = True
            self.root.after_idle(self.draw_arrow)

    def clear_arrow(self) -> None:
        for f in self.arrow_frames:
            f.destroy()
        self.arrow_frames = []

    def _arrow_anchor(self, e: model.Entity):
        """(centre x, top of the glyphs, top of the gap above the line), or None if not visible."""
        t = self.text
        first = t.bbox(t.index_of(e.start))
        line = t.dlineinfo(t.index_of(e.start))
        if not first or not line:
            return None
        last = t.bbox(t.index_of(e.end - 1))
        right = last[0] + last[2] if last and last[1] == first[1] else line[0] + line[2]
        # Tk splits the space between wrapped lines half above, half below each line,
        # so the free gap above the glyphs is the full spacing, not just this line's part.
        gap = int(str(t.cget("spacing2")))
        return (first[0] + right) / 2, first[1], first[1] - gap

    def draw_arrow(self) -> None:
        self._arrow_pending = False
        self.clear_arrow()
        d = self.doc
        if self.selected_rel is None or not d or d.step != 3:
            return
        r = next((r for r in d.relations if r.id == self.selected_rel), None)
        if r is None:
            return
        head, tail = self._arrow_anchor(d.entity(r.head)), self._arrow_anchor(d.entity(r.tail))
        if not head or not tail:
            return  # scrolled out of view
        (hx, htop, hgap), (tx, ttop, tgap) = head, tail
        if abs(hx - tx) < 8:  # same or nested span: keep the two ends apart
            hx, tx = hx - 4, tx + 4
        if htop == ttop:  # same line: a curve through the gap above it
            # Cubic Bezier with vertical ends; its peak is 3/4 of the way to the control points.
            y0, peak = htop - 2, hgap + 2
            ctrl = y0 - (y0 - peak) / 0.75
            points = []
            for k in range(41):
                f = k / 40
                x = (1 - f) ** 3 * hx + 3 * (1 - f) ** 2 * f * hx + 3 * (1 - f) * f ** 2 * tx + f ** 3 * tx
                y = (1 - f) ** 3 * y0 + 3 * (1 - f) ** 2 * f * ctrl + 3 * (1 - f) * f ** 2 * ctrl + f ** 3 * y0
                points.append((x, y))
            radius = 0
        else:  # different lines: along the gaps above both, joined in the left margin
            margin = max(3, int(self.text.cget("padx")) // 2)
            hy, ty = hgap + (htop - hgap) // 3, tgap + (ttop - tgap) // 3
            points = [(hx, htop - 2), (hx, hy), (margin, hy), (margin, ty), (tx, ty), (tx, ttop - 2)]
            radius = 6 * self.scale
        bidir = self.session.relation_type(r.type).bidirectional
        for x, y, w, h in arrow_rects(points, radius, (bidir, True), head_size=max(4, int(5 * self.scale))):
            f = tk.Frame(self.text, background=ARROW, width=w, height=h, borderwidth=0, highlightthickness=0)
            f.place(x=x, y=y, bordermode="outside")  # bbox coordinates include border and padding
            self.arrow_frames.append(f)

    def hover(self, iid: str) -> None:
        eid = int(iid) if iid else None
        if eid == self.hover_eid:
            return
        self.hover_eid = eid
        self.text.tag_remove("hover", "1.0", "end")
        if eid is None:
            return
        e = self.doc.entity(eid)
        self.text.tag_configure("hover", background=darken(self.session.entity_type(e.type).color))
        self._tag_entity("hover", eid)
        self.text.see(self.text.index_of(e.start))

    def pick(self, iid: str) -> None:
        if not iid:
            return
        if not self.active_rtype:
            self.say("Press Extract on a relation type first.")
            return
        eid = int(iid)
        if self.pending_head is None:
            self.pending_head = eid
            self.refresh()
            return
        d = self.doc
        try:
            r = self.session.add_relation(d, self.active_rtype, self.pending_head, eid)
        except ValueError as err:
            self.pending_head = None
            self.refresh()
            self.say(str(err))
            return
        self.pending_head = None
        more = self.session.link_all_mentions(d, r.id) if self.all_mentions_var.get() else []
        self.touch()
        self.refresh()
        also = f" (+{len(more)} for the other mentions)" if more else ""
        self.say(f"Recorded: {d.entity(r.head).text} {r.type} {d.entity(r.tail).text}{also}. Pick the next head.")

    def link_all_mentions(self, rtree) -> None:
        sel = rtree.selection()
        if not sel:
            self.say("Select a relation in 'Relations in this document' first.")
            return
        d = self.doc
        r = next(x for x in d.relations if x.id == int(sel[0]))
        added = self.session.link_all_mentions(d, r.id)
        h, t = d.entity(r.head), d.entity(r.tail)
        if added:
            self.touch()
            self._keep_rel = r.id
            self.refresh()
        self.say(f"{h.text} {r.type} {t.text}: " + (f"added {len(added)} relations for the other mentions."
                                                    if added else "every mention is already linked."))

    def toggle_all_mentions(self) -> None:
        self.settings["all_mentions"] = self.all_mentions_var.get()
        save_settings(self.settings)

    def new_relation_type(self) -> None:
        name = simpledialog.askstring("New relation type", "Name (e.g. is_married_to):", parent=self.root)
        if name is None:
            return
        try:
            rt = self.session.add_relation_type(name)
        except ValueError as e:
            messagebox.showerror("Relation type", str(e), parent=self.root)
            return
        self.active_rtype = rt.name
        self.pending_head = None
        self.touch()
        self.refresh()

    def toggle_rtype(self, name: str) -> None:
        self.active_rtype = None if self.active_rtype == name else name
        self.pending_head = None
        self.refresh()

    def set_bidirectional(self, rt: model.RelationType, value: bool) -> None:
        rt.bidirectional = value
        self.touch()
        self.refresh()

    def rename_relation_type(self, name: str) -> None:
        new = simpledialog.askstring("Rename relation type", f"New name for '{name}':",
                                     initialvalue=name, parent=self.root)
        if new is None:
            return
        try:
            new = self.session.rename_relation_type(name, new)
        except ValueError as e:
            messagebox.showerror("Rename relation type", str(e), parent=self.root)
            return
        if self.active_rtype == name:
            self.active_rtype = new
        self.touch()
        self.refresh()
        self.say(f"Renamed '{name}' to '{new}' in every document.")

    def delete_relation_type(self, name: str) -> None:
        used = self.session.relation_type_usage(name)
        msg = f"Delete relation type '{name}'?"
        if used:
            msg += f"\n\nThis also deletes its {used} relations in every document."
        if not messagebox.askyesno("Delete relation type", msg, icon="warning", parent=self.root):
            return
        self.session.delete_relation_type(name)
        if self.active_rtype == name:
            self.active_rtype = None
        self.touch()
        self.refresh()

    def delete_selected_relation(self, tree: ttk.Treeview) -> None:
        sel = tree.selection()
        if sel:
            self.doc.delete_relation(int(sel[0]))
            self.touch()
            self.refresh()

    def finish_doc(self) -> None:
        d = self.doc
        if not d.entities:
            hinted = list(dict.fromkeys(d.text[h.start:h.end]
                                        for h in model.find_hints(d.text, self.session.known_spans(), [])))
            if hinted and not messagebox.askyesno(
                    "Finish without entities?",
                    f"This document has no entities, but it mentions text you have marked before:\n\n"
                    f"{', '.join(hinted[:10])}{' …' if len(hinted) > 10 else ''}\n\nFinish it anyway?",
                    icon="warning", default="no", parent=self.root):
                self.set_step(2)
                self.say("Mark the entities, or finish again to leave it empty.")
                return
        d.done = True
        self.touch()
        if self.doc.variant:  # back to the original, which may still need finishing
            name = self.doc.variant
            self.variant_name = ""
            self.autosave()
            self.render()
            self.say(f"Variant '{name}' finished. Back on the original.")
            return
        nxt = self.session.neighbor(+1)
        if nxt is not None:
            self.go_to(nxt)
        else:
            self.autosave()
            self.render()
            self.say("No unfinished documents left in this direction. Use Export to write the training files.")

    def advance(self, _event=None):
        """Ctrl+Enter: lock the text, go to relations, or finish the document."""
        d = self.doc
        if d:
            {1: self.lock_text, 2: lambda: self.set_step(3), 3: self.finish_doc}[d.step]()
        return "break"

    # ---------------------------------------------------------- navigation
    def set_step(self, step: int) -> None:
        self.doc.step = step
        self.pending_head = None
        self.touch()
        self.autosave()
        self.refresh()

    def go(self, delta: int) -> None:
        if not (self.session and len(self.session)):
            return
        nxt = self.session.neighbor(delta)
        if nxt is None:
            self.say("Every other document is finished." if self.session.random_order
                     else "No more documents in that direction.")
        else:
            self.go_to(nxt)

    def toggle_random(self) -> None:
        if not self.session:
            return
        self.session.set_random_order(self.random_var.get())
        self.touch()
        self.update_nav_label()
        self.say("Random order: Next / Prev follow a fixed shuffle that wraps around, and Next skips finished documents."
                 if self.session.random_order else "Sequential order.")

    def toggle_hints(self) -> None:
        self.settings["hints"] = self.hints_var.get()
        save_settings(self.settings)
        if self.doc:
            self.highlight()
            self.update_info()
        self.say("Entity hints on: text already marked as an entity elsewhere is underlined in "
                 "that type's colour (step 2). It is only a hint; nothing is added."
                 if self.hints_var.get() else "Entity hints off.")

    def toggle_vim(self) -> None:
        self.vim.enable(self.vim_var.get())
        self.settings["vim"] = self.vim_var.get()
        save_settings(self.settings)
        self.text.focus_set()
        self.say("Vim keys on: Esc for normal mode, v to select, Enter adds the selection."
                 if self.vim.enabled else "Vim keys off.")

    # ---------------------------------------------------------------- info
    def schedule_info(self, _event=None) -> None:
        if not self._info_pending:
            self._info_pending = True
            self.root.after_idle(self.update_info)

    def update_info(self) -> None:
        """Character count, cursor position, selection span and the entity under the cursor."""
        self._info_pending = False
        d = self.doc
        if not d:
            self.info_label.configure(text="")
            return
        t = self.text
        parts = [f"{len(t.content())} chars", f"cursor {t.offset('insert')}"]
        sel = t.tag_ranges("sel")
        if sel:
            a, b = t.offset(sel[0]), t.offset(sel[1])
            parts.append(f"selection {a}-{b} ({b - a})")
        if d.locked:
            cur = t.offset("insert")
            here = sorted((e for e in d.entities if e.start <= cur < e.end), key=lambda e: e.end - e.start)
            if here:
                parts.append("in " + ", ".join(f"'{e.text}' {e.type} {e.start}-{e.end}" for e in here))
            hint = next((h for h in self.hints if h.start <= cur < h.end), None)
            if hint:
                parts.append("hint: marked as " + ", ".join(f"{k} {n}x" for k, n in hint.types.items()))
        self.info_label.configure(text="   ·   ".join(parts))

    def go_to(self, index: int) -> None:
        index = max(0, min(index, len(self.session) - 1))
        if index == self.session.current_index:
            return
        self.sync_text()
        self.session.current_index = index
        self.variant_name = ""
        self.touch()
        self.render()
        self.autosave()

    def jump_to(self, _event=None) -> None:
        if not self.session:
            return
        try:
            self.go_to(int(self.jump.get()) - 1)
        except ValueError:
            self.say("Type a document number to jump to.")
        self.jump.delete(0, "end")

    # ------------------------------------------------------------- files
    def _confirm_discard(self) -> bool:
        if not (self.session and self.dirty):
            return True
        ans = messagebox.askyesnocancel("Unsaved changes", "Save the current session first?", parent=self.root)
        if ans is None:
            return False
        return self.save_session() if ans else True

    def open_csv(self, path: str | None = None) -> None:
        """Open a data file: CSV/TSV, plain text or JSONL (see model.load_table)."""
        if not self._confirm_discard():
            return
        path = path or filedialog.askopenfilename(parent=self.root, title="Open data file", filetypes=DATA_FILETYPES)
        if not path:
            return
        try:
            columns, rows = model.load_table(path)
            records = model.read_jsonl(path) if Path(path).suffix.lower() in (".jsonl", ".ndjson") else []
        except Exception as e:
            messagebox.showerror("Open data file", f"Could not read the file:\n{e}", parent=self.root)
            return
        if not columns or not rows:
            messagebox.showerror("Open data file", "The file has no documents.", parent=self.root)
            return
        annotated = model.count_annotations(records)
        if columns == ["text"] and not annotated[0]:
            choice = ("text", None, False, False)  # a .txt file: nothing to choose
        else:
            choice = ColumnDialog(self.root, columns, model.guess_text_column(columns, rows), annotated).result
        if not choice:
            return
        text_col, id_col, import_ann, keep_done = choice
        s = Session(str(Path(path).resolve()), text_col, id_col)
        s.columns, s.rows = columns, rows
        stats = s.import_annotations(records, keep_done) if import_ann else None
        self.session, self.session_path, self.dirty = s, None, bool(stats and stats["docs"])
        self.random_var.set(False)
        self.random_check.configure(state="normal")
        self.active_etype = self.active_rtype = None
        self.variant_name = ""
        self._update_title()
        self.render()
        msg = f"Loaded {len(rows)} documents"
        if stats:
            variants = f" and {stats['variants']} variants" if stats["variants"] else ""
            msg += (f"; imported annotations for {stats['docs'] - stats['variants']} documents{variants} "
                    f"({stats['entities']} entities, {stats['relations']} relations)")
            skipped = [f"{stats[k]} {k.split('_')[1]}" for k in
                       ("skipped_entities", "skipped_relations", "skipped_variants") if stats[k]]
            if skipped:
                msg += f"; skipped {', '.join(skipped)} that did not match the text"
        else:
            variants = sum(bool(r.get("variant_of")) for r in records)
            if variants:
                msg += f" ({variants} variant records left out)"
        self.say(msg + ". Use 'Save session' to enable autosave.")

    def open_session(self, path: str | None = None) -> None:
        if not self._confirm_discard():
            return
        path = path or filedialog.askopenfilename(
            parent=self.root, title="Open session",
            filetypes=[("Curation sessions", "*.curation.json"), ("JSON", "*.json"), ("All files", "*")])
        if not path:
            return
        try:
            try:
                s = model.load_session(path)
            except FileNotFoundError as missing:
                messagebox.showinfo("Find data file", f"The session's data file was not found:\n{missing}\n\n"
                                    "Please locate it.", parent=self.root)
                csv_path = filedialog.askopenfilename(parent=self.root, title="Locate data file",
                                                      filetypes=DATA_FILETYPES)
                if not csv_path:
                    return
                s = model.load_session(path, csv_path)
        except Exception as e:
            messagebox.showerror("Open session", f"Could not open the session:\n{e}", parent=self.root)
            return
        self.session, self.session_path, self.dirty = s, path, False
        self.random_var.set(s.random_order)
        self.random_check.configure(state="normal")
        self.active_etype = self.active_rtype = None
        self.variant_name = ""
        self._update_title()
        self.render()
        done = sum(d.done for d in s.docs.values())
        self.say(f"Session loaded: {len(s)} documents, {done} done. Autosave is on.")

    def save_session(self, save_as: bool = False) -> bool:
        if not self.session:
            return False
        path = self.session_path
        if save_as or not path:
            csv_path = Path(self.session.csv_path)
            path = filedialog.asksaveasfilename(
                parent=self.root, title="Save session", initialdir=csv_path.parent,
                initialfile=f"{csv_path.stem}.curation.json", defaultextension=".json",
                filetypes=[("Curation sessions", "*.curation.json")])
            if not path:
                return False
        try:
            self._write_session(path)
        except OSError as e:
            messagebox.showerror("Save session", str(e), parent=self.root)
            return False
        self.say(f"Saved {Path(path).name}. Autosave is on.")
        return True

    def export_dialog(self) -> None:
        if not self.session:
            return
        self.sync_text()
        opts = ExportDialog(self.root).result
        if not opts:
            return
        csv_path = Path(self.session.csv_path)
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Export JSONL", initialdir=csv_path.parent,
            initialfile=f"{csv_path.stem}{'.curated' if csv_path.suffix.lower() == '.jsonl' else ''}.jsonl",
            defaultextension=".jsonl",
            filetypes=[("JSON Lines", "*.jsonl")])
        if not path:
            return
        try:
            stats = model.export(self.session, path, **opts)
        except (OSError, ValueError) as e:
            messagebox.showerror("Export", str(e), parent=self.root)
            return
        variants = f" (including {stats['variants']} variants)" if stats["variants"] else ""
        msg = (f"Exported {stats['docs']} documents{variants}, {stats['entities']} entities and "
               f"{stats['relations']} directed relations.\n\n" + "\n".join(stats["files"]))
        if stats["bio_dropped"]:
            msg += (f"\n\nNote: {stats['bio_dropped']} overlapping spans could not be represented in the "
                    "BIO file (the longer span was kept). The JSONL contains all of them.")
        if stats["gliner_split"]:
            msg += (f"\n\nGLiNER: {stats['gliner_split']} words were split where an entity covers only "
                    "part of them (e.g. CRP in CRP-mediated). GLiNER's default splitter keeps such words "
                    "whole, so it cannot find those entities at prediction time.")
        messagebox.showinfo("Export", msg, parent=self.root)

    def on_close(self) -> None:
        self.sync_text()
        if self._confirm_discard():
            self.root.destroy()


class ColumnDialog(simpledialog.Dialog):
    """Ask which column holds the text and which (optional) holds the id, and for a
    JSONL file with annotations, whether to import them."""

    NO_ID = "(row number)"

    def __init__(self, parent, columns: list[str], guess: str, annotated: tuple[int, int] = (0, 0)):
        self.columns, self.guess, self.annotated, self.result = columns, guess, annotated, None
        super().__init__(parent, "Choose columns")

    def body(self, master):
        ttk.Label(master, text="Text column:").grid(row=0, column=0, sticky="w", padx=4, pady=4)
        self.text_cb = ttk.Combobox(master, values=self.columns, state="readonly", width=30)
        self.text_cb.set(self.guess)
        self.text_cb.grid(row=0, column=1, padx=4, pady=4)
        ttk.Label(master, text="ID column:").grid(row=1, column=0, sticky="w", padx=4, pady=4)
        guess_id = next((c for c in self.columns if c.strip().lower() in ("id", "doc_id", "uuid")), self.NO_ID)
        self.id_cb = ttk.Combobox(master, values=[self.NO_ID] + self.columns, state="readonly", width=30)
        self.id_cb.set(guess_id)
        self.id_cb.grid(row=1, column=1, padx=4, pady=4)
        self.import_ann, self.keep_done = tk.BooleanVar(value=bool(self.annotated[0])), tk.BooleanVar(value=False)
        if self.annotated[0]:
            docs, ents = self.annotated
            ttk.Checkbutton(master, text=f"Import annotations ({ents} entities in {docs} records)",
                            variable=self.import_ann).grid(row=2, column=0, columnspan=2, sticky="w", padx=4, pady=(8, 2))
            ttk.Checkbutton(master, text="Keep their 'done' status (otherwise they open for review)",
                            variable=self.keep_done).grid(row=3, column=0, columnspan=2, sticky="w", padx=4)
        return self.text_cb

    def apply(self):
        id_col = self.id_cb.get()
        self.result = (self.text_cb.get(), None if id_col == self.NO_ID else id_col,
                       self.import_ann.get(), self.keep_done.get())


class ExportDialog(simpledialog.Dialog):
    def __init__(self, parent):
        self.result = None
        super().__init__(parent, "Export")

    def body(self, master):
        self.only_done = tk.BooleanVar(value=False)
        self.bio = tk.BooleanVar(value=True)
        self.csv = tk.BooleanVar(value=False)
        self.gliner = tk.BooleanVar(value=False)
        ttk.Label(master, text="Writes <name>.jsonl with every locked document, plus:").pack(anchor="w", pady=(0, 6))
        ttk.Checkbutton(master, text="BIO token tags (<name>.bio.txt)", variable=self.bio).pack(anchor="w")
        ttk.Checkbutton(master, text="Annotated copy of the CSV (<name>.annotated.csv)",
                        variable=self.csv).pack(anchor="w")
        ttk.Checkbutton(master, text="GLiNER / GLiNER-relex training data (<name>.gliner.json)",
                        variable=self.gliner).pack(anchor="w")
        ttk.Checkbutton(master, text="Only documents marked done", variable=self.only_done).pack(
            anchor="w", pady=(6, 0))

    def apply(self):
        self.result = {"only_done": self.only_done.get(), "bio": self.bio.get(),
                       "annotated_csv": self.csv.get(), "gliner": self.gliner.get()}


class VariantDialog(simpledialog.Dialog):
    """Name a new variant and choose whether relations are copied."""

    def __init__(self, parent, default: str, source: model.Doc):
        self.default, self.source, self.result = default, source, None
        super().__init__(parent, "New variant")

    def body(self, master):
        src = self.source
        what = (f"Copies the text and {len(src.entities)} entities of {src.doc_id}." if src.locked
                else f"Copies the text of {src.doc_id} (it has no entities yet).")
        ttk.Label(master, text=what).grid(row=0, column=0, columnspan=2, sticky="w", padx=4, pady=(4, 8))
        ttk.Label(master, text="Name:").grid(row=1, column=0, sticky="w", padx=4)
        self.name = ttk.Entry(master, width=24)
        self.name.insert(0, self.default)
        self.name.select_range(0, "end")
        self.name.grid(row=1, column=1, sticky="w", padx=4)
        self.id_label = ttk.Label(master, foreground="#555")
        self.id_label.grid(row=2, column=1, sticky="w", padx=4, pady=(2, 6))
        self.name.bind("<KeyRelease>", self._show_id)
        self._show_id()
        self.keep = tk.BooleanVar(value=False)
        n = len(src.relations) if src.locked else 0
        ttk.Checkbutton(master, text=f"Keep relations ({n})", variable=self.keep,
                        state="normal" if n else "disabled").grid(row=3, column=0, columnspan=2, sticky="w", padx=4)
        return self.name

    def _show_id(self, _event=None):
        name = "_".join(self.name.get().split())
        orig_id = self.source.variant_of or self.source.doc_id
        self.id_label.configure(text=f"id: {orig_id}-{name}" if name else "id: (type a name)")

    def validate(self):
        return bool(self.name.get().strip())

    def apply(self):
        self.result = (self.name.get(), self.keep.get())


def main() -> None:
    root = tk.Tk(className="Melquiades")  # WM_CLASS, for window-manager rules
    app = App(root)
    if len(sys.argv) > 1:
        arg = sys.argv[1]
        root.after(50, lambda: app.open_session(arg) if arg.endswith(".json") else app.open_csv(arg))
    root.mainloop()


if __name__ == "__main__":
    main()
