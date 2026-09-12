"""F4 Mic Lab — Textual front over the EXISTING moon/miclab.py engine.

Zero engine changes: we drive lab.key(code) and read lab attributes
(mode/sub/input_buf/lines/word/…), exactly like v1 does. Keys mirror the
v1 rebuild (commit 005717c): r/d/t/i/g/v/m/l/e/w/s/p, digits, x = abort/
back at submenu, Esc = back-stack, Enter submits path input. Commands are
case-insensitive (Mono §2.2); path input stays exact.
"""
from __future__ import annotations

import threading as _t
import time as _time

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import Static

from ..theme import STATUS_GLYPH, bar
from ..engine import ENGINE, safe

_CMD_KEYS = "r d t i g v m l e w s p 1-9"
# engine keys are per-submenu — one hint string lying for all four is worse
# than none (57a0605 taught root; submenu half stayed generic)
_SUB_KEYS = {"record": "w s 1-9 g", "train": "w e i r g",
             "diagnose": "v m l", "tune": "g"}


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
        # path-input characters (digits/punct otherwise bubble to app
        # bindings = page-switch mid-typing). Page bindings shadow app ones.
        *[(d, "lab_key('" + d + "')", "") for d in "0123456789"],
        *[(c, "lab_key('" + c + "')", "")
          for c in ("dot", "underscore", "minus", "slash")],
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

    def on_show(self) -> None:
        # boot/page-switch race can leave focus on the hidden dash speak-input
        # (settings' proven fix — same claim here so r/t/d/i reach the engine)
        self.focus()

    def on_mount(self) -> None:
        from engines.voice.moon.miclab import MicLab  # engine, untouched
        # notify fires from BOTH: the engine's worker threads (train/diagnose)
        # AND, for instant messages ("set takes first"), the UI thread inside
        # key(). call_from_thread raises if already on the app thread, so
        # route by thread id (refresh is sync and cheap).
        self.lab = MicLab(notify=lambda s: s and self._notify(s))
        self._app_tid = _t.get_ident()  # on_mount runs on the app thread
        self._refresh()
        # engine mutates itself from worker threads; re-render on a cadence
        self.set_interval(0.3, self._refresh)

    def _notify(self, s: str) -> None:
        # engine messages ("set takes first: press 1..9") were dropped on the
        # floor — user pressed g, nothing visible happened, looked broken
        self._last_msg = (s, _time.monotonic())
        self._notify_refresh()

    def _notify_refresh(self) -> None:
        if _t.get_ident() == self._app_tid:
            self._refresh()
        else:
            self.app.call_from_thread(self._refresh)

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

    _KEYCHAR = {"dot": ".", "underscore": "_", "minus": "-", "slash": "/"}

    def action_lab_key(self, ch: str) -> None:
        ch = self._KEYCHAR.get(ch, ch)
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
        if lab.mode == "menu" and not lab.lines:
            # engine gives empty lines at root; inject v1's intro copy
            lab.lines = [
                "teach her to wake when YOU say the word.",
                "pick a section — ESC always goes back:",
                "",
                "r  RECORD — she counts down, you speak, she grades",
                "   every take ✓/✗ and re-asks the bad ones",
                "i  TRAIN — give her recordings (import files or",
                "   record new), then she practices (trains) on them",
                "d  DIAGNOSE — she's ignoring you? find out why:",
                "   checks mic, speech-gate and both word models",
                "t  AUTOTUNE — fixes mic loudness automatically",
                "",
                "new here? t once, then r a few takes, then i → g.",
            ]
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

        # P10: live meters on the rail — RMS from the engine's own meter
        # (was two dead Statics burning rail space since P4)
        stats = safe(ENGINE.stats, None) or {}
        cap = stats.get("capture") or {}
        rms = float(cap.get("rms", 0.0) or 0.0)
        rms_hist = getattr(self, "_rms_hist", None)
        if rms_hist is None:
            rms_hist = self._rms_hist = []
        rms_hist.append(rms)
        del rms_hist[:-24]                      # keep last 24 samples
        peak = max(rms_hist)
        col = ("#F87171" if rms > 0.05
               else "#A7F3D0" if rms > 0.015 else "#67E8F9")
        self.query_one("#mlab-rms", Static).update(
            f"rms  {bar(min(rms / 0.1, 1.0), 14, col)}\n"
            f"     {rms:.3f} peak {peak:.3f}")
        wake = stats.get("wake") or {}
        scores = wake.get("last_scores") or {}
        wsc = float(scores.get(lab.word, 0.0) or 0.0)
        self.query_one("#mlab-wake", Static).update(
            f"wake {bar(min(wsc, 1.0), 14, '#C4B5FD')}\n"
            f"     {wsc:.2f} {lab.word}")

        hints = self.query_one("#mlab-hints", Static)
        msg = getattr(self, "_last_msg", None)
        msg = msg[0] if msg and _time.monotonic() - msg[1] < 6 else None
        if lab.input_buf is not None:
            typed = lab.input_buf
            hints.update(f"path: {typed}▌  ·  [b]enter[/b] submit · "
                         f"[b]esc[/b] cancel")
        elif msg:
            keys = _SUB_KEYS.get(lab.sub, _CMD_KEYS)
            hints.update(f"[b][#F87171]{msg}[/#F87171][/b]   "
                         f"[b]{keys}[/b]")
        elif lab.sub is not None:
            keys = _SUB_KEYS.get(lab.sub, _CMD_KEYS)
            hints.update(f"[b]{keys}[/b] · [b]x[/b] abort · "
                         f"[b]esc[/b] lab root")
        else:
            hints.update(f"[b]{_CMD_KEYS}[/b] · [b]x[/b] reload · "
                         f"[b]esc[/b] F1 dashboard")
