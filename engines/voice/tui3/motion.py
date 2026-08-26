"""Motion + hero widgets for Starlight TUI v3.3 (research wave).

Pure-math, stdlib-only. Three pieces:

1. Spring      — damped-spring scalar animator (charmbracelet/harmonica
                 style). Drives gauge needles and toast entrances so motion
                 overshoots and settles like a physical object instead of
                 tweening linearly.
2. digits()    — Textual-Digits-style oversized 3-row number glyphs for
                 hero metrics (latency, VRAM, uptime).
3. toast_rack()— bottom-right notification stack with spring slide-in,
                 severity color, and a visible TTL shrink bar.

All draw functions are stateless renderers into an existing curses window
(same contract as fx.py): caller owns erase/refresh/fps.
"""
import math
import time

import curses

from . import theme as T
from . import widgets as W

__all__ = ["Spring", "big_digits", "toast_rack", "VoiceMeter", "Shockwave"]


# ── audio-reactive ballistics (v3.8) ────────────────────────────────────
class VoiceMeter:
    """VU-meter-style smoothing for mic energy: fast attack, slow release.

    The loop emits rms at ~0.1-1 Hz, which reads as jerky steps if drawn
    raw. This integrates it into a continuous needle: energy snaps UP
    quickly when you speak (attack) and decays slowly when you stop
    (release), exactly like analog studio meters. Also tracks VAD speech
    state as a 0..1 'bloom' value the reactor can open up with.
    """

    def __init__(self, attack=0.55, release=0.06):
        self.attack = attack      # fraction of gap closed per tick (up)
        self.release = release    # fraction of gap closed per tick (down)
        self.level = 0.0          # smoothed energy 0..1
        self.bloom = 0.0          # smoothed speech presence 0..1
        self.peak = 0.0           # v3.10: peak-hold marker (slow fall)
        self._last = time.monotonic()

    def update(self, rms, speaking=False):
        now = time.monotonic()
        dt = min(0.5, now - self._last)
        self._last = now
        target = max(0.0, min(1.0, rms))
        # frame-rate independent exponential approach
        if target > self.level:
            k = 1.0 - (1.0 - self.attack) ** (dt * 60.0)
        else:
            k = 1.0 - (1.0 - self.release) ** (dt * 60.0)
        self.level += (target - self.level) * k
        # bloom follows VAD is_speaking with gentle easing both ways
        bt = 1.0 if speaking else 0.0
        bk = 1.0 - (1.0 - (0.25 if speaking else 0.08)) ** (dt * 60.0)
        self.bloom += (bt - self.bloom) * bk
        # v3.10: peak-hold — snaps up with level, falls ~0.25/s
        if self.level > self.peak:
            self.peak = self.level
        else:
            self.peak = max(self.level, self.peak - 0.25 * dt)
        return self.level


class Shockwave:
    """Expanding braille ring fired on wake-word / stage ignition.

    One shot, ~1.1s lifetime: a thin ring grows from the reactor core
    outward and fades. Stack-safe: fire() restarts cleanly.
    """

    DUR = 1.1

    def __init__(self):
        self.t0 = None

    def fire(self):
        self.t0 = time.monotonic()

    def progress(self):
        """0..1 while active, None when idle."""
        if self.t0 is None:
            return None
        p = (time.monotonic() - self.t0) / self.DUR
        if p >= 1.0:
            self.t0 = None
            return None
        return p


# ═════════════════════════════════════════════════════════════════════════
# 1. Spring physics
# ═════════════════════════════════════════════════════════════════════════
class Spring:
    """Damped spring toward a target value.

    Usage:
        s = Spring(0.0)
        s.target = 1.0
        ...each frame...
        s.step(dt)          # integrate
        x = s.value         # overshoots, then settles at target

    Defaults give a lively ~0.4s settle with one visible overshoot —
    the harmonica 'spring' feel. Stiffness/damping are tunable.
    """

    def __init__(self, value=0.0, stiffness=170.0, damping=14.0):
        self.value = float(value)
        self.vel = 0.0
        self.target = float(value)
        self.k = stiffness
        self.c = damping
        self._last = time.monotonic()

    def set(self, value):
        """Snap instantly (no animation)."""
        self.value = self.target = float(value)
        self.vel = 0.0

    def step(self, dt=None):
        """Integrate one frame. dt defaults to wall-clock since last step
        (clamped to 50ms so a stall never explodes the spring)."""
        now = time.monotonic()
        if dt is None:
            dt = min(0.05, now - self._last)
        self._last = now
        # semi-implicit Euler — stable for our k/c range
        self.vel += (-self.k * (self.value - self.target) - self.c * self.vel) * dt
        self.value += self.vel * dt
        return self.value

    @property
    def settled(self):
        return abs(self.value - self.target) < 0.001 and abs(self.vel) < 0.001


# ═════════════════════════════════════════════════════════════════════════
# 2. Big digits (hero readouts)
# ═════════════════════════════════════════════════════════════════════════
# 3-row glyphs, 3-4 cols each. Drawn with half/full blocks for a solid,
# holographic look. Space between digits = 1 col.
_DIGIT_FONT = {
    "0": ["▄▀▄", "█ █", "▀▄▀"],
    "1": [" ▄ ", " █ ", "▄█▄"],
    "2": ["▀▀█", "▄▀ ", "█▄▄"],
    "3": ["▀▀█", " ▀▄", "▀▄▀"],
    "4": ["█ █", "▀▄█", "  █"],
    "5": ["█▀▀", "▀▀▄", "▀▄▀"],
    "6": ["▄▀▀", "█▄▄", "▀▄▀"],
    "7": ["▀▀█", " ▄▀", " ▀ "],
    "8": ["▄▀▄", "▄▄█", "▀▄▀"],
    "9": ["▄▀▄", "▀▄█", " ▀ "],
    ".": ["   ", "   ", " ▄ "],
    ":": ["   ", " ▄ ", " ▄ "],
    "%": ["█ █", " ▄ ", "█ █"],
    "-": ["   ", "▄▄▄", "   "],
    " ": ["   ", "   ", "   "],
    "M": ["█▄▄█", "█  █", "█  █"],
    "s": ["▄▀▀", "▀▄▄", "▄▄▀"],
    "G": ["▄▀▀", "█ ▄", "▀▄▀"],
}


def digits(win, y, x, text, attr=0, dim_attr=0):
    """Render `text` (digits/./:/%/space) as oversized 3-row glyphs.

    Returns the width drawn. No-op on tiny windows. Example:
        motion.digits(stdscr, 4, 6, "1234", a("primary", curses.A_BOLD))
    """
    s = str(text)
    cols = []
    for ch in s:
        cols.append(_DIGIT_FONT.get(ch, _DIGIT_FONT[" "]))
    if not cols:
        return 0
    width = sum(len(c[0]) for c in cols) + len(cols) - 1
    maxy, maxx = win.getmaxyx()
    if y + 3 > maxy or x + width > maxx or y < 0 or x < 0:
        return 0
    cx = x
    for glyph in cols:
        for row in range(3):
            W.text(win, y + row, cx, glyph[row], attr)
        cx += len(glyph[0]) + 1
    return width


def digits_width(text):
    """Predicted width of digits() output (for centering)."""
    s = str(text)
    return sum(len(_DIGIT_FONT.get(c, _DIGIT_FONT[" "])[0]) for c in s) + len(s) - 1


# ═════════════════════════════════════════════════════════════════════════
# 3. Toast rack
# ═════════════════════════════════════════════════════════════════════════
_SEV = {
    "ok": ("ok", "◆"),
    "info": ("primary", "▸"),
    "warn": ("warn", "▲"),
    "crit": ("crit", "✕"),
}


def toast_rack(win, maxy, maxx, toasts, springs, a, now=None):
    """Draw up to 3 toasts stacked from the bottom-right corner.

    toasts:   list of (born_ts, msg, level) — oldest first
    springs:  dict id->Spring reused across frames for slide-in x offset
              (caller keeps it; we create/prune here by toast identity)
    Each toast: rounded mini-panel, severity glyph, message, and a TTL
    bar that shrinks over its 4s life. Slide-in from the right via spring.
    """
    now = now or time.time()
    TTL = 4.0
    live = [t for t in toasts if now - t[0] < TTL][-3:]
    if not live:
        return

    # prune springs for dead toasts
    live_ids = {id(t) for t in live}
    for k in list(springs):
        if k not in live_ids:
            del springs[k]

    for i, toast in enumerate(live):
        born, msg, level = toast
        age = now - born
        color, glyph = _SEV.get(level, _SEV["info"])

        # spring slide-in: offset starts at full width, settles to 0
        sp = springs.get(id(toast))
        if sp is None:
            sp = Spring(len(msg) + 6, stiffness=220.0, damping=18.0)
            sp.target = 0.0
            springs[id(toast)] = sp
        off = max(0.0, sp.step())

        # fade-out in last 0.6s
        fade = age > TTL - 0.6

        w = min(len(msg) + 5, maxx - 4)
        bx = int(maxx - w - 2 + off)
        by = maxy - 2 - (len(live) - 1 - i) * 2
        if by < 1 or bx < 0:
            continue

        body_attr = a(color, curses.A_BOLD) if not fade else a(color)
        # panel: dim backdrop line + bright content
        W.text(win, by, bx, "░" * w, a("chrome"))
        W.text(win, by, bx + 1, f"{glyph} {msg}"[:w - 2], body_attr)
        # TTL shrink bar underneath
        remain = max(0.0, 1.0 - age / TTL)
        bar_w = max(1, int((w - 2) * remain))
        W.text(win, by + 1, bx + 1, "─" * bar_w, a(color))
