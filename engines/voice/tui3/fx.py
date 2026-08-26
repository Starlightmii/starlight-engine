"""Cinematic visual FX for Starlight TUI v3 (Jarvis/Ultron HUD layer).

Self-contained overlay/effects module. Every function DRAWS INTO an existing
curses window and returns immediately — no sleeps, no refresh, no erase.
The caller owns the frame loop (~20fps in app.py) and decides when each
effect runs. All effects respect the `.animation` gate implicitly: pass a
time value of 0.0 (or a frozen phase) when animation == "off".

    # house gating pattern (mirrors app._draw_reactor)
    tt = t if anim != "off" else 0.0
    if anim == "subtle":
        tt = t * 0.3

Effects and where they belong:

    boot_overlay()   startup, before first real frame      (progress-driven)
    grid_backdrop()  IDLE/LISTENING backdrop, panel voids  (t-driven)
    scanlines()      any stage, faint CRT texture          (phase-driven)
    radar_sweep()    LISTENING/TOOL side panel             (angle-driven)
    glitch_burst()   ERROR stage / CRITICAL health moments (seed-driven)

Perf contract: no allocation heavier than O(region) per call; grid_backdrop
is O(rows*cols/16); nothing ever blocks. Every write is guarded so effects
degrade gracefully on tiny regions (< 4 cells → no-op) and never raise at
screen edges.

Integration sketch (inside a Tui.draw method):

    from . import fx

    # boot, once at startup
    self.boot_t0 = time.monotonic()
    ...
    p = fx.boot_progress(self.boot_t0)
    if p < 1.0:
        self.stdscr.erase()
        fx.boot_overlay(self.stdscr, p)
        self.stdscr.refresh()
        return

    # ambient layers (after panels, before refresh)
    if self.animation != "off":
        fx.grid_backdrop(self.stdscr, y, x, h, w, tt, self._a("chrome"))
        fx.scanlines(self.stdscr, 0, 0, maxy, maxx, t * 2.0)

    # listening instrument
    fx.radar_sweep(self.stdscr, cx, cy, radius_cells,
                   math.sin(tt * 1.3) * math.pi,
                   self._a("primary", curses.A_BOLD), self._a("chrome"))

    # on transition into ERROR / CRITICAL
    fx.glitch_burst(self.stdscr, maxy, maxx, int(time.monotonic() * 1000))
"""
import math
import random
import time

import curses

from . import theme as T
from .widgets import BrailleGrid

__all__ = [
    "BOOT_SECONDS",
    "boot_progress",
    "boot_overlay",
    "persona_splash",
    "grid_backdrop",
    "scanlines",
    "radar_sweep",
    "glitch_burst",
]


# ── internals ────────────────────────────────────────────────────────────

def _hash2(a, b):
    """Stable integer hash — pseudo-random positions with zero state."""
    h = ((a * 0x9E3779B1) ^ (b * 0x85EBCA77)) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 0xC2B2AE3D) & 0xFFFFFFFF
    h ^= h >> 16
    return h


def _put(win, y, x, ch, attr):
    """addch that never raises (edges / bottom-right corner)."""
    try:
        win.addch(y, x, ch, attr)
    except Exception:
        pass


def _puts(win, y, x, s, attr):
    """addstr truncated to the window; never raises."""
    try:
        maxy, maxx = win.getmaxyx()
        if y < 0 or y >= maxy or x >= maxx:
            return
        if x < 0:
            s = s[-x:]
            x = 0
        win.addstr(y, x, s[: maxx - x], attr)
    except Exception:
        pass


def _blit_dense(grid, attr):
    """Like BrailleGrid.blit but skips empty cells, preserving what is
    already underneath — lets a bright layer stack over a dim layer."""
    for cy in range(grid.rows):
        row = grid.grid[cy]
        for cx in range(grid.cols):
            bits = row[cx]
            if bits:
                _put(grid.win, grid.y0 + cy, grid.x0 + cx,
                     chr(0x2800 + bits), attr)


def _A(name, *mods):
    """theme.A() that survives being called before curses.initscr()
    (e.g. unit tests, early boot): falls back to modifiers only."""
    try:
        return T.A(name) | _or_all(mods)
    except curses.error:
        return _or_all(mods) if mods else 0


def _or_all(mods):
    m = 0
    for x in mods:
        m |= x
    return m


# ── 1. boot sequence ─────────────────────────────────────────────────────

BOOT_SECONDS = 1.8


def boot_progress(t0, duration=BOOT_SECONDS):
    """Convenience: normalized progress for boot_overlay. Pure math.

    Example:
        p = fx.boot_progress(t0)          # 0.0 .. 1.0, clamped
        if p < 1.0:
            ...draw boot_overlay...
    """
    return max(0.0, min(1.0, (time.monotonic() - t0) / duration))


def boot_overlay(stdscr, progress):
    """Full-screen power-on: expanding double rings + filling bottom bar +
    left-to-right reveal of 'STARLIGHT ENGINE ONLINE'.

    Call repeatedly with rising progress (0..1) from the caller's loop;
    draws the whole sequence statelessly — no internal state, safe at any
    progress value, no-op below 4 cells. Caller erases + refreshes.

    Example:
        t0 = time.monotonic()
        while (p := fx.boot_progress(t0)) < 1.0:
            stdscr.erase()
            fx.boot_overlay(stdscr, p)
            stdscr.refresh()
            time.sleep(0.03)           # caller drives fps
    """
    maxy, maxx = stdscr.getmaxyx()
    if maxy < 4 or maxx < 4:
        return
    p = max(0.0, min(1.0, progress))
    if p <= 0.0:
        return

    prim = _A("primary") | curses.A_BOLD
    dim = _A("chrome") | curses.A_DIM
    bright = _A("bright") | curses.A_BOLD
    muted = _A("muted") | curses.A_DIM

    # ── expanding double rings (upper region, above text/bar) ────────────
    top, bottom = 2, maxy - 5
    rows_r, cols_r = bottom - top, maxx - 6
    if rows_r >= 4 and cols_r >= 4:
        x0, y0 = 3, top
        pcx, pcy = cols_r, rows_r * 2          # grid center in sub-pixels
        R = int(min(cols_r * 2, rows_r * 4) * 0.94)
        ease = 1.0 - (1.0 - p) ** 3            # decelerating expansion

        g_dim = BrailleGrid(stdscr, x0, y0, cols_r, rows_r)
        # static target ring — the rings expand toward this
        for i in range(96):
            a = (i / 96) * 2 * math.pi
            g_dim.set(int(pcx + math.cos(a) * R),
                      int(pcy + math.sin(a) * R * 0.5))
        g_dim.blit(dim)

        g_hot = BrailleGrid(stdscr, x0, y0, cols_r, rows_r)
        r1 = R * (0.10 + 0.90 * ease)          # outer ring, solid
        for i in range(120):
            a = (i / 120) * 2 * math.pi
            g_hot.set(int(pcx + math.cos(a) * r1),
                      int(pcy + math.sin(a) * r1 * 0.5))
        r2 = r1 * 0.62                          # inner ring, dashed + rotating
        ph = p * 2.4
        for i in range(84):
            if (i % 5) < 3:
                a = (i / 84) * 2 * math.pi + ph
                g_hot.set(int(pcx + math.cos(a) * r2),
                          int(pcy + math.sin(a) * r2 * 0.5))
        # core spark grows with progress
        cr = R * 0.05 * (0.4 + ease)
        for i in range(12):
            a = (i / 12) * 2 * math.pi
            g_hot.set(int(pcx + math.cos(a) * cr),
                      int(pcy + math.sin(a) * cr * 0.5))
        _blit_dense(g_hot, prim)

    # ── title reveal ─────────────────────────────────────────────────────
    title = "STARLIGHT ENGINE ONLINE"
    ty = maxy - 5
    if ty > 0:
        tx = max(0, (maxx - len(title)) // 2)
        shown = min(len(title), int(math.ceil(p * len(title))))
        if shown:
            _puts(stdscr, ty, tx, title[:shown],
                  bright if shown == len(title) else prim)
        if shown < len(title):
            _put(stdscr, ty, tx + shown, T.GLYPH.get("block", "█"), dim)

    # ── percent readout ──────────────────────────────────────────────────
    py_ = maxy - 4
    if py_ > ty:
        pct = "%3d%%" % int(p * 100)
        _puts(stdscr, py_, max(0, (maxx - len(pct)) // 2), pct, muted)

    # ── filling bottom bar ───────────────────────────────────────────────
    by = maxy - 2
    m = min(8, maxx // 6)
    w = maxx - 2 * m
    if by > 0 and w >= 4:
        _puts(stdscr, by, m, T.GLYPH.get("h", "─") * w, dim)
        fill = int(p * w)
        if fill:
            _puts(stdscr, by, m, T.GLYPH.get("block", "█") * fill, prim)
        if fill < w:
            _put(stdscr, by, m + fill, T.GLYPH.get("half", "▌"), bright)


# ── 1b. persona splash (v3.2 — the "suit-up" moment) ────────────────────

SPLASH_SECONDS = 1.2

def persona_splash(stdscr, progress, persona):
    """Short full-screen splash announcing a persona switch.

    progress 0..1: name types in over the first 60%, a double ring pulses
    around it, then everything holds bright until 1.0. Stateless like
    boot_overlay — caller erases/refreshes and drives fps.

    Example:
        t0 = time.monotonic()
        while (p := fx.boot_progress(t0, SPLASH_SECONDS)) < 1.0:
            stdscr.erase()
            fx.persona_splash(stdscr, p, "zero_two")
            stdscr.refresh()
            time.sleep(0.03)
    """
    maxy, maxx = stdscr.getmaxyx()
    if maxy < 4 or maxx < 4:
        return
    p = max(0.0, min(1.0, progress))
    if p <= 0.0:
        return

    prim = _A("primary") | curses.A_BOLD
    dim = _A("chrome") | curses.A_DIM
    bright = _A("bright") | curses.A_BOLD

    cy, cx = maxy // 2, maxx // 2
    name = persona.upper().replace("_", " ")
    tag = "PERSONA ONLINE"

    # ring pulse around the name (grows + fades with progress)
    rows_r, cols_r = maxy - 4, maxx - 4
    if rows_r >= 4 and cols_r >= 8:
        g = BrailleGrid(stdscr, 2, 2, cols_r, rows_r)
        pcx, pcy = cols_r, rows_r * 2
        R = int(min(cols_r * 2, rows_r * 4) * (0.30 + 0.25 * p))
        for i in range(110):
            if (i % 7) < 5:                       # dashed ring
                a = (i / 110) * 2 * math.pi + p * 1.8
                g.set(int(pcx + math.cos(a) * R),
                      int(pcy + math.sin(a) * R * 0.5))
        g.blit(dim if p < 0.8 else prim)

    # name types in (first 60% of the splash)
    reveal = min(len(name), int(math.ceil(min(1.0, p / 0.6) * len(name))))
    if reveal:
        _puts(stdscr, cy, max(0, cx - len(name) // 2), name[:reveal],
              bright if p >= 0.6 else prim)
        if p < 0.6 and reveal < len(name):
            _put(stdscr, cy, max(0, cx - len(name) // 2) + reveal,
                 T.GLYPH.get("block", "█"), dim)

    # tagline fades in underneath
    if p > 0.5:
        _puts(stdscr, cy + 2, max(0, cx - len(tag) // 2), tag, dim)


# ── 2. hive floor ────────────────────────────────────────────────────────

_GRID_STEP = 4  # dot every 4th cell, both axes → rows*cols/16 dots


def grid_backdrop(stdscr, y0, x0, rows, cols, t, attr):
    """Faint Ultron-hive floor: dim dots every 4 cells drifting slowly
    down-right, checker-alternated between `attr` and attr|A_DIM for depth.

    Cost is O(rows*cols/16) addch calls — safe to run full-screen at 20fps.

    Example:
        # behind the reactor, inside a panel's inner area
        fx.grid_backdrop(stdscr, y + 1, x + 1, h - 2, w - 2,
                         tt, self._a("chrome"))
    """
    if rows < 4 or cols < 4:
        return
    maxy, maxx = stdscr.getmaxyx()
    step = _GRID_STEP
    dx = int(t * 1.1) % step                 # cells/sec — slow crawl
    dy = int(t * 0.7) % step
    dot = T.GLYPH.get("dot", "·")
    dim_attr = attr | curses.A_DIM
    y_end = min(y0 + rows, maxy)
    x_end = min(x0 + cols, maxx)
    gy = 0
    y = y0 + dy - step
    while y < y_end:
        gx = 0
        x = x0 + dx - step
        while x < x_end:
            if y >= max(0, y0) and x >= max(0, x0):
                a = attr if (gx + gy) & 1 else dim_attr
                _put(stdscr, y, x, dot, a)
            gx += 1
            x += step
        gy += 1
        y += step


# ── 3. CRT texture ───────────────────────────────────────────────────────

def scanlines(stdscr, y0, x0, rows, cols, phase):
    """CRT scanline shimmer: every 3rd row carries a single dim '·' at a
    pseudo-random-but-stable column, drifting sideways as `phase` advances.
    Deterministic — same inputs, same pixels; zero state.

    Example:
        fx.scanlines(stdscr, 0, 0, maxy, maxx, t * 2.0)   # subtle: *0.6
    """
    if rows < 4 or cols < 4:
        return
    maxy, maxx = stdscr.getmaxyx()
    dot = T.GLYPH.get("dot", "·")
    attr = _A("muted") | curses.A_DIM
    step = int(phase)
    y_end = min(y0 + rows, maxy)
    for row in range(max(0, y0), y_end, 3):
        base = _hash2(row, 0x5EED)
        speed = 1 + (base % 3)                # rows crawl at different rates
        x = x0 + (base // 7 + step * speed) % cols
        if 0 <= x < maxx:
            _put(stdscr, row, x, dot, attr)


# ── 4. radar ─────────────────────────────────────────────────────────────

_TRAIL_RAYS = 8       # fading lines behind the sweep
_TRAIL_SPAN = 0.42    # radians covered by the whole trail


def radar_sweep(stdscr, cx, cy, radius_cells, angle, attr, dim_attr):
    """Braille radar: range rings + bright sweep ray at `angle` (radians)
    + a trail of 8 progressively shorter dim rays behind it, plus a lit
    center blip. `radius_cells` is the radius in terminal CELLS; the ring
    is rendered via BrailleGrid at 2x4 sub-pixel resolution using the same
    aspect handling as widgets.arc_reactor.

    Example:
        ang = (time.monotonic() * 1.6) % (2 * math.pi)
        fx.radar_sweep(stdscr, cx, cy, 9, ang,
                       self._a("primary", curses.A_BOLD),
                       self._a("chrome"))
    """
    if radius_cells < 2:
        return
    cols = radius_cells + 2                  # bounding box, arc_reactor-style
    rows = radius_cells // 2 + 2
    if rows < 4 or cols < 4:
        return
    maxy, maxx = stdscr.getmaxyx()
    x0, y0 = cx - cols // 2, cy - rows // 2
    if x0 < 0 or y0 < 0 or x0 + cols >= maxx or y0 + rows >= maxy:
        return

    R = radius_cells * 2                     # radius in sub-pixels
    pcx, pcy = cols, rows * 2                # grid center in sub-pixels

    def ray(g, a, length, density=1.4):
        n = max(2, int(length / density))
        ca, sa = math.cos(a), math.sin(a) * 0.5
        for i in range(n + 1):
            f = i / n
            g.set(int(pcx + ca * length * f), int(pcy + sa * length * f))

    # dim layer: rings + trail
    g_dim = BrailleGrid(stdscr, x0, y0, cols, rows)
    for i in range(72):                      # outer range ring
        a = (i / 72) * 2 * math.pi
        g_dim.set(int(pcx + math.cos(a) * R),
                  int(pcy + math.sin(a) * R * 0.5))
    for i in range(44):                      # mid range ring
        a = (i / 44) * 2 * math.pi
        g_dim.set(int(pcx + math.cos(a) * R * 0.55),
                  int(pcy + math.sin(a) * R * 0.55 * 0.5))
    for k in range(1, _TRAIL_RAYS + 1):      # fading trail
        ray(g_dim, angle - k * (_TRAIL_SPAN / _TRAIL_RAYS),
            R * (1.0 - k * 0.105), density=1.1)
    g_dim.blit(dim_attr)

    # bright layer: sweep ray + center blip (dense blit preserves dim layer)
    g_hot = BrailleGrid(stdscr, x0, y0, cols, rows)
    ray(g_hot, angle, R, density=0.9)
    g_hot.set(pcx, pcy)
    g_hot.set(pcx - 1, pcy)
    _blit_dense(g_hot, attr)


# ── 5. glitch ────────────────────────────────────────────────────────────

def glitch_burst(stdscr, maxy, maxx, seed):
    """~150ms signal-loss jitter: 3-5 horizontal slices redrawn offset by
    1-2 columns, filled with characters from GLYPH['tick'] in crit red.
    Fully deterministic per `seed` — pass a new integer per burst (e.g.
    ms-resolution clock or an incrementing counter); hold the same seed to
    freeze the frame. No sleeps: show it for ~3 frames, then let the next
    normal paint clear it.

    Example:
        # on entering ERROR stage / CRITICAL health
        if stage == "ERROR" and self.animation != "off":
            fx.glitch_burst(stdscr, maxy, maxx, self._glitch_seed)
            self._glitch_seed += 1
    """
    if maxy < 4 or maxx < 4:
        return
    rng = random.Random((seed * 0x9E3779B1) & 0x7FFFFFFF)
    crit = _A("crit")
    hot = _A("bright") | curses.A_BOLD
    variants = (crit, crit, crit | curses.A_REVERSE, hot)
    ticks = T.GLYPH.get("tick", "▁▂▃▄▅▆▇█")

    for _ in range(rng.randint(3, 5)):
        y = rng.randrange(1, maxy - 1)
        h = 1 if rng.random() < 0.7 else 2
        w = rng.randint(max(4, maxx // 4), max(5, maxx // 2))
        x = rng.randint(0, max(0, maxx - w - 1))
        dx = rng.choice((-2, -1, 1, 2))
        a = variants[rng.randrange(len(variants))]
        for ry in range(y, min(y + h, maxy - 1)):
            line = "".join(rng.choice(ticks) for _ in range(w))
            _puts(stdscr, ry, x + dx, line, a)


# ── 7. idle circuit-pipes screensaver (v3.12, wave-2 #3) ─────────────────

# box-drawing join glyphs keyed by (prev_dir, next_dir)
_PIPE_JOINS = {
    ("r", "r"): "─", ("l", "l"): "─", ("u", "u"): "│", ("d", "d"): "│",
    ("r", "d"): "┐", ("d", "l"): "┘", ("l", "u"): "┌", ("u", "r"): "┌",
    ("d", "r"): "└", ("r", "u"): "┘", ("u", "l"): "┐", ("l", "d"): "└",
    ("d", "d"): "│", ("u", "u"): "│",
}
_PIPE_DIRS = {"r": (0, 1), "l": (0, -1), "u": (-1, 0), "d": (1, 0)}


class CircuitPipes:
    """pipes.sh-style circuit traces that grow while the TUI idles.

    Stateful: call .tick(stdscr, maxy, maxx) once per frame while idle.
    Walkers advance one cell every few frames, turning at random with a
    bias toward straight runs (reads as PCB traces, not noise). Old traces
    fade by age. Any keypress → caller resets via .reset().
    """

    def __init__(self, max_walkers=5, fade_age=220):
        self.max_walkers = max_walkers
        self.fade_age = fade_age
        self.reset()

    def reset(self):
        self.cells = {}      # (y, x) -> (char, born_frame)
        self.walkers = []    # [y, x, dir]
        self.frame = 0
        self._rng = random.Random()

    def tick(self, stdscr, maxy, maxx):
        if maxy < 6 or maxx < 10:
            return
        self.frame += 1
        rng = self._rng
        dim = _A("chrome")
        mid = _A("muted")
        bright = _A("primary")

        # spawn walkers up to capacity
        while len(self.walkers) < self.max_walkers:
            self.walkers.append([
                rng.randrange(1, maxy - 1),
                rng.randrange(1, maxx - 1),
                rng.choice("rlud"),
            ])

        # advance every 2nd frame (slow, ambient growth)
        if self.frame % 2 == 0:
            for w in self.walkers:
                y, x, d = w
                dy, dx = _PIPE_DIRS[d]
                ny, nx = y + dy, x + dx
                # bounce off edges / occasionally turn
                if not (1 <= ny < maxy - 1 and 1 <= nx < maxx - 1):
                    d = rng.choice([k for k in "rlud" if k != d])
                    w[2] = d
                    continue
                if rng.random() < 0.22:
                    nd = rng.choice("rlud")
                    ch = _PIPE_JOINS.get((d, nd), "┼")
                    self.cells[(y, x)] = (ch, self.frame)
                    w[2] = nd
                else:
                    ch = "─" if d in "rl" else "│"
                    self.cells[(y, x)] = (ch, self.frame)
                w[0], w[1] = ny, nx

        # draw: age-based fade (fresh = bright persona, old = dim chrome)
        dead = []
        for (y, x), (ch, born) in self.cells.items():
            age = self.frame - born
            if age > self.fade_age:
                dead.append((y, x))
                continue
            if age < 12:
                a = bright
            elif age < self.fade_age // 2:
                a = mid
            else:
                a = dim
            _puts(stdscr, y, x, ch, a)
        for k in dead:
            del self.cells[k]

        # walker heads glow
        for y, x, _d in self.walkers:
            _puts(stdscr, y, x, "●", bright | curses.A_BOLD)


# ── 8. Lorenz attractor "deep thought" (v3.13, wave-2 #5) ────────────────

class LorenzThought:
    """A slowly rotating Lorenz strange-attractor with a fading trail.

    Rendered while the AI is thinking — generative math instead of a
    spinner. Stateful: call .tick(stdscr, cx, cy, scale) once per frame.
    Integrates the classic Lorenz system (σ=10, ρ=28, β=8/3) a few RK-ish
    Euler substeps per frame, keeps a ring-buffer of recent 3D points,
    rotates them about the vertical axis by a slow phase, projects to 2D
    (x, z) with a mild perspective divide, and draws the trail with
    age-based brightness (head bright persona → tail dim).
    """

    SIGMA = 10.0
    RHO = 28.0
    BETA = 8.0 / 3.0

    def __init__(self, trail=90):
        self.trail = trail
        self.reset()

    def reset(self):
        # start near (but not on) the attractor so it blooms outward
        self.x, self.y, self.z = 0.1, 0.0, 0.0
        self.pts = []          # ring buffer of (x, y, z)
        self.phase = 0.0       # slow rotation about vertical (y) axis

    def _step(self, dt):
        x, y, z = self.x, self.y, self.z
        dx = self.SIGMA * (y - x)
        dy = x * (self.RHO - z) - y
        dz = x * y - self.BETA * z
        self.x += dx * dt
        self.y += dy * dt
        self.z += dz * dt

    def tick(self, stdscr, cx, cy, scale, dt=0.006, substeps=6):
        for _ in range(substeps):
            self._step(dt)
        self.pts.append((self.x, self.y, self.z))
        if len(self.pts) > self.trail:
            self.pts.pop(0)
        self.phase += 0.012     # slow yaw

        bright = _A("thinking", curses.A_BOLD)
        mid = _A("thinking")
        dim = _A("chrome")
        cos_p, sin_p = math.cos(self.phase), math.sin(self.phase)
        n = len(self.pts)
        for i, (px, py, pz) in enumerate(self.pts):
            # center z around the attractor mean (~25) for a balanced frame
            zx, zy, zz = px, py, pz - 25.0
            # rotate about the vertical (zy) axis
            rx = zx * cos_p - zy * sin_p
            ry = zx * sin_p + zy * cos_p
            # mild perspective: nearer (larger ry) → slightly bigger
            persp = 1.0 / (1.0 + 0.012 * (ry + 20.0))
            sx = int(cx + rx * scale * persp)
            sy = int(cy + zz * scale * 0.5 * persp)   # squash vertical
            age = (n - 1 - i) / max(1, n - 1)          # 0=head … 1=tail
            if age < 0.15:
                a, ch = bright, "●"
            elif age < 0.5:
                a, ch = mid, "·"
            else:
                a, ch = dim, "·"
            _puts(stdscr, sy, sx, ch, a)


# ── 9. parallax starfield drift (v3.15, wave-2 #8) ───────────────────────

class Starfield:
    """Three-depth parallax starfield drifting slowly leftward.

    N stars as (x, y, z); per tick x -= speed/z, wrap at edges. Nearer
    stars (small z) are brighter and faster. Drawn as ·/+ into whatever
    region the caller gives — panels painted afterwards simply overwrite,
    so stars only survive in the gaps (keylines, reactor voids, chrome),
    which makes the black glass feel deep instead of empty.

    v4.0 (wave-4 #1): stars now TWINKLE — each carries a phase offset and
    its glyph/brightness breathes on a slow sine, so near stars pulse
    between + and ✦. Occasionally a SHOOTING STAR streaks diagonally with
    a fading tail: rare, fast, gone in ~1s — a wish, not wallpaper.
    """

    def __init__(self, n=60, seed=None):
        self.n = n
        self._rng = random.Random(seed)
        self.stars = []
        self._w = 0
        self._h = 0
        self._t = 0.0
        self.meteors = []          # active shooting stars
        self.constellations = []   # active star-links (v4.4)
        self._const_cd = 0.0       # cooldown before next link forms

    def _seed(self, w, h):
        self._w, self._h = w, h
        self.stars = []
        for _ in range(self.n):
            self.stars.append([
                self._rng.uniform(0, w),          # x
                self._rng.uniform(0, h),          # y
                self._rng.uniform(1.0, 3.0),      # z depth 1(near)..3(far)
                self._rng.uniform(0, 6.283),      # twinkle phase
            ])

    def _spawn_meteor(self):
        """Launch a shooting star from a random top-ish point, heading
        down-right at ~45°. Lifetime ~0.8-1.2s."""
        m = {
            "x": self._rng.uniform(self._w * 0.15, self._w * 0.85),
            "y": self._rng.uniform(0, self._h * 0.35),
            "vx": self._rng.uniform(1.6, 2.6),
            "vy": self._rng.uniform(0.5, 0.9),
            "life": self._rng.uniform(0.8, 1.2),
            "age": 0.0,
        }
        self.meteors.append(m)

    def tick(self, stdscr, y0, x0, h, w, dt=0.05):
        if h < 3 or w < 10:
            return
        if not self.stars or self._w != w or self._h != h:
            self._seed(w, h)
        self._t += dt
        near = _A("text")
        near_bright = _A("text", curses.A_BOLD)   # bold twinkle peak
        mid = _A("muted")
        far = _A("chrome")
        for s in self.stars:
            x, y, z, ph = s
            x -= 0.35 / z                    # nearer = faster drift
            if x < 0:
                x = w - 0.01
                y = self._rng.uniform(0, h)
            s[0], s[1] = x, y
            sx, sy = x0 + int(x), y0 + int(y)
            # twinkle: slow sine per star; only near/mid stars shimmer
            tw = math.sin(self._t * (1.4 / z) + ph)
            if z < 1.7:
                if tw > 0.86:                # peak flash → sparkle glyph
                    _puts(stdscr, sy, sx, "✦", near_bright)
                elif tw > -0.4:
                    _puts(stdscr, sy, sx, "+", near)
                # trough: skip entirely (star "goes out")
            elif z < 2.4:
                if tw > 0.9:
                    _puts(stdscr, sy, sx, "✧", mid)
                elif tw > -0.6:
                    _puts(stdscr, sy, sx, "·", mid)
            else:
                _puts(stdscr, sy, sx, "·", far)
        # shooting stars: rare spawn, fast diagonal streak with fading tail
        if self._rng.random() < 0.006 and len(self.meteors) < 2:
            self._spawn_meteor()
        alive = []
        for m in self.meteors:
            m["age"] += dt
            if m["age"] >= m["life"]:
                continue
            m["x"] += m["vx"]
            m["y"] += m["vy"]
            if m["x"] >= w or m["y"] >= h:
                continue
            alive.append(m)
            fade = 1.0 - (m["age"] / m["life"])
            hx, hy = x0 + int(m["x"]), y0 + int(m["y"])
            _puts(stdscr, hy, hx, "✦", near_bright)
            # tail: 4 fading dots back along the path
            for k in range(1, 5):
                tx = hx - int(m["vx"] * k * 0.7)
                ty = hy - int(m["vy"] * k * 0.7)
                if 0 <= tx - x0 < w and 0 <= ty - y0 < h and fade > k * 0.18:
                    _puts(stdscr, ty, tx, "·", mid if k < 3 else far)
        self.meteors = alive
        # v4.4: constellation links — occasionally two nearby stars connect
        # with a faint dotted line that forms, holds, then fades (~3s).
        # Dreamy, rare (one at a time), and only between near/mid stars.
        self._const_cd -= dt
        if self._const_cd <= 0 and not self.constellations and len(self.stars) > 8:
            self._const_cd = self._rng.uniform(6.0, 12.0)
            # pick two stars within ~14 cells of each other
            cands = [s for s in self.stars if s[2] < 2.4]
            if len(cands) >= 2:
                a = self._rng.choice(cands)
                best, bestd = None, 1e9
                for b in cands:
                    if b is a:
                        continue
                    d = abs(a[0] - b[0]) + abs(a[1] - b[1])
                    if 4.0 < d < 14.0 and d < bestd:
                        best, bestd = b, d
                if best is not None:
                    self.constellations.append({
                        "a": a, "b": best, "age": 0.0,
                        "life": self._rng.uniform(2.5, 3.5),
                    })
        alive_c = []
        for c in self.constellations:
            c["age"] += dt
            if c["age"] >= c["life"]:
                continue
            a, b = c["a"], c["b"]
            # envelope: fade in 20%, hold, fade out 30%
            p = c["age"] / c["life"]
            if p < 0.2:
                vis = p / 0.2
            elif p > 0.7:
                vis = (1.0 - p) / 0.3
            else:
                vis = 1.0
            # dotted line between the two stars (Bresenham-ish sampling)
            steps = int(max(abs(a[0] - b[0]), abs(a[1] - b[1])) * 1.5) + 1
            drawn = 0
            for i in range(1, steps):
                if drawn >= 12:                    # keep it sparse
                    break
                fx_ = a[0] + (b[0] - a[0]) * i / steps
                fy_ = a[1] + (b[1] - a[1]) * i / steps
                if i % 2 == 0:                     # dotted, not solid
                    continue
                if vis > 0.5:
                    _puts(stdscr, y0 + int(fy_), x0 + int(fx_), "·", far)
                    drawn += 1
            alive_c.append(c)
        self.constellations = alive_c


# ── 10. aurora wash (v3.16, wave-2 #6) ───────────────────────────────────

class AuroraWash:
    """A very slow sine-interference plasma, persona-tinted, drawn as the
    deepest backdrop layer so frosted-glass panels sit over living light.

    Evaluates sin(ax+φ1)+sin(by+φ2)+sin((x+y)·t) on a grid ~4× coarser
    than the cell grid, maps the sum to a few brightness steps, and draws
    half-block columns (▀) with the persona primary at A_DIM so amplitude
    stays tiny and text contrast survives. Only re-evaluates every few
    frames (it's meant to drift at ~8fps, not 20). Panels painted later
    overwrite it, so it only glows in the gaps — atmosphere, not clutter.
    """

    def __init__(self, coarse=4):
        self.coarse = coarse
        self._frame = 0
        self._every = 3          # re-evaluate every N frames (~7fps at 20fps)

    def tick(self, stdscr, y0, x0, h, w, t):
        if h < 4 or w < 12:
            return
        self._frame += 1
        if self._frame % self._every != 0:
            return
        dim = _A("primary", curses.A_DIM)
        faint = _A("chrome", curses.A_DIM)
        c = self.coarse
        ph1, ph2 = t * 0.35, t * 0.22
        rows = h // c
        cols = w // c
        # per coarse row: classify each coarse column into a band, then blit
        # maximal horizontal runs (one addstr per run, upscaled to c rows).
        # Thresholds are set HIGH on purpose: only the bright interference
        # peaks render, so the aurora reads as thin drifting ribbons over an
        # otherwise empty sky — "barely-there", never a full-screen fill
        # (that would drown the starfield and read as clutter).
        for gy in range(rows):
            bands = []
            for gx in range(cols):
                v = (math.sin(gx * 0.7 + ph1)
                     + math.sin(gy * 0.9 + ph2)
                     + math.sin((gx + gy) * 0.4 + t * 0.15))
                if v > 2.0:
                    bands.append(("▓", dim))      # ribbon core
                elif v > 1.4:
                    bands.append(("▒", faint))    # ribbon edge
                else:
                    bands.append(None)            # empty sky → depth
            # run-length encode and blit
            gx = 0
            while gx < cols:
                band = bands[gx]
                if band is None:
                    gx += 1
                    continue
                gx2 = gx
                while gx2 < cols and bands[gx2] == band:
                    gx2 += 1
                ch, a = band
                seg = ch * ((gx2 - gx) * c)
                for dy in range(c):
                    _puts(stdscr, y0 + gy * c + dy, x0 + gx * c, seg, a)
                gx = gx2


# ── 12. Lumi — tiny light-spirit companion (v4.1, wave-4 #2) ───────────

class Lumi:
    """A 2-row light-spirit that lives on the glass and reacts to the
    voice loop's state — the HUD's mascot.

    States (mapped from the voice stage):
      IDLE      → sleeps: closed eyes, slow bob, drifting 'z'
      LISTENING → perks up: wide eyes, '!' antenna, quick bob
      THINKING  → focuses: flat mouth, an orbiting ✦ spark above
      SPEAKING  → happy: bounce to a beat, ♪ notes
      ERROR     → dizzy: ×_× with a small ✕

    Persona flavor: moonlight is a soft crescent spirit (‿ curves, ✧
    sparkles); zero_two is a magenta imp — heart eyes while speaking,
    a '~' antenna. Kept to ~9×2 cells: a sticker on the glass, never
    clutter. Sparkles twinkle around her while she's awake.
    """

    W = 9   # sprite width
    H = 2   # sprite rows

    def __init__(self, seed=None):
        self._rng = random.Random(seed)
        self._t = 0.0
        self._sparkles = []       # (dx, dy, age)

    def _face(self, stage, persona):
        """Return (top_row, face_row) strings for stage+persona."""
        zt = persona == "zero_two"
        if stage == "LISTENING":
            top = "  !  " if not zt else "  ~  "
            face = "( ° ▽ ° )"
        elif stage == "THINKING":
            top = "  ✦  "
            face = "( · _ · )" if not zt else "( · ω · )"
        elif stage == "SPEAKING":
            top = "  ♪  "
            face = "( ^ ▽ ^ )" if not zt else "( ♥ ▽ ♥ )"
        elif stage == "ERROR":
            top = "  ✕  "
            face = "( × _ × )"
        else:                                   # IDLE → asleep
            top = "  z  "
            face = "( - ‿ - )" if not zt else "( - ω - )"
        return top, face

    def tick(self, stdscr, y, x, stage, persona, dt=0.05, a=None):
        """Draw Lumi anchored at (y, x) = top-left of her 2×9 cell.

        `a` is the app's attr helper (name, extra) → curses attr.
        Best-effort: any draw failure is swallowed by _puts.
        """
        self._t += dt
        if a is None:
            a = lambda name, extra=0: _A(name, extra)
        sleeping = stage == "IDLE"
        # bob: slow breathe while asleep, lively otherwise; speak = bounce
        if stage == "SPEAKING":
            bob = int(abs(math.sin(self._t * 6.0)) * 1.6)
        elif sleeping:
            bob = int((math.sin(self._t * 0.8) + 1) * 0.49)
        else:
            bob = int((math.sin(self._t * 2.2) + 1) * 0.99)
        top, face = self._face(stage, persona)
        primary = a("primary", curses.A_BOLD)
        soft = a("muted")
        # antenna / mood row (dimmer), then the face (persona-bright)
        _puts(stdscr, y - bob, x + 2, top.strip(), soft)
        _puts(stdscr, y + 1 - bob, x, face, primary)
        # orbiting spark for thinking: circles above her head
        if stage == "THINKING":
            ang = self._t * 3.0
            ox = x + 4 + int(math.cos(ang) * 3)
            oy = y - 1 - bob + int(math.sin(ang) * 0.6)
            _puts(stdscr, oy, ox, "✦", primary)
        # ambient sparkles while awake — spawn near her, drift up, fade
        if not sleeping and self._rng.random() < 0.15 and len(self._sparkles) < 4:
            self._sparkles.append([
                self._rng.randint(0, self.W - 1),
                self._rng.randint(-1, 1),
                0.0,
            ])
        alive = []
        for sp in self._sparkles:
            sp[2] += dt
            if sp[2] > 0.9:
                continue
            alive.append(sp)
            sx = x + sp[0]
            sy = y + sp[1] - int(sp[2] * 3)      # drift upward as they age
            glyph = "✧" if sp[2] < 0.45 else "·"
            _puts(stdscr, sy, sx, glyph, soft)
        self._sparkles = alive
