"""fx — cinematic layer: nebula backdrop shader, intro.

· NebulaShader — full-area ANSI starfield + drifting nebula.
  One instance inside #pages paints the environment for EVERY page
  when the environment effect is enabled.
  15fps tick, skipped when the widget has no region (hidden pages).
  Motion is three parallax planes — far bright stars (slowest drift),
  mid-plane clouds, near faint stars (fastest) — each star twinkling
  at its own rate, plus one shooting star per ~24s cycle. Star/dust
  colors are graded to the live persona palette (roses under ZERO TWO).
· IntroScreen — a centered animated welcome with measured startup checks and a Kitty title sequence.
  Enter or Escape opens the workspace directly.

TUI4_FROZEN=1 (snapshot gate): no timers, t frozen at 0 — every
motion term is proportional to t and the palette is pinned to the
original violet set, so goldens stay a pure function of (x, y).
"""
from __future__ import annotations

import asyncio
from functools import lru_cache
import math
import os
import time
from typing import NamedTuple

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import work
from textual.screen import Screen
from textual.strip import Strip
from textual.containers import Vertical
from textual.widget import Widget
from textual.widgets import Static

from . import lightfield, theme
from .boot import boot_snapshot
from .kitwidgets import call_ui
from .persona import PERSONA, _mix

APP_TITLE = "STARLIGHT"  # mirrors app.APP_TITLE (late import avoids a cycle)

_FROZEN = os.environ.get("TUI4_FROZEN") == "1"  # snapshot gate, read once

_RUNES = "✦✧☽☾✧◆·"


def _hash(x: int, y: int) -> int:
    """Deterministic per-cell noise (stable across frames and runs)."""
    h = (x * 73856093) ^ (y * 19349663)
    return ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF


class Pal(NamedTuple):
    """Grading set: bright-star / faint-star / dust / haze colors."""
    stars: tuple
    faint: tuple
    dust: tuple
    haze: str


# the original hand-tuned violet field — frozen goldens pin to this
_FROZEN_PAL = Pal(
    stars=("#6D5BB8", "#8B7BD8", theme.ION, theme.ACCENT,
           "#4C3A85", "#B9A8F0", theme.MOONLIGHT),
    faint=("#4C3A85", "#2E2258"),
    dust=("#241A4A", "#2C2058"),
    haze="#1E1740")

_PAL = _FROZEN_PAL          # live grading target, refreshed by _palette()
_PAL_SIG: tuple | None = None


def _palette() -> Pal:
    """Grade the field to the live persona: the accent/ring/glow
    ladder over the deep-space base (moonlight → violets, ZERO TWO →
    roses), sampled from the blended Persona while a 150ms crossfade
    runs. FROZEN mode returns the original set untouched, so whatever
    /tmp/starlight_persona holds can never drift a golden."""
    global _PAL, _PAL_SIG
    if _FROZEN:
        return _FROZEN_PAL
    p = PERSONA.colors()
    sig = (p.glow, p.ring, p.accent)
    if sig != _PAL_SIG:
        bg = theme.ASTRA_BG
        _PAL_SIG = sig
        _PAL = Pal(
            stars=(p.glow, p.ring, p.accent, theme.ACCENT,
                   _mix(p.glow, bg, 0.45), _mix(p.ring, p.soft, 0.55),
                   p.soft),
            faint=(_mix(p.glow, bg, 0.50), _mix(p.glow, bg, 0.68)),
            dust=(_mix(p.glow, bg, 0.75), _mix(p.glow, bg, 0.65)),
            haze=_mix(p.glow, bg, 0.85))
    return _PAL


_CYCLE = 360        # ticks between shooting stars (~24s at 15fps)
_SHOT_AT = 200     # streak start tick — far from t=0, frozen frames never show it
_SHOT_TICKS = 12   # streak lifetime (~0.8s)


def _shoot(x: int, y: int, t: int) -> tuple[str, str] | None:
    """One diagonal meteor per cycle — 5 cells/tick with a fading
    6-cell tail, re-seeded each cycle so every pass takes a new line."""
    ph = t % _CYCLE
    if not _SHOT_AT <= ph < _SHOT_AT + _SHOT_TICKS:
        return None
    seed = _hash(t // _CYCLE, 0x5EED)
    x0 = seed % 90 - 30
    y0 = seed % 36 - 6
    j = ph - _SHOT_AT - (y - y0)     # 0 = head … 6 = tail end
    if not 0 <= j <= 6 or x != x0 + 5 * (y - y0):
        return None
    if j == 0:
        return "✧", "#F5F3FF"       # hot white head
    tail = (_PAL.stars[2], _PAL.stars[1], _PAL.stars[5],
            _PAL.faint[0], _PAL.faint[1], _PAL.dust[1])
    return "·", tail[j - 1]


def _nebula_cell(x: int, y: int, t: int) -> tuple[str, str]:
    pal = _PAL
    # far plane — bright stars, slowest drift, each twinkling at its
    # own rate. Every shift is proportional to t, so t=0 (frozen) is
    # exactly the original field.
    hs = _hash(x - (t >> 4), y)
    if hs % 100 < 3:
        tw = ((hs >> 7) + t * (1 + (hs >> 11) % 3)) % 100
        return ("✦" if tw < 40 else "*",
                pal.stars[hs % len(pal.stars)])
    # near plane — faint stars drift fastest (parallax depth)
    hs = _hash(x - (t >> 2), y)
    if hs % 100 < 7:
        tw = ((hs >> 7) + t) % 100
        return "·", pal.faint[0] if tw < 60 else pal.faint[1]
    # middle plane — clouds drift sideways between the two star layers
    gx = x - (t >> 3)
    glow = (math.sin(gx * 0.055 + t * 0.35)
            + math.sin(y * 0.085 - t * 0.27)
            + math.sin((gx + y) * 0.045 + t * 0.18))
    hs = _hash(x, y)
    if glow > 1.55:   # dense nebula dust
        return "░", pal.dust[0] if (hs >> 3) & 1 else pal.dust[1]
    if glow > 1.15:   # haze
        return "·", pal.haze
    shot = _shoot(x, y, t)           # streaks only mark empty sky
    return shot if shot else (" ", "")


def _aurora_cell(x: int, y: int, t: int) -> tuple[str, str]:
    """Vertical curtains of light — cyan/violet bands + sparse stars."""
    hs = _hash(x, y)
    band = math.sin(x * 0.16 + t * 0.42) + 0.55 * math.sin(
        x * 0.043 - t * 0.2 + 1.7)
    fall = (y * 0.11 + t * 0.5 + (hs & 15) * 0.12) % 6.0  # falling streaks
    if hs % 100 < 2:
        return "✧", theme.ACCENT if (hs >> 5) & 1 else _PAL.stars[6]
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
        return "✧", _PAL.stars[6]
    if 0.86 < frac < 1.0 and d < 46:
        rune = _RUNES[(int(d) + t) % len(_RUNES)]
        shade = theme.PULSE if d < 12 else (theme.ION if d < 26
                                            else _PAL.faint[0])
        return rune, shade
    if 0.80 < frac < 0.86 and d < 40:
        return "·", _PAL.faint[1]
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
        if _FROZEN:            # snapshot gate: no timer, t stays 0
            return
        self.set_interval(1 / self._fps, self._tick)

    def _tick(self) -> None:
        if not self.display or self.size.width < 2 or getattr(self.app, "motion_paused", False):
            return
        self._t += 1
        self.refresh()

    def render(self) -> Text:
        w, h = self.size.width, self.size.height
        txt = Text()
        if w < 2 or h < 2:
            return txt
        _palette()                    # refresh persona grading (cached)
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


@lru_cache(maxsize=4)
def _eclipse_mask(width, height):
    """Sample the disc and tilted band at the terminal's 2×4 dot resolution."""
    radius = min(height*.38, width*.11)
    if radius < 1.5:
        return ()
    rx, ry = 4*radius/width, 2*radius/height
    angles = (math.tau*i/512 for i in range(513))
    rim = [(rx*math.cos(a), ry*math.sin(a)) for a in angles]
    band = []
    for i in range(2*width):
        x = (i+.5)/width - 1
        y = ry*(.09 + .40/(1+(x/rx)**2) - .16*x/rx)
        if abs(y) < 1:
            band.append((x, y))
    strokes = [(path, None, .01) for path in (rim, band)]
    return tuple(line for line, _ in lightfield.dot_grid(strokes, width, height))


def _terminal_title(w: int, h: int, t: float, p: dict) -> list[Text]:
    """A character-cell eclipse and stencil lettering for ordinary terminals."""
    name = (
        "╭─── ──┬──  ╱╲   ┌──╮  ╷     ╷  ╭───  ╷  ╷ ──┬──",
        "╰──╮   │   ╱──╲  ├─┬╯  │     │  │ ─┐  ├──┤   │  ",
        "───╯   ╵  ╱    ╲ ╵ ╰─  └───  ╵  ╰──╯  ╵  ╵   ╵  ",
    ) if w >= 54 and h >= 6 else ("S T A R L I G H T" if w >= 17 else APP_TITLE,)
    top = max(0, min(h-len(name), round(h*.72)-len(name)//2))
    mask = _eclipse_mask(w, top)
    radius = min(top*.38, w*.11)
    cy = (top-1)*.5
    out = []
    for y in range(h):
        row = Text(no_wrap=True, overflow="crop")
        out.append(row)
        if top <= y < top+len(name):
            letters = name[y-top]
            row.append(" "*max(0, (w-len(letters))//2))
            for i, ch in enumerate(letters):
                k = max(0., 1-abs(i/len(letters) - (t-.5)*.65)*5)
                row.append(ch, style="bold " + theme.blend(p["lav"], p["text"], k))
            continue
        for x in range(w):
            dx, dy = (x-(w-1)/2)*.5, y-cy
            d = math.hypot(dx, dy)
            noise = _hash(x, y)
            ch, color = " ", p["panel"]
            if y < len(mask) and mask[y][x] != " ":
                ch = mask[y][x]
                color = p["cyan" if dx < 0 else "lav"]
                if abs(x/w-(t-.15)*.5) < .06:
                    color = p["text"]
            elif d > radius+1 and noise % 31 == 0:
                ch = "✦" if noise % 13 == 0 else "·"
                color = p["muted"] if math.sin(t*2+noise) > .68 else p["faint"]
            row.append(ch, style=color if ch != " " else None)
    return out


class LaunchArt(Widget):
    """Stable text placement, one off-thread render at a time, no frame queue."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.canvas = lightfield.KittyCanvas()
        self._frame_job = None
        self._frame_lines = []
        self._frame_size = None
        self._epoch = None

    def on_mount(self):
        self._rose = PERSONA.current.key == "zero_two"
        self._signature = theme.shell_pal(self.app)["signature"]
        self.call_after_refresh(self._start_intro)

    def on_resize(self):
        self.call_after_refresh(self._start_intro)

    def _start_intro(self):
        if self.is_mounted and (self._frame_job is None or self._frame_job.done()):
            self._frame_job = asyncio.create_task(self._play_intro())

    def _encode(self, scene, size, pixels, t):
        from .horizon import Horizon
        if scene is None:
            scene = Horizon(pixels, self._rose, self._signature)
        return scene, self.canvas.upload(scene.frame(t), *size, rgb=True,
                                         update=self.canvas.sent and self._frame_size == size)

    async def _play_intro(self):
        scene = None
        scene_size = None
        pixels = None
        deadline = 0.
        while self.is_mounted:
            w, h = size = self.size
            if not w or not h:
                return
            paused = _FROZEN or self.app.motion_paused
            if self.screen is not self.app.screen or (paused and size == self._frame_size):
                if _FROZEN:
                    return
                await asyncio.sleep(.08)
                continue
            start = time.monotonic()
            native = self.canvas.available(self.app) and w >= 30 and h >= 6
            target = max(start, deadline) if native else start
            t = 2.1 if paused else target - (self._epoch or target)
            if native:
                if scene_size != size:
                    scene_size = size
                    cw, ch = lightfield._cell_size()
                    scale = min(1., 1000/(w*cw), 464/(h*ch))
                    pixels = (max(1, round(w*cw*scale)), max(1, round(h*ch*scale)))
                    scene = None
                try:
                    scene, data = await asyncio.to_thread(self._encode, scene, size, pixels, t)
                    if not self.is_mounted or self.size != size or self.screen is not self.app.screen:
                        continue
                    # Deliver at a regular interval even if the compressor
                    # finishes early. Do not catch up after a slow frame.
                    if self.canvas.sent:
                        delay = deadline - time.monotonic()
                        if delay > 0:
                            await asyncio.sleep(delay)
                        if self.size != size or self.screen is not self.app.screen:
                            continue
                    self.app._driver.write(data)
                    deadline = time.monotonic() + 1/lightfield.PRISM_FPS
                    if not self.canvas.sent or size != self._frame_size:
                        self.canvas.sent = True
                        bg = theme.shell_pal(self.app)["bg"]
                        self._frame_lines = lightfield._place(w, h, self.canvas.image_id, bg)
                        self.refresh()
                except (ImportError, OSError, ValueError, AttributeError):
                    self.canvas.disabled = True
                    continue
            else:
                self.canvas.release(self.app)
                lines = _terminal_title(w, h, t, theme.shell_pal(self.app))
                self._frame_lines = [
                    Strip(row.render(self.app.console)).adjust_cell_length(w) for row in lines
                ]
                self.refresh()
            self._frame_size = size
            if self._epoch is None:
                self._epoch = time.monotonic()
            if _FROZEN:
                return
            if not native:
                await asyncio.sleep(max(0, .1 - (time.monotonic()-start)))

    def render_line(self, y):
        if self._frame_size != self.size or y >= len(self._frame_lines):
            # The first frame may still be importing the graphics libraries.
            # Keep a single fixed point of light at the centre of the eclipse.
            if self.size.width >= 17 and y == int(self.size.height*.348):
                p = theme.shell_pal(self.app)
                lead = (self.size.width-17)//2
                return Strip.join([Strip.blank(lead), Strip([
                    Segment("╶────── ", Style(color=p["panel"])),
                    Segment("✦", Style(color=p["cyan"])),
                    Segment(" ──────╴", Style(color=p["panel"])),
                ]), Strip.blank(self.size.width-lead-17)]).apply_style(self.rich_style)
            return Strip.blank(self.size.width, self.rich_style)
        return self._frame_lines[y].apply_style(self.rich_style)

    def on_unmount(self):
        if self._frame_job is not None:
            self._frame_job.cancel()
        self.canvas.release(self.app)


_CHECKS = {
    "done": ("mint", "●", "Ready"),
    "wait": ("muted", "○", "Waiting"),
    "run": ("cyan", "◌", "Loading"),
    "fail": ("rose", "×", "Failed"),
    "skip": ("faint", "–", "Skipped"),
}
_NAMES = {"llama.cpp": "Local service", "local api": "Local model", "parakeet asr": "Legacy speech",
          "granite asr": "Granite speech", "starlight asr": "Speech recognition",
          "gsv_lite tts": "Voice synthesis", "vad": "Speech detection",
          "microphone": "Microphone", "wake words": "Wake words", "conversation": "Direct listening"}
_SHORT = {"llama.cpp": "LLM", "local api": "LLM", "parakeet asr": "ASR", "granite asr": "ASR", "starlight asr": "ASR", "gsv_lite tts": "TTS",
          "vad": "VAD", "microphone": "Mic", "wake words": "Wake", "conversation": "Direct"}


def _summary(rows, loop_up):
    if not rows:
        return "amber", "△  Checks unavailable"
    states = [row[2] for row in rows]
    if "fail" in states:
        return "rose", "×  Service failure"
    if not loop_up:
        return "amber", "○  Waiting for voice loop"
    if any(state not in ("done", "skip") for state in states):
        return "cyan", "◌  Checking services"
    if "done" not in states:
        return "muted", "–  Checks skipped"
    if any(row[0] == "microphone" and row[2] == "skip" for row in rows):
        return "amber", "○  Voice loop online · mic paused"
    return "mint", "●  Voice loop online"


class StartupChecks(Widget):
    """Show measured status in a fixed grid. B opens detailed checks after launch."""

    rows = ()

    def render(self):
        p = theme.shell_pal(self.app)
        w = min(self.size.width, 132)
        cols = 2 if w < 64 else 3
        gap = 5 if w >= 108 else 3 if w >= 64 else 1
        width = max(1, (w-(cols-1)*gap)//cols)
        grid = Text(no_wrap=True, overflow="crop")
        for i, (name, _, state, _, percent) in enumerate(self.rows):
            if i and i % cols == 0:
                grid.append("\n\n" if self.size.height >= 5 and cols == 3 else "\n")
            elif i:
                grid.append(" "*(gap//2) + "│" + " "*(gap//2), style=p["line"])
            role, icon, caption = _CHECKS.get(state, ("muted", "?", "Unknown"))
            if state == "skip" and name == "microphone":
                caption, role = "Paused", "amber"
            if state == "run" and percent is not None:
                caption = f"{percent:.0%}"
            label = (_NAMES if width >= 29 else _SHORT).get(name, name)
            cell = Text(icon+" ", style=p[role])
            title = Text(label, style=p["text"])
            title.truncate(max(1, width-len(caption)-3), overflow="ellipsis")
            cell.append_text(title)
            cell.append(" "*max(1, width-cell.cell_len-len(caption)))
            cell.append(caption, style=p[role])
            cell.truncate(width)
            grid.append_text(cell)
        return grid


class IntroScreen(Screen):
    """A skippable four-second title sequence, independent of service latency."""

    BINDINGS = [("escape", "finish", "Skip")]

    def compose(self):
        from .boot import subtitle
        from .pages.setup import setup_done
        self._first_run = not setup_done().get("completed")
        p = theme.shell_pal(self.app)
        header = Text(p["mark"] + "  STARLIGHT ENGINE", style="bold " + p["cyan"])
        header.append("   /   ", style=p["faint"])
        header.append(PERSONA.current.label.upper(), style=p["lav"])
        hardware = subtitle().partition(" · ")[2].upper()
        if hardware:
            header.append("   /   ", style=p["faint"])
            header.append(hardware, style=p["muted"])
        keys = Text("ENTER", style="bold " + p["cyan"])
        keys.append("  Begin setup" if self._first_run else "  Open workspace", style=p["text"])
        keys.append("     ╱     ", style=p["faint"])
        keys.append("ESC", style="bold " + p["lav"])
        keys.append("  Skip intro", style=p["muted"])
        with Vertical(id="intro-stack"):
            yield Static(header, id="intro-eyebrow")
            yield LaunchArt(id="intro-core")
            yield Static(self._status("muted", "Reading service status…"), id="intro-status")
            yield StartupChecks(id="intro-boot")
            yield Static(keys, id="intro-keys")

    def _status(self, role, caption):
        p = theme.shell_pal(self.app)
        line = Text("━━  ", style=p["brand"])
        line.append(caption, style="bold " + p[role])
        line.append("  ━━", style=p["cyan"])
        return line

    def on_mount(self) -> None:
        self._done = False
        self._boot_pending = False
        if _FROZEN:
            self._apply_boot(*boot_snapshot())
            return
        self._refresh_boot()
        self.set_interval(1.0, self._refresh_boot)
        self.set_timer(4.0, self._finish)

    def _refresh_boot(self):
        if not self._boot_pending and not self._done:
            self._boot_pending = True
            self._load_boot()

    @work(thread=True, exclusive=True, group="intro-boot")
    def _load_boot(self):
        try:
            rows, up, loop_up = boot_snapshot()
        except Exception:
            rows, up, loop_up = [], "", False
        call_ui(self.app, self._apply_boot, rows, up, loop_up)

    def _apply_boot(self, rows, up: str, loop_up: bool = False):
        self._boot_pending = False
        if self._done:
            return
        grid = self.query_one(StartupChecks)
        grid.rows = rows
        grid.refresh()
        self.query_one("#intro-status", Static).update(self._status(*_summary(rows, loop_up)))

    def on_key(self, event):
        if event.key in ("enter", "tab", "space") or len(event.key) == 1:
            event.stop()
            event.prevent_default()
            self._finish()

    def on_click(self, event):
        if event.button == 1:
            event.stop()
            self._finish()

    def action_finish(self):
        self._finish()

    def on_unmount(self):
        self._done = True

    def _finish(self):
        if self._done:
            return
        if self.app.screen is not self:
            self.set_timer(.15, self._finish)
            return
        self._done = True
        self.app.pop_screen()
        self.app.call_after_refresh(self.app._restore_workspace_layout)
        self.app.call_after_refresh(self.app.maybe_first_run_setup)
