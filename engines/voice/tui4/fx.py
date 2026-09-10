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


def _nebula_cell(x: int, y: int, t: int) -> tuple[str, str]:
    hs = _hash(x, y)
    r = hs % 100
    tw = ((hs >> 7) + t) % 100
    glow = (math.sin(x * 0.055 + t * 0.35)
            + math.sin(y * 0.085 - t * 0.27)
            + math.sin((x + y) * 0.045 + t * 0.18))
    if r < 3:      # bright twinkling star
        return ("✦" if tw < 40 else "*",
                _NEBULA_COLS[hs % len(_NEBULA_COLS)])
    if r < 7:      # faint star
        return "·", "#4C3A85" if tw < 60 else "#2E2258"
    if glow > 1.55:   # dense nebula dust
        return "░", "#241A4A" if (hs >> 3) & 1 else "#2C2058"
    if glow > 1.15:   # haze
        return "·", "#1E1740"
    return " ", ""


def _aurora_cell(x: int, y: int, t: int) -> tuple[str, str]:
    """Vertical curtains of light — cyan/violet bands + sparse stars."""
    hs = _hash(x, y)
    band = math.sin(x * 0.16 + t * 0.42) + 0.55 * math.sin(
        x * 0.043 - t * 0.2 + 1.7)
    fall = (y * 0.11 + t * 0.5 + (hs & 15) * 0.12) % 6.0  # falling streaks
    if hs % 100 < 2:
        return "✧", theme.ACCENT if (hs >> 5) & 1 else theme.MOONLIGHT
    if 0.9 < band < 1.6 and fall < 3.4:
        return ("│", theme.ACCENT if band > 1.3 else "#3E7FA8")
    if 1.55 < band < 1.9:
        return "·", "#27435C"
    return " ", ""


def _ember_cell(x: int, y: int, t: int) -> tuple[str, str]:
    """Rising ember sparks + heat shimmer — SOLAR/ROSE on deep violet."""
    hs = _hash(x, y)
    rise = (y * 0.35 - t * 0.9 + (hs % 17) * 0.37) % 30.0
    sway = math.sin((y * 0.2) + t * 0.6 + (hs & 7)) * 2.2
    col = int(x + sway) % 1000
    if hs % 100 < 2 and rise < 9:
        return ("✦" if rise < 3 else "·",
                theme.SOLAR if rise < 5 else theme.ASTRA_ROSE)
    if 18 < (hs >> 4) % 40 < 22 and rise < 22 and col % 7 == 0:
        return "·", "#7C3A2E"
    return " ", ""


def _moonpool_cell(x: int, y: int, t: int) -> tuple[str, str]:
    """Runic ripples — concentric rune rings fading outward."""
    hs = _hash(x, y)
    cx, cy = 40, 12  # relative center; looks right on any panel size
    d = math.hypot((x - cx) * 1.0, (y - cy) * 2.1)
    ring = d * 0.55 - t * 1.1
    frac = ring - math.floor(ring)
    if hs % 100 < 2:
        return "✧", theme.MOONLIGHT
    if 0.86 < frac < 1.0 and d < 46:
        rune = _RUNES[(int(d) + t) % len(_RUNES)]
        shade = theme.PULSE if d < 12 else (theme.ION if d < 26
                                            else "#4C3A85")
        return rune, shade
    if 0.80 < frac < 0.86 and d < 40:
        return "·", "#2E2258"
    return " ", ""


SHADERS = ("nebula", "aurora", "ember", "moonpool")
_CELL_FNS = {"nebula": _nebula_cell, "aurora": _aurora_cell,
             "ember": _ember_cell, "moonpool": _moonpool_cell}


class NebulaShader(Widget):
    """Pluggable full-area ANSI shader — pure function of (x, y, t).

    SHADERS registry: nebula · aurora · ember · moonpool. S cycles the
    active effect on ALL mounted shader instances at once (login, intro,
    and the page backdrop share the choice via the module).
    """

    can_focus = False
    DEFAULT_CSS = ("NebulaShader { position: absolute; width: 100%; "
                   "height: 100%; }")
    _active = "nebula"   # module-level: one choice, every instance follows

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
        fn = _CELL_FNS[NebulaShader._active]
        t = self._t
        for y in range(h):
            if y:
                txt.append("\n")
            for x in range(w):
                ch, col = fn(x, y, t)
                if col:
                    txt.append(ch, style=col)
                else:
                    txt.append(ch)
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
        yield Static(f"[{theme.DIM}]✦ · ˚ summoning ˚ · ✦[/{theme.DIM}]",
                     id="intro-summon")
        yield BrailleCore(id="intro-core")
        yield Static("", id="intro-art", markup=True)
        yield Static("", id="intro-sub", markup=True)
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
        # subtitle fades in after the name lands
        sub = self.query_one("#intro-sub", Static)
        if t > len(APP_TITLE) * 2 + 4:
            sub.update(f"[{theme.DIM}]moonlight voice companion"
                       f"[/{theme.DIM}]")
        hint = self.query_one("#intro-hint", Static)
        if t > len(APP_TITLE) * 2 + 7:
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
