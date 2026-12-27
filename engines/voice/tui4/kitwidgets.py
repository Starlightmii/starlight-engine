"""Kit widget ports (New Updates starlight_ui, 2026-10-19) for tui4 pages.

Faithful ports of the design kit's widget catalogue with one change:
`pal(app)` derives every colour from the app's *active* Textual theme
(starlight-night/dawn/nord/rose-dawn/…), so theme swaps recolour these
widgets too — kit §3 "custom widgets never hard-code hex".

Widgets: Orb, OrbCaption, StatTile, KV, PipelineStrip, ServiceRail,
LevelMeter, VramBar, Scope, Constellation, Stepper, Nudge,
TurnWaterfall, Wordmark, BootList.

 STATES/STATUS/STAGES use the kit semantics (one colour = one meaning):
 ● ok   ▲ warn   ✕ down   ○ standby. UPDATED 2026-10-19 evening: HEARING
 YOU / RECORDING now map to cyan ◉ (mid-utterance is still "listening"),
 TRANSCRIBING to lav ◌ (the ASR→thinking handoff), SAY '<WAKE>' to amber
 ◎ (the waking nudge) — matches the orb-state table.
"""
from __future__ import annotations

import math
import time
from functools import lru_cache, partial
import random

from rich.table import Table
from rich.text import Text
from textual.containers import Vertical
from textual.css.query import NoMatches
from textual.reactive import reactive
from textual.widgets import Input, Select as TextualSelect
from textual.widget import Widget

from . import lightfield, theme, widgets
from .spectrum import SpectrumPanel as SpectrumPanel  # compatibility for existing kit imports

EIGHTHS = " ▏▎▍▌▋▊▉█"
BRAILLE = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))


def card(title: str = "", subtitle: str = "", **kw) -> Vertical:
    """Kit card frame — a bordered panel with a title and a subtitle."""
    v = Vertical(classes=("card " + kw.pop("classes", "")).strip(), **kw)
    v.border_title, v.border_subtitle = title, subtitle
    return v


def call_ui(app, callback, *args, **kwargs) -> None:
    """Call back on the UI thread — safely.

    A worker that finishes while the app is shutting down used to raise
    inside Textual's `call_from_thread` (the loop is already closed), and
    the exception surfaced as the APP's own exception: the harness
    re-raised it at the app's exit, nowhere near the cause — a gate that
    failed at the wrong line, for the wrong reason, once every few runs.
    """
    try:
        app.call_from_thread(callback, *args, **kwargs)
    except Exception:
        pass


def themed_pages(app) -> list:
    """The mounted pages, in tab order (the theme repaint walks them)."""
    out = []
    home = getattr(app, "screen_stack", [None])[0]
    if home is None:
        return out
    for pid in getattr(app, "PAGES", ()):
        try:
            out.append(home.query_one(f"#page-{pid}"))
        except Exception:
            continue
    return out


def pal(app) -> dict:
    return theme.shell_pal(app)


# Voice-loop state -> (label, palette key, glyph). One colour per state.
STATES = {
    "idle": ("idle", "muted", "○"),
    "offline": ("offline", "muted", "○"),
    "wake": ("waking", "amber", "◎"),
    "listening": ("listening", "cyan", "◉"),
    "hearing": ("hearing you", "cyan", "◉"),
    "recording": ("recording", "cyan", "◉"),
    "thinking": ("thinking", "lav", "◌"),
    "transcribing": ("transcribing", "lav", "◌"),
    "speaking": ("speaking", "pink", "◍"),
    "error": ("error", "rose", "✕"),
}

STATUS = {  # service / check status -> (glyph, palette key)
    "ok": ("●", "mint"),
    "warn": ("▲", "amber"),
    "down": ("✕", "rose"),
    "standby": ("○", "faint"),
}

STAGES = {"asr": "cyan", "llm": "lav", "tts": "pink", "audio": "mint"}


def fmt_ms(ms: float | None) -> str:
    if ms is None:
        return "—"
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.1f} s"


def latency_key(ms: float | None, good: float = 1500, ok: float = 3000) -> str:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return "muted"
    return "mint" if ms <= good else "amber" if ms <= ok else "rose"


def level_key(frac: float) -> str:
    return "mint" if frac < .70 else "amber" if frac < .88 else "rose"


def hbar(frac: float, width: int, color: str, empty: str,
         empty_char: str = "─") -> Text:
    """Sub-cell precise horizontal bar using eighth blocks (kit §3)."""
    frac = max(0.0, min(1.0, frac))
    total = frac * width
    full = int(total)
    rem = int((total - full) * 8)
    t = Text(no_wrap=True)
    t.append("█" * full, style=color)
    used = full
    if full < width and rem:
        t.append(EIGHTHS[rem], style=color)
        used += 1
    if used < width:
        t.append(empty_char * (width - used), style=empty)
    return t


def tbar(frac: float, width: int, color: str, empty: str) -> Text:
    """Thin trait bar (kit screens.py:52). Full blocks merge into a blob
    when stacked on consecutive rows, hence the heavier `━` / `─` pair."""
    n = int(round(max(0.0, min(1.0, frac)) * width))
    t = Text(no_wrap=True)
    t.append("━" * n, style=color)
    t.append("─" * (width - n), style=empty)
    return t


def spread(left: Text, right: Text, w: int) -> Text:
    """Left/right text on one row (kit screens.py:61)."""
    out = left.copy()
    out.append(" " * max(1, w - left.cell_len - right.cell_len))
    out.append_text(right)
    return out


def keys_row(p: dict, pairs: list[tuple[str, str]]) -> Text:
    """A row of key chips (kit screens.py:41)."""
    t = Text(no_wrap=True)
    for i, (k, d) in enumerate(pairs):
        if i:
            t.append("   ")
        t.append_text(key_hint(k, d, p))
    return t


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


def centre(t: Text, w: int) -> Text:
    out = Text(" " * max(0, (w - t.cell_len) // 2))
    out.append_text(t)
    return out


class Wordmark(Widget):
    """The kit wordmark: a ✦ flourish, the tracked name, one subtitle."""

    DEFAULT_CSS = "Wordmark { height: auto; width: 100%; }"

    def __init__(self, sub: str = "", small: bool = False, **kw) -> None:
        super().__init__(**kw)
        self.sub, self.small = sub, small

    def render(self) -> Text:
        p = pal(self.app)
        w = max(20, self.size.width or 60)
        t = Text(no_wrap=True)
        if not self.small:
            d = Text()
            d.append("·      ", style=p["faint"])
            d.append("✦", style=f"bold {p['lav']}")
            d.append("      ·", style=p["faint"])
            t.append_text(centre(d, w))
            t.append("\n")
        brand = "starlight"
        reveal = getattr(self,"reveal",len(brand))
        if reveal >= len(brand):
            letters=Text(" ".join(brand),style=f"bold {p['lav']}")
        else:
            letters = Text()
            for i,ch in enumerate(brand):
                if i:
                    letters.append(" ")
                letters.append(ch if i < reveal else "·",
                               style=f"bold {p['lav']}" if i < reveal else p["faint"])
        t.append_text(centre(letters,w))
        t.append("\n")
        t.append_text(centre(Text(self.sub, style=p["muted"]), w))
        return t


class BootList(Widget):
    """The kit boot list: each service as it comes up, then the ready bar.

    rows: (name, detail, state, secs, prog) — the kit's own order and
    vocabulary (done | run | wait | fail | skip). `prog` is a 0..1
    fraction or None: a `run` row without an honestly measurable
    fraction shows no bar rather than inventing a number. `keys` is the
    footer chip list — the kit's splash ends with esc and the boot log.
    """

    DEFAULT_CSS = "BootList { height: auto; }"
    G = {"done": ("✓", "mint"), "run": ("◌", "lav"),
         "wait": ("·", "faint"), "fail": ("✕", "rose"),
         "skip": ("○", "muted")}

    def __init__(self, rows=None, elapsed: str = "", keys=None, **kw) -> None:
        super().__init__(**kw)
        self.rows = rows or []
        self.elapsed = elapsed
        self.keys = (keys if keys is not None
                     else [("esc", "skip — start with what's ready")])

    def set_rows(self, rows, elapsed: str | None = None) -> None:
        self.rows = rows or []
        if elapsed is not None:
            self.elapsed = elapsed
        # auto height: a refresh alone keeps the height measured for the
        # empty list (4 lines) and the extra rows are clipped away
        self.refresh(layout=True)

    def render(self) -> Text:
        p = pal(self.app)
        w = max(40, self.size.width or 64)
        room = w - 4 - 16 - 8
        t = Text(no_wrap=True, overflow="ellipsis")
        for name, detail, state, secs, prog in self.rows:
            g, k = self.G.get(state, self.G["wait"])
            dim = state == "wait"
            t.append(f" {g}  ", style=f"bold {p[k]}")
            t.append(f"{name:<16}",
                     style=p["muted"] if dim else
                     (f"bold {p['text']}" if state == "run" else p["text"]))
            t.append(f"{_clip(str(detail), room):<{room}}",
                     style=p["faint"] if dim else p["muted"])
            t.append(f"{str(secs):>8}\n", style=p["faint"])
            if state == "run" and prog is not None:
                t.append(" " * 20)
                t.append_text(hbar(prog, room, p["lav"], p["line"]))
                t.append(f"{prog:>8.0%}\n", style=p["lav"])
        done = sum(1 for r in self.rows if r[2] == "done")
        t.append("\n")
        frac = done / len(self.rows) if self.rows else 0.0
        # the kit reserves 22 cells for the readout; a longer honest
        # label ("up 12h54m") takes the cells from the bar instead of
        # clipping the sentence off the frame's edge
        right = f"  {done} of {len(self.rows)} ready · {self.elapsed}"
        right = right.rjust(max(22, len(right)))
        t.append_text(hbar(frac, max(1, w - len(right)), p["mint"],
                           p["line"], "━"))
        t.append(right, style=p["muted"])
        t.append("\n\n")
        t.append_text(centre(self._keys_row(p), w))
        return t

    def _keys_row(self, p: dict) -> Text:
        t = Text()
        for i, (k, d) in enumerate(self.keys):
            if i:
                t.append("   ")
            t.append_text(key_hint(k, d, p))
        return t


# ============================================================ Orb (hero)
class Orb(Widget):
    """Braille ring that breathes with mic level and takes the state colour."""

    DEFAULT_CSS = "Orb { width: 1fr; height: 1fr; min-height: 8; }"
    state: reactive[str] = reactive("listening")
    level: reactive[float] = reactive(0.35)

    def __init__(self, animate: bool = True, fps: int = 12, **kw) -> None:
        super().__init__(**kw)
        self._animate, self._fps, self._t = animate, fps, 0.0

    def on_mount(self) -> None:
        if self._animate:
            self.set_interval(1 / self._fps, self._tick)

    def _tick(self) -> None:
        if (not self.display or self.app.screen is not self.screen
                or any(not parent.display for parent in self.ancestors)):
            return
        if getattr(self.app, "motion_paused", False) or self.state == "offline":
            return
        self._t += 1 / self._fps
        self.refresh()

    def _dot(self, r: float, th: float, dx: float, dy: float,
             seed: int, outer: bool = False) -> float:
        """The dot test for one braille dot: 0 = empty, else the weight.

        The kit splits the orb's SHAPE out of its colour — a subclass
        overrides this to draw a different shape per state (StateOrb).

        `seed` is the kit's interior-speckle seed (col·928371 + row·12377
        …, mod 23); `outer` is the kit's sparse-rim flag (col·7919 +
        row·104729 …, mod 53). The kit uses TWO different hashes — one
        hash would cluster the rim dots and shrink the sphere.
        """
        return self._frame_dot()(r, th, dx, dy, seed, outer)

    def _frame_dot(self):
        return partial(self._plain_dot, self._t, self.level)

    @staticmethod
    def _plain_dot(t, lvl, r, th, dx, dy, seed, outer=False):
        ring = (0.80 + 0.07 * lvl * math.sin(6 * th + 3.2 * t)
                + 0.025 * math.sin(3 * th - 1.7 * t))
        if abs(r - ring) < 0.035 + 0.035 * lvl:
            return 1.0
        if (abs(r - 0.58 - 0.03 * math.sin(2 * t + 2 * th)) < 0.02
                and int((th + math.pi) * 22) % 2 == 0):
            return 0.55
        if r < 0.42 and (seed + int(t * 5)) % 23 < 2 + int(lvl * 5):
            return 0.35 + 0.45 * (1 - r / 0.42)
        if 0.88 < r < 1.0 and outer:
            return 0.4
        return 0.0

    @staticmethod
    @lru_cache(maxsize=4)
    def _geometry(w, h):
        """Compute the fixed Braille coordinates once per terminal size."""
        radius = min(w, h * 2) * .95
        rows = []
        for row in range(h):
            cells = []
            for col in range(w):
                dots = []
                for sy in range(4):
                    for sx in range(2):
                        dx = (col * 2 + sx + .5 - w) / radius
                        dy = (row * 4 + sy + .5 - h * 2) / radius
                        r = math.hypot(dx, dy)
                        if r <= 1.02:
                            seed = col*928371 + row*12377 + sx*31 + sy*7
                            outer = (col*7919 + row*104729 + sx*13 + sy*17) % 53 == 0
                            dots.append((BRAILLE[sy][sx], r, math.atan2(dy, dx),
                                         dx, dy, seed, outer))
                cells.append(dots)
            rows.append(cells)
        return rows

    @staticmethod
    @lru_cache(maxsize=16)
    def _tones(edge, color, surface, luminous):
        return tuple(tuple(theme.blend(theme.blend(edge, color, i/16 if luminous else 0),
                                      surface, j/8) for j in range(9)) for i in range(9))

    def render(self) -> Text:
        p = pal(self.app)
        w, h = max(self.size.width, 1), max(self.size.height, 1)
        state = self.state
        color = p[STATES.get(state, STATES["idle"])[1]]
        luminous = state in ("thinking", "speaking", "listening", "wake")
        edge = p["cyan"] if state == "thinking" else p["lav"]
        dot = self._frame_dot()
        # Quantize the glow so the terminal can reuse styles between frames.
        tones = self._tones(edge, color, p["surface"], luminous)
        out = Text(no_wrap=True, overflow="crop")
        for row, cells in enumerate(self._geometry(w, h)):
            tint = tones[round(8*row/max(1, h-1))]
            run = []
            run_style = None
            for col, dots in enumerate(cells):
                bits, weight = 0, 0.0
                for mask, r, th, dx, dy, seed, outer in dots:
                    intensity = dot(r, th, dx, dy, seed, outer)
                    if intensity:
                        bits |= mask
                        weight = max(weight, intensity)
                if luminous and col == w//2 and row == h//2 and h >= 9:
                    char, style = "✦", "bold " + p["text"]
                elif bits:
                    char, style = chr(0x2800 + bits), tint[min(8, round(weight*8))]
                else:
                    char, style = " ", None
                # Merge adjacent cells with identical styles to reduce Rich
                # rendering overhead without changing visible content.
                if run and style != run_style:
                    out.append("".join(run), style=run_style)
                    run.clear()
                run.append(char)
                run_style = style
            if run:
                out.append("".join(run), style=run_style)
            if row < h-1:
                out.append("\n")
        return out


ORB_NOTES = {
    "idle": "dotted ring, slow breath · nothing going on",
    "wake": "echo rings pulse out · heard the wake word",
    "listening": "ring ripples with your voice",
    "thinking": "three sparks orbit · waiting on the llm",
    "speaking": "spokes move with her voice",
    "error": "broken ring with an × · something is down",
}


class StateOrb(Orb):
    """The orb whose SHAPE says the state (kit screens4.py).

    Six states, six silhouettes: a dotted ring at rest, echo rings when
    she hears the wake word, a mic ripple while you talk, three orbiting
    sparks while she thinks, spokes while she speaks and a broken ring with
    an × when something is down.
    """

    def __init__(self, state: str = "listening", level: float = 0.5,
                 t0: float = 0.0, animate: bool = False, **kw) -> None:
        if kw.get("id") in ("orb", "compact-orb"):
            kw.setdefault("fps", lightfield.PRISM_FPS)
        super().__init__(animate=animate, **kw)
        self._last_tick = None
        self._classic_cost_ms = 0.
        self._classic_slow = False
        self._speed = .38
        self.set_reactive(Orb.state, state)
        self.set_reactive(Orb.level, level)
        self._t = t0
        self.signal = lightfield.Reading()
        self._canvas = lightfield.KittyCanvas()
        self._motion = lightfield.Motion()

    # Each line of a frame shares one raster, even if Textual requests
    # lines out of order. Other screens keep their original small rings.
    _frame_key = None
    _frame_rows = ()
    _envelope = 0.
    _rose = False

    def _mode(self):
        if self.id not in ("orb", "compact-orb"):
            return "classic"
        return getattr(self.app, "voice_shader", "classic")

    def on_unmount(self):
        self._canvas.release(self.app)

    def set_signal(self, reading):
        if self.signal != reading:
            self.signal = reading
            self.refresh()

    def _weights(self):
        if not self._animate:
            return ()
        return self._motion.sample(lightfield.posture(self.state, self.signal),
                                   time.monotonic(), getattr(self.app, "motion_paused", False))

    def _advance(self, now):
        # A shared phase integrates velocity. Switching from quiet listening
        # to speech must never multiply the entire elapsed session time.
        dt = 1 / self._fps if self._last_tick is None else min(.085, max(0., now-self._last_tick))
        self._last_tick = now
        posture = lightfield.posture(self.state, self.signal)
        rate = {"listen": .48, "read": .84, "tool": 1.24, "wait": .72}.get(posture, 1.)
        self._speed += (rate-self._speed) * (1-math.exp(-dt/.17))
        self._t += dt*self._speed
        target = self.signal.levels[-1] if self.signal.levels else 0.
        response = .074 if target > self._envelope else .19
        self._envelope += (target-self._envelope) * (1-math.exp(-dt/response))

    def _tick(self):
        if (not self.display or self.app.screen is not self.screen
                or getattr(self.app, "motion_paused", False)
                or any(not parent.display for parent in self.ancestors)):
            self._last_tick = None
            return
        mode = self._mode()
        # Offline/error art is static in all renderers. Idle is static
        # in the native shaders but retains the classic breathing ring.
        if self.state in ("offline", "error") or (mode in ("prism", "live") and self.state == "idle"):
            self._envelope = 0.
            self._last_tick = None
            return
        now = time.monotonic()
        w, h = self.size
        canvas = self._canvas
        art_height = max(1, h-1) if mode == "prism" else h
        native = (mode in ("prism", "live") and canvas.sent and not canvas.disabled
                  and canvas.geometry == (w, art_height))
        # Classic used to cap every dashboard to 15 updates/s. Use the
        # original conservative cap only when rendering is expensive.
        # Hysteresis prevents rapid switching at the budget boundary.
        if (mode == "classic" and self._classic_slow and self._last_tick is not None
                and now-self._last_tick < .055):
            return
        self._advance(now)
        if canvas.sent and canvas.congested(self.app):
            return
        if native:
            # Textual already placed the image. A tick updates just its
            # pixels, without relaying out the caption, panels or composer.
            p = pal(self.app)
            if mode == "prism":
                frame = lightfield.PrismFrame(self.state, self.signal, self._t,
                                              self._envelope, self._rose, lightfield.spectrum(p),
                                              p["signature"], self._weights())
            else:
                frame = lightfield.ring_strokes(p, self._t, self.state, self.signal,
                                                self._envelope, self._rose, self._weights())
            if canvas.render(self.app, w, art_height, frame, p["surface"]):
                return
        self.refresh()

    def _lines(self):
        level = self._envelope if self._animate else (self.signal.levels or (0.,))[-1]
        w, h = self.size
        key = (w, h, self._t, self.state, level, self.signal, self.app.theme, self._rose, self._mode())
        if key != self._frame_key:
            self._frame_rows = lightfield.frame(
                max(w, 1), max(h, 1), self._t, self.state, level, pal(self.app),
                self.signal, self._rose, self._canvas, self.app, self._mode(), self._weights())
            self._frame_key = key
        return self._frame_rows

    def render_line(self, y):
        if self._mode() not in ("prism", "live"):
            return super().render_line(y)
        return self._lines()[y]

    def render(self):
        if self._mode() not in ("prism", "live"):
            start = time.perf_counter()
            result = super().render()
            self._observe_classic_cost((time.perf_counter()-start)*1000)
            return result
        out = Text(no_wrap=True, overflow="crop")
        for index, row in enumerate(self._lines()):
            if index:
                out.append("\n")
            for segment in row:
                out.append(segment.text, style=segment.style)
        return out

    def _observe_classic_cost(self, elapsed_ms):
        # Keep frame timing on the UI thread. No extra probes, allocation
        # or I/O. Budget roughly half of a 33 ms interval for the orb so
        # Textual can paint the rest of the page and process input.
        self._classic_cost_ms += .25*(elapsed_ms-self._classic_cost_ms)
        if elapsed_ms >= 32 or self._classic_cost_ms >= 16:
            self._classic_slow = True
        elif self._classic_cost_ms <= 10:
            self._classic_slow = False

    def _dot(self, r: float, th: float, dx: float, dy: float,
             seed: int, outer: bool = False) -> float:
        return self._frame_dot()(r, th, dx, dy, seed, outer)

    def _frame_dot(self):
        # Snapshot reactive values exactly once per rendered frame instead
        # of re-reading Textual descriptors for every Braille sub-pixel.
        return partial(self._state_dot, self.state, self._t, self.level,
                       self.signal.task_phase)

    @staticmethod
    def _state_dot(st, t, lvl, task_phase, r, th, dx, dy, seed, outer=False):
        if st == "offline":
            return .52 if abs(r-.78) < .025 and int((th+math.pi)*8) % 2 == 0 else 0.
        if st == "idle":                       # dotted ring, slow breath
            ring = 0.78 + 0.012 * math.sin(0.8 * t)
            return (0.5 if abs(r - ring) < 0.03
                    and int((th + math.pi) * 16) % 2 == 0 else 0.0)
        if st == "wake":                       # solid ring + echo rings
            if abs(r - 0.66) < 0.045:
                return 1.0
            ph = (t * 0.9) % 1.0
            for k, base in enumerate((0.78, 0.9)):
                rr = base + 0.06 * ph
                if rr < 1.0 and abs(r - rr) < 0.02:
                    return 0.75 - 0.3 * k - 0.3 * ph
            return 0.9 - r * 2 if r < 0.16 and seed % 5 < 3 else 0.0
        if st == "listening":                  # ring ripples with the mic
            ring = (0.80 + 0.07 * lvl * math.sin(6 * th + 3.2 * t)
                    + 0.025 * math.sin(3 * th - 1.7 * t))
            if abs(r - ring) < 0.035 + 0.035 * lvl:
                return 1.0
            if (abs(r - 0.58 - 0.03 * math.sin(2 * t + 2 * th)) < 0.02
                    and int((th + math.pi) * 22) % 2 == 0):
                return 0.55
            if .25 < r < .48:
                inner = .365 + .065 * math.sin(3*th - 1.7*t)
                if abs(r - inner) < .023 and (th + t*.6) % math.pi < 2.15:
                    return .64
            if abs(r - .94) < .019 and (th - t*.22) % (math.pi/2) < .8:
                return .44
            # the kit's sparse rim — without it the sphere shrinks and
            # stops filling the card the way the kit's dash orb does
            if 0.88 < r < 1.0 and outer:
                return 0.4
            return 0.0
        if st == "thinking" and task_phase == "tool":
            if abs(r-.78) < .045 and (th-1.7*t) % (math.pi/2) < .94:
                return 1.
            if abs(r-.54) < .035 and (th+1.3*t) % (math.pi/2) < .80:
                return .64
            return 0.
        if st == "thinking":                   # three sparks orbit
            if abs(r - 0.78) < 0.05:
                best = 0.0
                for k in range(3):
                    a = 1.6 * t + k * 2 * math.pi / 3
                    d = (th - a + math.pi) % (2 * math.pi) - math.pi
                    if -1.1 < d <= 0:
                        best = max(best, 1.0 + d / 1.1 * 0.85)
                if best:
                    return best
                if abs(r - 0.78) < 0.02:
                    return 0.22
            if (abs(r - 0.5) < 0.02
                    and (th + 1.1 * t) % (math.pi / 3) < 0.5):
                return 0.5
            return 0.0
        if st == "speaking":                   # spokes move with her voice
            n = 40
            pos = (th + math.pi) / (2 * math.pi) * n
            k, f = int(pos), pos - int(pos)
            amp = (0.06 + 0.24 * lvl
                   * (0.35 + 0.65 * abs(math.sin(k * 1.9 + t * 5)
                                         * math.sin(k * 0.7 - t * 2))))
            if 0.62 < r < 0.62 + amp and 0.25 < f < 0.75:
                return 1.0 - 0.5 * (r - 0.62) / amp
            if abs(r - 0.58) < 0.025:
                return 0.7
            return 0.4 if r < 0.3 and seed % 29 < 2 else 0.0
        if st == "error":                      # broken ring with an ×
            jit = 0.015 * math.sin(th * 13)
            if abs(r - 0.78 - jit) < 0.035 and math.sin(5 * th + 0.8) < 0.45:
                return 0.9
            return (0.95 if r < 0.26 and abs(abs(dx) - abs(dy)) < 0.045
                    else 0.0)
        return 0.0

class OrbCaption(Widget):
    DEFAULT_CSS = "OrbCaption { height: auto; }"

    def __init__(self, state: str, persona: str, hint: str, you: str,
                 her: str, **kw) -> None:
        super().__init__(**kw)
        self.state, self.persona, self.hint = state, persona, hint
        self.you, self.her = you, her
        self.label: str | None = None   # override for the pill word

    def set(self, state: str, label: str | None = None,
            persona: str | None = None, hint: str | None = None,
            you: str | None = None, her: str | None = None) -> None:
        self.state = state
        if label is not None:
            self.label = label
        if persona is not None:
            self.persona = persona
        if hint is not None:
            self.hint = hint
        if you is not None:
            self.you = you
        if her is not None:
            self.her = her
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        label, key, glyph = STATES.get(self.state, STATES["idle"])
        if self.label:
            label = self.label
        c = p[key]
        t = Text(justify="center", no_wrap=True, overflow="ellipsis")
        if self.id == "orb-cap" and getattr(self.app, "voice_shader", "") in ("prism", "live"):
            t.append(" ".join(self.hint.split()), style=p["text"])
            return t
        t.append(f" {glyph} {label.upper()} ", style=f"bold {p['bg']} on {c}")
        t.append("\n" + " ".join(self.hint.split()), style=p["muted"])
        return t


# ============================================================ data widgets
class StatTile(Widget):
    DEFAULT_CSS = "StatTile { height: 5; width: 1fr; }"

    def __init__(self, label: str, value: str, unit: str = "", sub: str = "",
                 tone: str | None = None, **kw) -> None:
        super().__init__(classes="tile", **kw)
        self.label, self.value, self.unit = label, value, unit
        self.sub, self.tone = sub, tone

    def set(self, value: str, unit: str = "", sub: str | None = None,
            tone: str | None | bool = False) -> None:
        self.value, self.unit = value, unit
        if sub is not None:
            self.sub = sub
        if tone is not False:
            self.tone = tone
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append(self.label.upper() + "\n", style=f"bold {p['muted']}")
        t.append(self.value, style=f"bold {p[self.tone] if self.tone else p['text']}")
        if self.unit:
            t.append(f" {self.unit}", style=p["muted"])
        if self.sub:
            t.append("\n" + self.sub, style=p["faint"])
        return t


class KV(Widget):
    """Two-column key/value grid with muted keys (kit §4)."""

    DEFAULT_CSS = "KV { height: auto; }"

    def __init__(self, rows: list, key_width: int = 10, **kw) -> None:
        super().__init__(**kw)
        self.rows, self.key_width = rows, key_width

    def set_rows(self, rows) -> None:
        self.rows = rows
        self.refresh(layout=True)

    def render(self) -> Table:
        p = pal(self.app)
        g = Table.grid(padding=(0, 1))
        g.add_column(width=self.key_width, style=p["muted"], no_wrap=True)
        g.add_column(ratio=1)
        for k, v in self.rows:
            g.add_row(k, v if isinstance(v, Text) else Text(str(v), style=p["text"]))
        return g


class PipelineStrip(Widget):
    """mic ─ wake ─ vad ─ asr ─ llm ─ tts ─ speak, with the live stage lit."""

    DEFAULT_CSS = "PipelineStrip { height: 1; }"
    STEPS = [("mic", "cyan"), ("wake", "amber"), ("vad", "cyan"),
             ("asr", "cyan"), ("llm", "lav"), ("tts", "pink"), ("speak", "pink")]
    active: reactive[int] = reactive(-1)
    direct_listen: reactive[bool] = reactive(False)

    def __init__(self, active: int = -1, **kw) -> None:
        super().__init__(**kw)
        self.set_reactive(PipelineStrip.active, active)

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="ellipsis")
        for i, (name, key) in enumerate(self.STEPS):
            if self.direct_listen and name == "wake":
                continue
            if i:
                t.append(" ─── " if self.size.width >= 66 else " › ", style=p["mint"] if i <= self.active else p["muted"])
            if i < self.active:
                t.append(f"● {name}", style=p["mint"])
            elif i == self.active:
                t.append(f" ◉ {name} ", style=f"bold {p['bg']} on {p[key]}")
            else:
                t.append(f"○ {name}", style=p["faint"])
        return t


class ServiceRail(Widget):
    """One quiet line of services. Only non-ok ones get colour + a word."""

    DEFAULT_CSS = "ServiceRail { height: 1; }"

    def __init__(self, services: list, **kw) -> None:
        super().__init__(**kw)
        self.services = services

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="crop")
        ok = sum(1 for _, _, s in self.services if s == "ok")
        t.append(f"services {ok}/{len(self.services)}  ", style=f"bold {p['muted']}")
        for name, port, status in self.services:
            glyph, key = STATUS[status]
            if status == "ok":
                t.append(f"{glyph} ", style=theme.blend(p["mint"], p["bg"], 0.7))
                t.append(f"{name}  ", style=p["faint"])
            else:
                t.append(f"{glyph} {name} {port} {status}  ", style=f"bold {p[key]}")
        return t


class LevelMeter(Widget):
    """Gradient fill meter with peak-hold tick, on/off threshold markers."""

    DEFAULT_CSS = "LevelMeter { height: 2; }"

    def __init__(self, label: str, level: float, peak: float,
                 on: float | None = None, off: float | None = None,
                 **kw) -> None:
        super().__init__(**kw)
        self.label, self.level, self.peak = label, level, peak
        self.on, self.off = on, off
        self.readout = None

    def set_level(self, level: float, peak: float, on: float | None = False,
                  off: float | None = False, *, readout: str | None = None) -> None:
        self.level, self.peak = level, peak
        self.readout = readout
        if on is not False:
            self.on = on
        if off is not False:
            self.off = off
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        lab = f"{self.label:<6}"
        value = self.readout if self.readout is not None else f"{self.level:5.2f}"
        value_width = 9 if self.readout is not None else 5
        bw = max(2, (self.size.width or 20) - len(lab) - value_width - 1)
        t = Text(lab, style=p["muted"], no_wrap=True)
        peak_i = min(bw - 1, int(self.peak * bw)) if self.peak > 0 else -1
        for i in range(bw):
            f = (i + 0.5) / bw
            c = p[level_key(f)]
            if f <= self.level:
                t.append("▆", style=c)
            elif i == peak_i:
                t.append("▆", style=theme.blend(c, p["surface"], 0.45))
            else:
                t.append("▁", style=p["line"])
        t.append(f" {value:>{value_width}}", style=f"bold {p['text']}")
        t.append("\n" + " " * len(lab))
        marks = ([" "] * bw, [p["faint"]] * bw)
        if self.off is not None:
            i = min(bw - 1, int(self.off * bw))
            marks[0][i], marks[1][i] = "△", p["muted"]
        if self.on is not None:
            i = min(bw - 1, int(self.on * bw))
            marks[0][i], marks[1][i] = "▲", p["cyan"]
        for m, s in zip(*marks):
            t.append(m, style=s)
        if self.on is not None:
            t.append(f" {self.on:.2f}", style=p["muted"])
        return t


class VramBar(Widget):
    """Stacked VRAM usage by process + legend ('who is using my 6 GB?')."""

    DEFAULT_CSS = "VramBar { height: 3; }"

    def __init__(self, parts: list, total_mib: int, **kw) -> None:
        super().__init__(**kw)
        self.parts, self.total = parts, total_mib

    def render(self) -> Text:
        p = pal(self.app)
        w = max(10, self.size.width or 30)
        t = Text(no_wrap=True, overflow="ellipsis")
        if self.total <= 1 or not self.parts:
            t.append("VRAM telemetry unavailable", style=p["muted"])
            return t
        used = cells = 0
        for _, mib, key in self.parts:
            used += mib
            end = min(w, round(used / self.total * w))
            t.append("━" * max(0, end-cells), style=p[key])
            cells = end
        t.append("─" * (w-cells), style=p["line"])
        free = max(0, self.total - used)
        t.append("\n")
        for name, mib, key in self.parts:
            if name in ("system", "driver"):
                continue
            t.append((name.upper() + " ") if w >= 26 else name[:1].upper(), style=p[key])
            t.append(f"{mib} " if w < 30 else f"{mib}  ", style=p["text"])
        t.append(f"\n{free:,} MiB free", style=p[level_key(1-free/self.total)])
        return t


class Scope(Widget):
    """Mirrored braille waveform envelope (cava/btop style, kit §3)."""

    DEFAULT_CSS = "Scope { height: 5; }"

    def __init__(self, samples: list, key: str = "cyan", **kw) -> None:
        super().__init__(**kw)
        self.samples, self.key = samples, key

    def render(self) -> Text:
        p = pal(self.app)
        w, h = max(1, self.size.width or 10), max(1, (self.size.height or 5))
        DW, DH = w * 2, h * 4
        n = len(self.samples or [])
        cols = [abs(self.samples[min(n - 1, int(x / DW * n))]) if n else 0.0
                for x in range(DW)]
        cy = DH / 2
        grid = [[0] * w for _ in range(h)]
        amp_cell = [[0.0] * w for _ in range(h)]
        for x, a in enumerate(cols):
            half = max(0.5, a * (DH / 2 - 0.5))
            for y in range(DH):
                if abs(y + 0.5 - cy) <= half:
                    grid[y // 4][x // 2] |= BRAILLE[y % 4][x % 2]
                    amp_cell[y // 4][x // 2] = max(amp_cell[y // 4][x // 2], a)
        out = Text(no_wrap=True, overflow="crop")
        base = p[self.key]
        for r in range(h):
            for c in range(w):
                b = grid[r][c]
                if b:
                    out.append(chr(0x2800 + b), style=theme.blend(
                        base, p["surface"], 0.35 + 0.65 * min(1, amp_cell[r][c] * 1.4)))
                else:
                    out.append(" ")
            if r < h - 1:
                out.append("\n")
        return out


class Constellation(Widget):
    """Memory vault as a star map: dots coloured by region, hubs as ✦."""

    DEFAULT_CSS = "Constellation { height: 1fr; }"

    def __init__(self, regions: list, seed: int = 7, **kw) -> None:
        super().__init__(**kw)
        self.regions, self.seed = regions, seed

    def render(self) -> Text:
        p = pal(self.app)
        w, h = max(1, self.size.width or 20), max(1, self.size.height or 10)
        cells: dict = {}
        hubs: dict = {}
        k = len(self.regions)
        # The number of dots should fit the available character cells.
        # Large vaults otherwise turn a small map into a solid rectangle
        # and visiting F7 repaints thousands of invisible overlapping dots.
        density = max(12, w * h // 4)
        for i, (_, key, count) in enumerate(self.regions):
            rnd = random.Random(self.seed + i)
            ang = i / k * math.tau
            cx, cy = 0.5 + 0.30 * math.cos(ang), 0.5 + 0.30 * math.sin(ang)
            for j in range(min(count, density)):
                x = min(0.999, max(0.0, rnd.gauss(cx, 0.09)))
                y = min(0.999, max(0.0, rnd.gauss(cy, 0.11)))
                dx, dy = int(x * w * 2), int(y * h * 4)
                cell = (dy // 4, dx // 2)
                bits, _ = cells.get(cell, (0, key))
                cells[cell] = (bits | BRAILLE[dy % 4][dx % 2], key)
                if j < (1 if w * h < 520 else 3):
                    hubs[(int(rnd.gauss(cy, 0.06) * h),
                          int(rnd.gauss(cx, 0.05) * w))] = key
        out = Text(no_wrap=True, overflow="crop")
        for r in range(h):
            for c in range(w):
                if (r, c) in hubs:
                    out.append("✦", style=f"bold {p[hubs[(r, c)]]}")
                elif (r, c) in cells:
                    bits, key = cells[(r, c)]
                    out.append(chr(0x2800 + bits), style=theme.blend(
                        p[key], p["surface"], 0.55))
                else:
                    out.append(" ")
            if r < h - 1:
                out.append("\n")
        return out


class Stepper(Widget):
    """① autotune ✓ ── ② record ── ③ train ── ④ verify"""

    DEFAULT_CSS = "Stepper { height: 1; }"
    NUM = "①②③④⑤⑥⑦⑧"
    current: reactive[int] = reactive(0)

    def __init__(self, steps: list, current: int, **kw) -> None:
        super().__init__(**kw)
        self.steps = steps
        self.set_reactive(Stepper.current, current)

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True)
        for i, s in enumerate(self.steps):
            if i:
                t.append("  ────  ", style=p["mint"] if i <= self.current else p["line"])
            if i < self.current:
                t.append(f"{self.NUM[i]} {s} ✓", style=p["mint"])
            elif i == self.current:
                t.append(f" {self.NUM[i]} {s} ", style=f"bold {p['bg']} on {p['pink']}")
            else:
                t.append(f"{self.NUM[i]} {s}", style=p["faint"])
        return t


class Nudge(Widget):
    """Numeric knob: ◀ 0.50 ▶ (←/→ to change). Kit §4."""

    can_focus = True

    def __init__(self, value: float, unit: str = "", step: float = 0.05,
                 **kw) -> None:
        super().__init__(**kw)
        self.value, self.unit, self.step = value, unit, step

    def set_value(self, value: float) -> None:
        self.value = value
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(justify="center")
        t.append("◀  ", style=p["muted"])
        t.append(f"{self.value:g}", style=f"bold {p['text']}")
        if self.unit:
            t.append(f" {self.unit}", style=p["muted"])
        t.append("  ▶", style=p["muted"])
        return t


class LabPrompt(Widget):
    """Kit F4 prompt: what to say, and how."""

    DEFAULT_CSS = "LabPrompt { height: auto; }"

    def __init__(self, word: str = "moonlight", **kw) -> None:
        super().__init__(**kw)
        self.word = word
        self.direct_listen = False
        self.blocked = None

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(justify="center")
        if self.blocked:
            title, hint = self.blocked
            t.append(title, style=f"bold {p['amber']}")
            t.append("\n" + hint, style=p["muted"])
            return t
        if self.direct_listen:
            t.append("Speak naturally", style=f"bold {p['cyan']}")
            t.append("\nNo wake word needed · check the input meter", style=p["muted"])
            return t
        t.append("Say ", style=p["muted"])
        t.append(f"“{self.word}”", style=f"bold {p['pink']}")
        t.append(" after the countdown\n", style=p["muted"])
        t.append("normal voice · arm's length · fan on is fine",
                 style=p["faint"])
        return t


class ThresholdBars(Widget):
    """Kit F4 wake-model bars: live score against the wake threshold."""

    DEFAULT_CSS = "ThresholdBars { height: auto; }"

    def __init__(self, rows: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.rows = rows or []

    def set_rows(self, rows: list) -> None:
        self.rows = rows or []
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        width = self.size.width or 40
        w = max(1, width - 25)
        t = Text(no_wrap=True)
        for name, score, thr in self.rows:
            t.append(f"{name:<11}", style=p["text"])
            ti = int(thr * w)
            si = int(score * w)
            for i in range(w):
                if i == ti:
                    t.append("│", style=f"bold {p['amber']}")
                elif i < si:
                    t.append("━",
                             style=p["mint"] if score >= thr else p["lav"])
                else:
                    t.append("─", style=p["line"])
            t.append(f"  {score:.2f}", style=f"bold {p['text']}")
            t.append(f" / {thr:.2f}\n", style=p["muted"])
        if self.rows:
            t.append("│ threshold · bar = measured probability" if width >= 40
                     else "│ threshold", style=p["faint"])
        return t


class Select(TextualSelect):
    """Textual's Select, mounted safely.

    Textual mounts a widget's children one at a time, and a row that is
    REPLACED can have its children pruned before its own `Mount` event is
    dispatched — the base `_on_mount` then reaches for an overlay that is
    no longer there → `NoMatches`. It fired once every few runs, and
    because the exception became the APP's exception, the test harness
    re-raised it at the app's exit: a gate failing in another file, for
    a reason three files away.

    Overriding `_on_mount` here would NOT help — Textual dispatches
    EVERY `_on_mount` in the MRO, so the base handler runs anyway. The
    guard therefore goes on the methods the base handler CALLS.
    """

    def _setup_options_renderables(self) -> None:
        try:
            super()._setup_options_renderables()
        except NoMatches:
            pass

    def _init_selected_option(self, hint=TextualSelect.BLANK) -> None:
        try:
            super()._init_selected_option(hint)
        except NoMatches:
            pass

    def _watch_value(self, value) -> None:
        try:
            super()._watch_value(value)
        except NoMatches:
            pass


class CommandInput(Input):
    """The dash's speak bar — a plain text field.

    It used to RESERVE the app's single-letter keys (m · v · n · z) so a
    focused field could not swallow them. That was a trap: the letters
    could not be TYPED either ("moonlight" starts with m), and the keys
    were dead anyway — Textual deletes every printable-key binding from
    the chain while an Input has the focus (Input.check_consume_key),
    so `app._check_bindings("m")` never found the app's binding.

    The real fix is on the app's side: the dash keeps the PAGE focus on
    arrival and "/" (or enter) opens this bar. While it has the focus it
    is an ordinary field again — every letter types.
    """

    RESERVED: set[str] = set()




def key_hint(key: str, desc: str, p: dict) -> Text:
    """Kit §4 key chip: the key in a tinted slot, the description muted."""
    t = Text(no_wrap=True)
    t.append(f" {key} ",
             style=f"bold {p['lav']} on {theme.blend(p['lav'], p['surface'], 0.14)}")
    t.append(f" {desc}", style=p["muted"])
    return t


class KeyMap(Widget):
    """Kit F-help: keyboard shortcuts grouped by page.

    The groups come from the app's own hint bar, so the overlay can never
    disagree with the footer it explains.
    """

    DEFAULT_CSS = "KeyMap { height: auto; }"
    GLOBAL = [("F1–F8", "pages"), ("ctrl+p", "commands"),
              ("ctrl+t", "theme"), ("b", "boot checklist"),
              ("F9", "agent activity"), ("F10", "voice view"),
              ("F11", "power & wake lock"),
              ("F12", "zen mode"), ("ctrl+s", "change orb"),
              ("ctrl+g", "pause / resume motion"),
              ("m", "mute / unmute mic"), ("n", "notifications"),
              ("z", "quiet hours"), ("tab tab / ctrl+alt+p", "switch persona"),
              ("shift+e", "raw syslog"), ("?", "this help"),
              ("esc", "back / close"), ("ctrl+q", "quit")]

    def __init__(self, sections: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.sections = sections

    def render(self) -> Table:
        p = pal(self.app)
        sections = self.sections
        if sections is None:
            from .app import ContextBar
            hints = getattr(ContextBar, "HINTS", {})
            sections = [("global", self.GLOBAL)]
            current = self.app.screen_stack[0].query_one(ContextBar)._page
            for page in dict.fromkeys((current, *self.app.PAGES, *hints)):
                if page in hints:
                    keys = list(hints[page])
                    if page == "dash":
                        keys.append(("shift+v", "spectrum history / bars"))
                    elif page == "workers":
                        keys.append(("PgUp / PgDn", "pause and scroll log"))
                    elif page == "doctor":
                        keys.append(("PgUp / PgDn", "scroll diagnostics"))
                    sections.append((page.replace("-", " "), keys))
            sections.insert(2, ("voice & chat", [
                ("/", "type a message"), ("enter", "send"),
                ("esc", "keep draft"), ("ctrl+r", "recover failed send"),
                ("/power", "check engines"), ("/unlock", "clear wake lock"),
                ("/persona", "jarvis, cat, mi or default"),
            ]))
        width = self.app.size.width
        columns = 3 if width >= 110 else 2 if width >= 72 else 1
        g = Table.grid(padding=(0, 2), expand=True)
        for _ in range(columns):
            g.add_column(ratio=1)
        cells: list[Text] = []
        for title, keys in sections:
            t = Text()
            t.append(title.upper() + "\n",
                     style=f"bold {p['lav'] if title == 'global' else p['muted']}")
            for k, d in keys:
                t.append_text(key_hint(k, d, p))
                t.append("\n")
            cells.append(t)
        for i in range(0, len(cells), columns):
            row = cells[i:i + columns]
            g.add_row(*row, *(Text() for _ in range(columns - len(row))))
        return g


BLOCKS = " ▁▂▃▄▅▆▇█"


def braille_plot(values: list[float], w: int, h: int, vmax: float,
                 fill: bool) -> list[list[int]]:
    """values → h rows × w cells of braille bits (kit panels.py).

    fill=True draws an area chart, False a connected line. The braille
    grid is 2 dots wide × 4 tall per cell — that is why the plots are
    circles and not ellipses.
    """
    DW, DH = w * 2, h * 4
    grid = [[0] * w for _ in range(h)]
    n = len(values)
    if not n or vmax <= 0:
        return grid
    prev = None
    for x in range(DW):
        v = values[min(n - 1, int(x * n / DW))]
        top = DH - 1 - int(round(max(0.0, min(1.0, v / vmax)) * (DH - 1)))
        if fill:
            ys = range(top, DH)
        else:
            a, b = (top, top) if prev is None else (min(prev, top),
                                                    max(prev, top))
            ys = range(a, b + 1)
        prev = top
        for y in ys:
            grid[y // 4][x // 2] |= BRAILLE[y % 4][x % 2]
    return grid


def axis(width: int, labels: list[tuple[float, str]]) -> str:
    """Place labels at fractional positions 0..1 on a line of `width`."""
    row = [" "] * width
    for frac, lab in labels:
        start = int(frac * (width - len(lab)))
        for i, ch in enumerate(lab):
            if 0 <= start + i < width:
                row[start + i] = ch
    return "".join(row)


class StateBlock(Widget):
    """The kit's centred state: glyph, title, body, next keys.

    "No state is a blank box" (DESIGN.md) — every empty / error /
    no-device state gets a name, one sentence and the keys that help.
    """

    DEFAULT_CSS = "StateBlock { height: 1fr; }"

    def __init__(self, glyph: str = "", key: str = "muted", title: str = "",
                 body: str = "", hints=None, detail: str = "", **kw) -> None:
        super().__init__(**kw)
        self.glyph, self.key = glyph, key
        self.title, self.body = title, body
        self.hints, self.detail = hints or [], detail

    def render(self) -> Text:
        import textwrap

        p = pal(self.app)
        w, h = max(20, self.size.width or 40), max(6, self.size.height or 8)
        lines = [Text(self.glyph, style=f"bold {p.get(self.key, p['muted'])}"),
                 Text(""),
                 Text(self.title, style=f"bold {p['text']}")]
        if self.detail:
            for ln in textwrap.wrap(self.detail, min(w - 4, 46)):
                lines.append(Text(ln, style=p.get(self.key, p["muted"])))
        lines.append(Text(""))
        for ln in textwrap.wrap(self.body, min(w - 4, 46)):
            lines.append(Text(ln, style=p["muted"]))
        if self.hints:
            lines.append(Text(""))
            row = Text()
            for i, (k, d) in enumerate(self.hints):
                if i:
                    row.append("   ")
                row.append_text(key_hint(k, d, p))
            lines.append(row)
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append("\n" * max(0, (h - len(lines)) // 2))
        for ln in lines:
            pad = max(0, (w - ln.cell_len) // 2)
            t.append(" " * pad)
            t.append_text(ln)
            t.append("\n")
        t.rstrip()
        return t


class Skeleton(Widget):
    """The kit's loading shimmer — rows of dim blocks."""

    DEFAULT_CSS = "Skeleton { height: 1fr; }"

    def render(self) -> Text:
        p = pal(self.app)
        w, h = max(20, self.size.width or 40), max(4, self.size.height or 8)
        t = Text(no_wrap=True, overflow="crop")
        t.append("◌ ", style=p["lav"])
        t.append("starting workers · 3 of 6\n\n", style=p["muted"])
        rows = [(10, 0.8), (14, 0.55), (8, 0.9), (12, 0.6), (9, 0.75),
                (13, 0.5), (11, 0.7)]
        for i, (a, b) in enumerate(rows[: max(0, (h - 2) // 2)]):
            sh = theme.blend(p["text"], p["surface"], 0.16 if i == 1 else 0.09)
            t.append("██ ", style=p["line"])
            t.append("█" * a, style=sh)
            t.append("   ")
            t.append("█" * int((w - a - 7) * b), style=p["line"])
            t.append("\n\n")
        t.rstrip()
        return t

class DoctorHero(Widget):
    """Kit F6 hero: healthy / attention / failing counts + one glyph per
    check (the whole sweep's shape on one line)."""

    DEFAULT_CSS = "DoctorHero { height: 2; }"

    def __init__(self, rows: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.rows = rows or []          # (status key, palette key, glyph)

    def set_rows(self, rows: list) -> None:
        self.rows = rows or []
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        ok = sum(1 for r in self.rows if r[0] == "ok")
        warn = sum(1 for r in self.rows if r[0] == "warn")
        fail = sum(1 for r in self.rows if r[0] == "down")
        t = Text(no_wrap=True)
        standby = len(self.rows) - ok - warn - fail
        t.append(f"{ok} healthy", style=f"bold {p['mint']}")
        if standby:
            t.append(f"   {standby} standby", style=p["muted"])
        t.append("   ")
        t.append(f"▲ {warn} {'warning' if warn == 1 else 'warnings'}",
                 style=f"bold {p['amber']}" if warn else p["faint"])
        t.append("   ")
        t.append(f"✕ {fail} failing", style=f"bold {p['rose']}" if fail else p["faint"])
        t.append("\n")
        for row in self.rows:
            # (status, palette key, glyph) — the glyph carries its STATUS
            # colour (the kit: ● mint · ▲ amber · ✕ rose · ○ faint).
            # Looking the STATUS key up in the palette found nothing
            # ("ok" is not a palette key) and every glyph came out muted.
            st, key, glyph = row
            t.append(glyph + " ", style=p.get(key, p["muted"]))

        return t


class IssueCard(Widget):
    """Kit F6 issue card: what is broken, what it costs, what to press."""

    DEFAULT_CSS = "IssueCard { height: auto; }"

    def __init__(self, title: str = "", detail: str = "", impact: str = "",
                 actions: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.title, self.detail = title, detail
        self.impact, self.actions = impact, actions or []

    def set_issue(self, title: str, detail: str, impact: str,
                  actions: list) -> None:
        if (title, detail, impact, actions) == (self.title, self.detail, self.impact, self.actions):
            return
        self.title, self.detail = title, detail
        self.impact, self.actions = impact, actions or []
        # A different check or the D key can add several wrapped lines.
        # Recompute both the widget and the surrounding card's auto height.
        self.refresh(layout=True)

    def render(self) -> Text:
        p = pal(self.app)
        t = Text()
        t.append(self.title or "nothing needs attention",
                 style=f"bold {p['amber']}" if self.title else p["mint"])
        if self.detail:
            t.append(f"   {self.detail}", style=p["muted"])
        if self.impact:
            t.append(f"\n{self.impact}", style=p["text"])
        if self.actions:
            t.append("\n")
            for i, (key, label) in enumerate(self.actions):
                if i:
                    t.append("    ")
                # the kit fills ONLY the primary action; the rest are
                # plain amber keys (panels/pages: "d" / "i")
                if i == 0:
                    t.append(f" {key} ",
                             style=f"bold {p['bg']} on {p['amber']}")
                    t.append(f" {label}", style=p["text"])
                else:
                    t.append(f" {key} ", style=f"bold {p['amber']}")
                    t.append(f" {label}", style=p["muted"])
        return t


class PortGrid(Widget):
    """Kit F6 port grid: one glyph per port, three per row."""

    DEFAULT_CSS = "PortGrid { height: auto; }"

    def __init__(self, ports: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.ports = ports or []        # (port, status key)

    def set_ports(self, ports: list) -> None:
        self.ports = ports or []
        self.refresh(layout=True)

    def render(self) -> Text:
        p = pal(self.app)
        glyphs = {"ok": ("●", "mint"), "warn": ("▲", "amber"),
                  "down": ("✕", "rose"), "standby": ("○", "faint"),
                  "unknown": ("?", "muted")}
        if not self.ports:
            return Text("No fresh port data", style=p["muted"])
        t = Text()
        columns = min(3, max(1, (self.size.width or 27) // 9))
        for i, (port, st) in enumerate(self.ports):
            g, key = glyphs.get(st, ("○", "muted"))
            t.append(g + " ", style=p[key])
            t.append(f"{port:<7}",
                     style=p["faint"] if st == "standby" else p["text"])
            if (i + 1) % columns == 0:
                t.append("\n")
        t.rstrip()
        return t


class ModelRoster(Widget):
    """The kit's model roster: every loaded model, where it lives and what
    it costs out of the VRAM budget."""

    DEFAULT_CSS = "ModelRoster { height: 1fr; }"

    def __init__(self, rows: list | None = None, total_gb: float = 6.0,
                 **kw) -> None:
        super().__init__(**kw)
        self.rows = rows or []        # (role, model, sub, dev, mem)
        self.total = total_gb
        self.measured_used_gb = None
        self.measured_free_gb = None

    def set_rows(self, rows: list, total_gb: float | None = None) -> None:
        self.rows = rows or []
        if total_gb is not None:
            self.total = total_gb
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        colour = {"llm": "lav", "asr": "cyan", "tts": "pink", "vad": "mint",
                  "wake": "amber"}
        t = Text(no_wrap=True, overflow="ellipsis")
        for role, model, sub, dev, mem in self.rows:
            k = colour.get(role, "muted")
            t.append("● ", style=p[k])
            t.append(f"{role:<6} ", style=f"bold {p['muted']}")
            # Put measured memory first so it survives a narrow pane.
            if dev == "gpu":
                t.append(f"{mem:>7}  ", style=p["cyan"])
            t.append(f"{model}", style=p["text"])
            if dev not in ("gpu", "—"):
                t.append(f"  {dev}", style=p["muted"])
            if sub:
                t.append(f"  {sub}", style=p["faint"])
            t.append("\n")
        used = 0.0
        for role, _m, _s, dev, mem in self.rows:
            if dev == "gpu":
                try:
                    used += float(str(mem).split()[0])
                except (TypeError, ValueError):
                    pass
        used_gb = self.measured_used_gb if self.measured_used_gb is not None else used / 1024
        t.append(f"VRAM  {used_gb:.1f} / {self.total:.1f} GiB" if self.total else "VRAM unavailable",
                 style=f"bold {p['text']}")
        if self.total:
            free_gb = self.measured_free_gb
            if free_gb is None:
                free_gb = max(0.0,self.total-used_gb)
            t.append(f"  ·  {free_gb:.1f} free\n", style=p["faint"])
        else:
            t.append("\n")
        bar = Text(no_wrap=True)
        w = max(20, self.size.width or 40)
        filled = 0
        for role, _m, _s, dev, mem in self.rows:
            if dev != "gpu":
                continue
            try:
                mb = float(str(mem).split()[0])
            except (TypeError, ValueError):
                continue
            cells = int(round(mb / max(self.total * 1024, 1) * w))
            bar.append("█" * cells, style=p[colour.get(role, "muted")])
            filled += cells
        bar.append("░" * max(0, w - filled), style=p["line"])
        t.append_text(bar)
        return t

class LatencyHistogram(Widget):
    """The kit's latency histogram: where end-to-end turn times fall.

    Coloured by the budget (mint ≤1.5 s, amber ≤3 s, rose beyond), with
    p50 and p95 marked. The values are the measured turn times — an empty
    histogram says so, it never draws a fake curve.
    """

    DEFAULT_CSS = "LatencyHistogram { height: 1fr; }"
    EDGES = [0, 500, 1000, 1500, 2000, 3000, 5000, 8000, float("inf")]
    COMPACT_EDGES = [0, 500, 1000, 1500, 3000, 5000, float("inf")]

    def __init__(self, values: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.values = sorted(v for v in values or [] if widgets.valid_ms(v))

    def set_values(self, values: list) -> None:
        self.values = sorted(v for v in (values or []) if widgets.valid_ms(v))
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        w = max(30, self.size.width or 40)
        v = self.values
        t = Text(no_wrap=True, overflow="ellipsis")
        if not v:
            t.append("no turns measured yet", style=p["faint"])
            return t
        p50 = widgets.pct(v, .5)
        p95 = widgets.pct(v, .95)
        t.append("p50 ", style=p["faint"])
        t.append(fmt_ms(p50), style=f"bold {p[latency_key(p50)]}")
        t.append("   p95 ", style=p["faint"])
        t.append(fmt_ms(p95), style=f"bold {p[latency_key(p95)]}")
        t.append(f"   n={len(v)}\n", style=p["faint"])
        bar_w = max(8, w - 18)
        # The standard card has seven content rows including the heading.
        # Combine adjacent bins to keep the slowest turns on screen.
        edges = self.COMPACT_EDGES if 0 < self.size.height < len(self.EDGES) else self.EDGES
        counts = [0] * (len(edges) - 1)
        for x in v:
            for i in range(len(counts)):
                if edges[i] <= x < edges[i + 1]:
                    counts[i] += 1
                    break
        mx = max(counts) or 1
        for i, c in enumerate(counts):
            lo, hi = edges[i], edges[i + 1]
            label = (f"≥{lo / 1000:g} s" if hi == float("inf")
                     else f"{lo / 1000:g}–{hi / 1000:g} s")
            key = latency_key(lo + 1)
            t.append(f"{label:>8} ", style=p["faint"])
            t.append_text(hbar(c / mx, bar_w, p[key], p["line"], " "))
            t.append(f"{c:>3}", style=p["text"] if c else p["faint"])
            tag = (" ◂p50" if lo <= p50 < hi else
                   "") or (" ◂p95" if lo <= p95 < hi else "")
            t.append(tag + "\n", style=p["muted"])
        t.rstrip()
        return t


class IncidentTimeline(Widget):
    """The kit's incident timeline: what broke, newest first."""

    DEFAULT_CSS = "IncidentTimeline { height: 1fr; }"
    KIND = {"warn": ("▲", "amber"), "down": ("✕", "rose"),
            "fix": ("↻", "lav"), "ok": ("●", "mint"),
            "info": ("○", "muted")}

    def __init__(self, items: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.items = items or []          # (at, kind, title, detail)

    def set_items(self, items: list) -> None:
        self.items = items or []
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        w = max(20, self.size.width or 40)
        t = Text(no_wrap=True, overflow="ellipsis")
        if not self.items:
            t.append("no incidents recorded", style=p["faint"])
            return t
        for i, (at, kind, title, detail) in enumerate(self.items):
            room = w - 11
            detail = (detail if len(detail) <= room
                      else detail[: room - 1] + "…")
            g, key = self.KIND.get(kind, ("○", "muted"))
            t.append(f"{at}  ", style=p["faint"])
            t.append(g, style=f"bold {p[key]}")
            t.append(f"  {title}\n", style=f"bold {p['text']}"
                     if kind in ("down", "warn") else p["text"])
            if i < len(self.items) - 1:
                t.append("       │  ", style=p["line"])
                t.append(detail + "\n", style=p["muted"])
            else:
                t.append("          " + detail, style=p["muted"])
        return t

class SttChips(Widget):
    """Kit F8 status strip: the bench numbers, in one row."""

    DEFAULT_CSS = "SttChips { height: 1; }"

    def __init__(self, rows: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.rows = rows or []
        self.live = True
        self.status = None

    def set_rows(self, rows: list) -> None:
        self.rows = rows or []
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="ellipsis")
        state, key = self.status or (("◉ LIVE", "cyan") if self.live else ("○ IDLE", "muted"))
        t.append(f" {state} ", style=f"bold {p['bg']} on {p[key]}")
        available = self.content_size.width or 120
        compact = available < 108
        short = {"first partial": "first", "last final": "final", "utterance": "turn"}
        for k, v, key in self.rows:
            if compact and k in ("source", "preset", "finalizer"):
                continue
            label = ("  " + short.get(k, k) if compact else "   " + k) + " "
            if t.cell_len + Text(label + str(v)).cell_len > available:
                continue
            t.append(label, style=p["muted"])
            t.append(str(v), style=f"bold {p.get(key, p['text'])}")
        return t


class SttCaption(Widget):
    """Kit F8 two-tone caption: committed (bold) · provisional (italic) ·
    caret, with the legend line under it."""

    DEFAULT_CSS = "SttCaption { height: auto; }"

    def __init__(self, committed: str = "", provisional: str = "", **kw) -> None:
        super().__init__(**kw)
        self.committed, self.provisional = committed, provisional
        self.hint = ""

    def set_caption(self, committed: str, provisional: str) -> None:
        self.committed, self.provisional = committed or "", provisional or ""
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        t = Text()
        if self.hint:
            return Text(self.hint, style=p["muted"])
        if not self.committed and not self.provisional:
            t.append("Waiting for speech…", style=p["muted"])
        else:
            t.append(self.committed, style=f"bold {p['text']}")
            if self.provisional:
                if self.committed and not self.provisional.startswith((" ",",",".","?","!")):
                    t.append(" ")
                t.append(self.provisional, style=f"italic {p['muted']}")
        t.append(" ▍", style=f"bold {p['cyan']}")
        if self.app.size.height >= 30:
            t.append("\n\nBold words are final · dim words may change", style=p["faint"])
        return t


class SttFinals(Widget):
    """Caption and bench transcripts, newest first."""

    DEFAULT_CSS = "SttFinals { height: auto; }"

    def __init__(self, rows: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.rows = rows or []

    def set_rows(self, rows: list) -> None:
        self.rows = rows or []
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="ellipsis")
        width = max(12, (self.size.width or 80) - 32)
        if not self.rows:
            return Text("No transcripts in this session", style=p["muted"])
        for at, text, ms, fin in self.rows:
            t.append(str(at) + "  ", style=p["faint"])
            t.append(f"{_clip(str(text),width):<{width}}", style=p["text"])
            t.append(f"{ms:.0f} ms" if ms >= 0 else "— ms", style=p["mint"])
            t.append(f" · {fin}\n", style=p["faint"])
        t.rstrip()
        return t


class BannerStack(Widget):
    """The kit's page-top banners: degraded / offline / recovered.

    One line per state, under the header, above the page. The store is the
    only source — a banner never invents a fault.
    """

    DEFAULT_CSS = "BannerStack { height: auto; }"
    G = {"warn": ("▲", "amber"), "down": ("✕", "rose"), "ok": ("●", "mint")}

    def __init__(self, items: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.items = items or []
        # collapsed until a banner exists (an empty row under the tabs
        # pushed the whole page down by one line)
        self.display = bool(self.items)

    def set_items(self, items: list) -> None:
        self.items = items or []
        self.display = bool(self.items)
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="ellipsis")
        for kind, title, detail, keys in self.items:
            g, k = self.G.get(kind, ("○", "muted"))
            bg = f" on {theme.blend(p[k], p['surface'], 0.16)}"
            left = Text()
            left.append("▌", style=p[k] + bg)
            left.append(f"{g} ", style=f"bold {p[k]}" + bg)
            left.append(title, style=f"bold {p['text']}" + bg)
            right = Text(f"{keys} ", style=p["muted"] + bg)
            room = max(10, (self.size.width or 80) - left.cell_len
                       - right.cell_len - 1)
            left.append(" " + (detail[:room - 1] + "…"
                                if len(detail) > room else detail),
                        style=p["muted"] + bg)
            left.append(" " * max(1, (self.size.width or 80)
                                  - left.cell_len - right.cell_len), style=bg)
            left.append_text(right)
            t.append_text(left)
            t.append("\n")
        # ONE line per state, under the header (the kit's spec) — the kit's
        # own banner render still printed that spec as text, which ate two
        # rows of every panel below it. It is a note, not a message.
        return t

class SleepInfo(Widget):
    """The kit's sleep card (screens4.py:484): the quiet-hours strip with
    the now and alarm marks, plus what she last said.

    Everything dim on purpose — this is the 2 a.m. screen.
    """

    DEFAULT_CSS = "SleepInfo { height: auto; }"

    def __init__(self, now_h: float = 0.0, quiet: tuple | None = None,
                 alarm: tuple | None = None, last: str = "", **kw) -> None:
        super().__init__(**kw)
        self.now_h = now_h
        self.quiet = quiet
        self.alarm = alarm
        self.last = last

    def render(self) -> Text:
        p = pal(self.app)
        w = max(40, self.size.width or 60)
        bw = min(w - 4, 64)
        if self.quiet:
            qa_h, qb_h = self.quiet
        else:
            qa_h, qb_h = 22.0, 8.0
        def x(hr: float) -> float:   # 22:00 → 0, 08:00 → 1
            return ((hr - 22) % 24) / 10
        qa, qb = x(qa_h), x(qb_h)
        ni = int(x(self.now_h) * bw)
        ai = int(self.alarm[0] * bw) if self.alarm else -1
        q = theme.blend(p["lav"], p["bg"], 0.45)
        bar = Text(no_wrap=True)
        for i in range(bw):
            f = i / bw
            if i == ni:
                bar.append("\u2502", style=f"bold {p['muted']}")
            elif i == ai:
                bar.append("\u25c6", style=p["lav"])
            elif self.quiet and qa <= f < qb:
                bar.append("\u2501", style=q)
            else:
                bar.append("\u2500", style=p["line"])
        lab = _axis(bw, [(0, "22"), (qa, "23"), (x(self.now_h), "now"),
                         (qb, "07"), (1, "08")])
        t = Text(no_wrap=True, overflow="ellipsis")
        if self.quiet:
            quiet_row = Text.assemble(
                ("\u263e ", p["lav"]), ("quiet hours \u00b7 ", p["faint"]),
                (f"{int(qa_h):02d}:00 \u2013 {int(qb_h):02d}:00", p["muted"]))
        else:
            quiet_row = Text.assemble(
                ("\u263e ", p["lav"]),
                ("quiet hours \u00b7 not set", p["faint"]))
        rows = [quiet_row, Text(""), bar, Text(lab, style=p["faint"]),
                Text(""),
                Text("wake word only \u00b7 no toasts, no banners",
                     style=p["faint"]),
                Text.assemble(
                    ("alarm ", p["faint"]),
                    (self.alarm[1] if self.alarm else "\u2014", p["muted"]),
                    (" \u00b7 she\u2019ll say good morning and read the day"
                     if self.alarm else " \u00b7 none set", p["faint"])),
                Text(""),
                Text(f"last: \u201c{self.last}\u201d",
                     style=f"italic {p['faint']}"),
                Text(""), Text(""),
                Text.assemble(
                    ("any key", p["muted"]),
                    (" wake the screen     ", p["faint"]),
                    ("ctrl+alt+q", p["muted"]),
                    (" end quiet hours", p["faint"]))]
        for r in rows:
            t.append_text(_centre(r, w))
            t.append("\n")
        t.rstrip()
        return t


def _axis(width: int, labels: list[tuple[float, str]]) -> str:
    """Place labels at fractional positions 0..1 on a line of `width`."""
    row = [" "] * width
    for frac, lab in labels:
        start = int(frac * (width - len(lab)))
        for i, ch in enumerate(lab):
            if 0 <= start + i < width:
                row[start + i] = ch
    return "".join(row)


def _centre(text: Text, width: int) -> Text:
    """Centre a Text in `width` (the kit's spread)."""
    pad = max(0, (width - text.cell_len) // 2)
    out = Text(no_wrap=True)
    out.append(" " * pad)
    out.append_text(text)
    return out


class RegionLegend(Widget):
    """Kit memory legend: ✦ region count, one row under the star map."""

    DEFAULT_CSS = "RegionLegend { height: 1; }"

    def __init__(self, regions: list | None = None, **kw) -> None:
        super().__init__(**kw)
        self.regions = regions or []

    def set_regions(self, regions: list) -> None:
        self.regions = regions or []
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="ellipsis")
        for name, key, n in self.regions:
            t.append("✦ ", style=p.get(key, p["muted"]))
            t.append(f"{name} ", style=p["text"])
            t.append(f"{n}   ", style=p["faint"])
        return t


class TurnWaterfall(Widget):
    """One row per turn: stacked asr|llm|tts|audio segments, total coloured
    by the kit budget (≤1.5 s mint · ≤3 s amber · else rose)."""

    DEFAULT_CSS = "TurnWaterfall { height: auto; }"
    ORDER = ("asr", "llm", "tts", "audio")

    def __init__(self, turns: list, **kw) -> None:
        super().__init__(**kw)
        self.turns = turns

    def set_turns(self, turns: list) -> None:
        self.turns = turns
        # layout=True: the widget is height:auto, so its content height is
        # MEASURED — a plain refresh keeps the mount-time height (one row
        # for an empty map) and the turns never appear
        self.refresh(layout=True)

    def render(self) -> Text:
        p = pal(self.app)
        width = max(self.size.width, 24)
        text_w = max(0, min(26, width - 46))
        bar_w = width - 5 - 9 - text_w - 2
        mx = max((sum(t.get(s) or 0 for s in self.ORDER) for t in self.turns),
                 default=1)
        mx = mx or 1
        out = Text(no_wrap=True, overflow="ellipsis")
        for s in self.ORDER:
            out.append("■ ", style=p[STAGES[s]])
            out.append(f"{s.upper()}  ", style=p["muted"])
        out.append("\n")
        if not self.turns:
            out.append("No timed turns yet", style=p["muted"])
        for t in self.turns:
            total = sum(t.get(s) or 0 for s in self.ORDER)
            out.append(f"#{t['n']:<3} ", style=p["faint"])
            used, acc = 0, 0.0
            for s in self.ORDER:
                acc += t.get(s) or 0
                end = min(bar_w, round(acc / mx * bar_w))
                cells = max(end - used, 1 if (t.get(s) or 0) > 0 and used < bar_w else 0)
                out.append("━" * cells, style=p[STAGES[s]])
                used += cells
            out.append("╌" * max(0, bar_w - used), style=p["line"])
            out.append(f" {fmt_ms(total):>7} ", style=f"bold {p[latency_key(total)]}")
            if text_w:
                heard = t.get("heard") or ""
                snippet = heard if len(heard) <= text_w else heard[: text_w - 1] + "…"
                out.append(" " + snippet, style=p["muted"])
            out.append("\n")
        out.rstrip()
        return out
