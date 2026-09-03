"""F4 Mic Lab — Textual front over the EXISTING moon/miclab.py engine.

Zero engine changes: we drive lab.key(code) and read lab attributes
(mode/sub/input_buf/lines/word/…), exactly like v1 does. Keys mirror the
v1 rebuild (commit 005717c): r/d/t/i/g/v/m/l/e/w/s/p, digits, x = abort/
back at submenu, Esc = back-stack, Enter submits path input. Commands are
case-insensitive (Mono §2.2); path input stays exact.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import Static

from ..theme import STATUS_GLYPH

_CMD_KEYS = "r d t i g v m l e w s p 1-9"


class MicLabPage(Widget):
    can_focus = True
    """Mic Lab dashboard: menu body + meters rail + per-state key hints."""

    BINDINGS = [
        ("escape", "lab_esc", "Back"),
        ("x", "lab_x", "Abort/back"),
        ("enter", "lab_enter", "Submit"),
        ("r", "lab_key('r')", "Record"),
        ("d", "lab_key('d')", "Data"),
        ("t", "lab_key('t')", "Autotune"),
        ("i", "lab_key('i')", "Import/train"),
        ("g", "lab_key('g')", "GO retrain"),
        ("v", "lab_key('v')", "Verify"),
        ("m", "lab_key('m')", "Meters"),
        ("l", "lab_key('l')", "Log"),
        ("e", "lab_key('e')", "Engine"),
        ("w", "lab_key('w')", "Wake"),
        ("s", "lab_key('s')", "Score"),
        ("p", "lab_key('p')", "Profile"),
    ]

    def compose(self) -> ComposeResult:
        with Horizontal():
            with VerticalScroll(id="mlab-body"):
                yield Static("", id="mlab-main")
            with Vertical(id="mlab-rail"):
                yield Static("", id="mlab-rms")
                yield Static("", id="mlab-wake")
                yield Static("", id="mlab-pool")
        yield Static("", id="mlab-hints")

    def on_mount(self) -> None:
        from engines.voice.moon.miclab import MicLab  # engine, untouched
        self.lab = MicLab(notify=lambda s: self.call_from_thread(
            self._refresh) if s else None)
        self._refresh()
        # engine mutates itself from worker threads; re-render on a cadence
        self.set_interval(0.3, self._refresh)

    # ── engine drive (same protocol as v1 _miclab_key) ───────────────
    @property
    def _at_root(self) -> bool:
        return (self.lab.sub is None and self.lab.input_buf is None
                and self.lab.mode == "menu")

    def action_lab_esc(self) -> None:
        if self._at_root:
            self.app.action_page("dash")   # lab root → F1 (back-stack top)
        else:
            self.lab.key(27)               # input → menu → lab root
        self._render()

    def action_lab_enter(self) -> None:
        self.lab.key(13)                   # Enter submits path input
        self._render()

    def action_lab_x(self) -> None:
        if self.lab.sub is None and self.lab.input_buf is None:
            import importlib
            from engines.voice.moon import miclab as _m
            importlib.reload(_m)           # v1 parity: x = hot engine reload
            self.lab = _m.MicLab(notify=lambda s: None)
        else:
            self.lab.key(ord("x"))         # inside a section: abort/back
        self._render()

    def action_lab_key(self, ch: str) -> None:
        if self.lab.input_buf is not None:
            for c in ch:
                self.lab.key(ord(c))       # path input: exact chars
        else:
            self.lab.key(ord(ch.lower()))  # commands case-insensitive
        self._refresh()

    # ── render ───────────────────────────────────────────────────────
    def _refresh(self) -> None:
        if not hasattr(self, "lab"):
            return
        lab = self.lab
        title = {"record": "RECORD WIZARD", "tuning": "AUTOTUNE",
                 "diagnose": "DIAGNOSE", "done": "DONE"}.get(
                     lab.mode, "MIC LAB · " + lab.word)
        body = self.query_one("#mlab-main", Static)
        body.update("\n".join([f"[b]{title}[/b]"] + list(lab.lines)))

        pool = lab._pool_count()
        ready = lab._ready_count()
        rail = self.query_one("#mlab-pool", Static)
        rail.update(
            f"word  [b]{lab.word}[/b]\n"
            f"pool  {pool} wavs\n"
            f"ready {ready} takes\n"
            f"cyc   {lab.cycles_done}/{lab.cycles_target or '—'}"
            + (f" ({lab.cycles_bad} bad)" if lab.cycles_bad else ""))

        hints = self.query_one("#mlab-hints", Static)
        if lab.input_buf is not None:
            typed = lab.input_buf
            hints.update(f"path: {typed}▌  ·  [b]enter[/b] submit · "
                         f"[b]esc[/b] cancel")
        elif lab.sub is not None:
            hints.update(f"[b]{_CMD_KEYS}[/b] · [b]x[/b] abort · "
                         f"[b]esc[/b] lab root")
        else:
            hints.update(f"[b]{_CMD_KEYS}[/b] · [b]x[/b] reload · "
                         f"[b]esc[/b] F1 dashboard")
