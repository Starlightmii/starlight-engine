"""fx — cinematic layer: nebula backdrop shader, rune dividers, intro.

· NebulaShader — full-area ANSI starfield + drifting violet nebula.
  One instance inside #pages paints the environment for EVERY page
  automatically ("automatic envs"); login + intro mount their own.
  15fps tick, skipped when the widget has no region (hidden pages).
· rune_rule — drifting rune glyphs along a ◆──✦──◆ divider.
· IntroScreen — the living moon (BrailleCore) + letter-by-letter
  STARLIGHT reveal + rune divider. Skippable with any key; typed
  characters flow THROUGH into the login passphrase — typing
  `starlight⏎` from frame zero logs you in without touching the gate.

TUI4_FROZEN=1 (snapshot gate): no timers, t frozen at 0 — the shader
field is a pure function of (x, y), so goldens stay deterministic.
"""
from __future__ import annotations

import math
import os

from rich.text import Text
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Static

from . import theme
from .core import BrailleCore

APP_TITLE = "STARLIGHT"  # mirrors app.APP_TITLE (late import avoids a cycle)

_NEBULA_COLS = ("#6D5BB8", "#8B7BD8", theme.ION, theme.ACCENT,
                "#4C3A85", "#B9A8F0", theme.MOONLIGHT)


def _hash(x: int, y: int) -> int:
    """Deterministic per-cell noise (stable across frames and runs)."""
    h = (x * 73856093) ^ (y * 19349663)
    return ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF


class NebulaShader(Widget):
    """Starfield + nebula glow, ANSI-only. Pure function of (x, y, t)."""

    can_focus = False
    DEFAULT_CSS = ("NebulaShader { position: absolute; width: 100%; "
                   "height: 100%; }")

    def __init__(self, fps: float = 15.0, **kw) -> None:
        super().__init__(**kw)
        self._t = 0
        self._fps = fps

    def on_mount(self) -> None:
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        self.set_interval(1 / self._fps, self._tick)

    def _tick(self) -> None:
        if self.size.width < 2:  # zero region → page hidden, skip work
            return
        self._t += 1
        self.refresh()

    def render(self) -> Text:
        w, h = self.size.width, self.size.height
        txt = Text()
        if w < 2 or h < 2:
            return txt
        t = self._t
        for y in range(h):
            if y:
                txt.append("\n")
            for x in range(w):
                hs = _hash(x, y)
                r = hs % 100
                tw = ((hs >> 7) + t) % 100
                glow = (math.sin(x * 0.055 + t * 0.35)
                        + math.sin(y * 0.085 - t * 0.27)
                        + math.sin((x + y) * 0.045 + t * 0.18))
                if r < 3:      # bright twinkling star
                    txt.append("✦" if tw < 40 else "*",
                               style=_NEBULA_COLS[hs % len(_NEBULA_COLS)])
                elif r < 7:    # faint star
                    txt.append("·", style="#4C3A85" if tw < 60 else "#2E2258")
                elif glow > 1.55:   # dense nebula dust
                    txt.append("░", style="#241A4A" if (hs >> 3) & 1
                               else "#2C2058")
                elif glow > 1.15:   # haze
                    txt.append("·", style="#1E1740")
                else:
                    txt.append(" ")
        return txt


_RUNES = "✦✧☽☾✧◆·"


def rune_rule(width: int, phase: int = 0) -> str:
    """◆──✦──◆ divider with runes drifting along the track."""
    rule = theme.astra_rule(width)
    out = []
    for i, ch in enumerate(rule):
        if ch == "─" and (i * 7 + phase * 3) % 23 == 0:
            out.append(f"[{theme.PULSE}]{_RUNES[(i + phase) % len(_RUNES)]}"
                       f"[/{theme.PULSE}]")
        else:
            out.append(ch)
    return "".join(out)


class IntroScreen(Screen):
    """Living moon + STARLIGHT letter reveal. Any key skips; typed
    characters flow through into the login passphrase."""

    BINDINGS = [("escape", "finish", "Skip")]

    def compose(self):
        yield NebulaShader(id="intro-fx")
        yield BrailleCore(id="intro-core")
        yield Static("", id="intro-art", markup=True)
        yield Static(theme.astra_rule(56), id="intro-rule", markup=True)
        yield Static("", id="intro-hint", markup=True)

    def on_mount(self) -> None:
        self._t = 0
        self._typed: list[str] = []
        self._done = False
        self.query_one("#intro-core", BrailleCore).feed("idle")
        if os.environ.get("TUI4_FROZEN") == "1":
            self._paint()
            return
        self.set_interval(1 / 12, self._paint)
        self.set_timer(4.2, self._finish)

    def _paint(self) -> None:
        if self._done:
            return
        self._t += 1
        t = self._t
        parts = []
        for i, ch in enumerate(APP_TITLE):
            if t > i * 2 + 2:    # landed — gradient letter
                parts.append(theme.astra_wordmark(ch, offset=t // 4 + i))
            elif t > i * 2:      # materializing
                parts.append(f"[{theme.ACCENT}]✧[/{theme.ACCENT}]")
            else:                # not yet
                parts.append(f"[{theme.DIM}]·[/{theme.DIM}]")
        self.query_one("#intro-art", Static).update(" ".join(parts))
        hint = self.query_one("#intro-hint", Static)
        if t > len(APP_TITLE) * 2 + 4:
            hint.update(f"[{theme.DIM}]press any key — or type your "
                        f"passphrase to flow straight in[/{theme.DIM}]")

    def on_key(self, event) -> None:
        key = event.key
        if key == "enter":
            event.stop(); event.prevent_default()
            self._finish()
        elif key in ("tab", "space"):
            event.stop(); event.prevent_default()
            self._finish()
        elif len(key) == 1:  # a passphrase char — buffer it, flow through
            event.stop(); event.prevent_default()
            self._typed.append(key)
            self._finish()

    def action_finish(self) -> None:
        self._finish()

    def _finish(self) -> None:
        if self._done:
            return
        self._done = True
        try:
            self.query_one("#intro-core", BrailleCore).halt()
        except Exception:
            pass
        typed = "".join(self._typed)
        from .app import LOGIN_PASSWORD, LoginGate
        self.app.pop_screen()          # dash is already alive underneath
        if typed == LOGIN_PASSWORD:    # typed straight through — logged in
            return
        gate = LoginGate()             # skip / wrong-or-partial → the gate
        gate._intro_typed = typed      # applied in gate.on_mount (no race)
        self.app.push_screen(gate)
