"""Braille + block widgets for TUI v3 (Jarvis/Ultron HUD style).

All widgets draw into a curses window with absolute coords. Braille chars
give 2×4 sub-cell resolution for smooth arcs/waves.
"""
import math
import time

# Braille dot offsets: char U+2800 + bits. Column-major dot numbering:
#   dot layout (x,y): (0,0)=0x01 (0,1)=0x02 (0,2)=0x04 (1,0)=0x08
#                     (0,3)=0x10 (1,1)=0x20 (1,2)=0x40 (1,3)=0x80
_DOT = [
    [0x01, 0x08],
    [0x02, 0x20],
    [0x04, 0x40],
    [0x10, 0x80],
]


class BrailleGrid:
    """Accumulates dots over a cell region, then blits braille chars."""

    def __init__(self, win, x0, y0, cols, rows):
        self.win = win
        self.x0, self.y0 = x0, y0
        self.cols, self.rows = cols, rows
        self.px = cols * 2
        self.py = rows * 4
        self.grid = [[0] * cols for _ in range(rows)]

    def set(self, px, py):
        if 0 <= px < self.px and 0 <= py < self.py:
            cx, cy = px // 2, py // 4
            self.grid[cy][cx] |= _DOT[py % 4][px % 2]

    def clear(self):
        self.grid = [[0] * self.cols for _ in range(self.rows)]

    def blit(self, attr):
        for cy in range(self.rows):
            for cx in range(self.cols):
                bits = self.grid[cy][cx]
                ch = chr(0x2800 + bits)
                try:
                    self.win.addch(self.y0 + cy, self.x0 + cx, ch, attr)
                except Exception:
                    pass


def arc_reactor(win, cx, cy, radius, t, energy=0.0, stage="IDLE", attr=0, dim_attr=0):
    """Central rotating HUD ring. radius in braille sub-pixels.

    Draws: outer dashed ring (rotating), inner solid ring, sweeping arc
    whose length follows `energy`, and a pulsing core.
    """
    maxy, maxx = win.getmaxyx()
    # bounding box in cells
    cols = radius // 2 + 2
    rows = radius // 4 + 2
    x0 = cx - cols // 2
    y0 = cy - rows // 2
    if x0 < 0 or y0 < 0 or y0 + rows >= maxy or x0 + cols >= maxx:
        return
    g = BrailleGrid(win, x0, y0, cols, rows)
    pcx = g.px / 2.0
    pcy = g.py / 2.0

    # outer dashed ring — rotates with t
    dash = 6
    n = 90
    for i in range(n):
        a = (i / n) * 2 * math.pi + t * 0.6
        if (i % dash) < dash - 2:
            x = pcx + math.cos(a) * radius
            y = pcy + math.sin(a) * radius * 0.5  # cells are 2:1 aspect
            g.set(int(x), int(y))

    # inner ring
    r2 = radius * 0.62
    for i in range(72):
        a = (i / 72) * 2 * math.pi - t * 0.9
        x = pcx + math.cos(a) * r2
        y = pcy + math.sin(a) * r2 * 0.5
        g.set(int(x), int(y))

    # energy sweep arc (bright) — length scales with energy
    sweep = 0.25 + energy * 1.5
    g2 = BrailleGrid(win, x0, y0, cols, rows)
    r3 = radius * 0.82
    for i in range(40):
        a = t * 1.8 + (i / 40) * sweep
        x = pcx + math.cos(a) * r3
        y = pcy + math.sin(a) * r3 * 0.5
        g2.set(int(x), int(y))

    # core pulse
    pulse = 0.5 + 0.5 * math.sin(t * 3.0)
    cr = radius * 0.18 * (0.6 + 0.4 * pulse + energy * 0.5)
    for i in range(24):
        a = (i / 24) * 2 * math.pi
        x = pcx + math.cos(a) * cr
        y = pcy + math.sin(a) * cr * 0.5
        g2.set(int(x), int(y))

    g.blit(dim_attr)
    g2.blit(attr)


def shockwave_ring(win, cx, cy, progress, max_radius, attr=0):
    """Expanding thin braille ring (v3.8). progress 0..1, radius grows
    core→max_radius; drawn sparse (every 2nd point) so it reads as a
    ripple, not a solid disc. Caller picks a dimming attr as it fades."""
    maxy, maxx = win.getmaxyx()
    radius = max(2.0, max_radius * progress)
    cols = int(max_radius) // 2 + 3
    rows = int(max_radius) // 4 + 3
    x0 = cx - cols // 2
    y0 = cy - rows // 2
    if x0 < 0 or y0 < 0 or y0 + rows >= maxy or x0 + cols >= maxx:
        return
    g = BrailleGrid(win, x0, y0, cols, rows)
    pcx = g.px / 2.0
    pcy = g.py / 2.0
    n = 64
    for i in range(0, n, 2):                    # sparse ripple
        a = (i / n) * 2 * math.pi
        x = pcx + math.cos(a) * radius
        y = pcy + math.sin(a) * radius * 0.5    # 2:1 cell aspect
        g.set(int(x), int(y))
    g.blit(attr)


def focus_ring(win, cx, cy, radius, frac, attr=0, dim_attr=0):
    """Countdown ring for Focus Protocol (v3.22, wave-3 #4).

    frac = remaining fraction 1.0→0.0. Draws a full dim track ring plus a
    bright arc covering `frac` of the circle, starting at 12 o'clock and
    sweeping clockwise. Braille sub-pixel resolution, 2:1 cell aspect.
    """
    maxy, maxx = win.getmaxyx()
    radius = max(2.0, float(radius))
    cols = int(radius) // 2 + 4
    rows = int(radius) // 4 + 4
    x0 = cx - cols // 2
    y0 = cy - rows // 2
    if x0 < 0 or y0 < 0 or y0 + rows >= maxy or x0 + cols >= maxx:
        return
    g = BrailleGrid(win, x0, y0, cols, rows)
    pcx = g.px / 2.0
    pcy = g.py / 2.0
    n = 96
    # dim track (full circle)
    track = BrailleGrid(win, x0, y0, cols, rows)
    for i in range(n):
        a = (i / n) * 2 * math.pi - math.pi / 2   # start at 12 o'clock
        x = pcx + math.cos(a) * radius
        y = pcy + math.sin(a) * radius * 0.5
        track.set(int(x), int(y))
    track.blit(dim_attr)
    # bright remaining-time arc
    m = max(1, int(n * max(0.0, min(1.0, frac))))
    for i in range(m):
        a = (i / n) * 2 * math.pi - math.pi / 2
        x = pcx + math.cos(a) * radius
        y = pcy + math.sin(a) * radius * 0.5
        g.set(int(x), int(y))
    g.blit(attr)


def sparkline(win, x, y, width, values, vmax=None, attr=0, fill=False):
    """Block sparkline (▁▂▃▄▅▆▇█) across `width` cells."""
    if not values:
        return
    ticks = "▁▂▃▄▅▆▇█"
    vals = values[-width:]
    vmax = vmax or max(max(vals), 1e-6)
    # pad left if fewer than width
    pad = width - len(vals)
    for i in range(width):
        if i < pad:
            ch = " "
        else:
            v = vals[i - pad]
            idx = int((v / vmax) * 7)
            idx = max(0, min(7, idx))
            ch = ticks[idx]
        try:
            win.addch(y, x + i, ch, attr)
        except Exception:
            pass


def braille_wave(win, x, y, width, height_cells, values, t=0.0, attr=0):
    """Smooth waveform in braille over width×height_cells region."""
    if width < 2 or height_cells < 1:
        return
    g = BrailleGrid(win, x, y, width, height_cells)
    n = g.px
    vals = values[-n:] if values else []
    mid = g.py / 2.0
    for i in range(n):
        if i < len(vals):
            v = vals[i]
        else:
            v = 0.0
        # map v (0..1) to displacement
        dy = int(mid + (v - 0.5) * (g.py - 2) * 0.9)
        g.set(i, max(0, min(g.py - 1, dy)))
    g.blit(attr)


def hbar(win, x, y, width, pct, attr=0, dim_attr=0, label=""):
    """Horizontal bar gauge with optional inline label."""
    pct = max(0.0, min(1.0, pct))
    filled = int(width * pct)
    try:
        win.addstr(y, x, "█" * filled, attr)
        if filled < width:
            win.addstr(y, x + filled, "░" * (width - filled), dim_attr)
        if label:
            win.addstr(y, x + width + 1, label, dim_attr)
    except Exception:
        pass


def vu_meter(win, x, y, width, level, peak, attrs, dim_attr=0):
    """Studio LED VU meter (v3.10). Segmented bar with green→amber→red
    zones and a peak-hold marker. attrs = (green, amber, red) curses attrs.
    level/peak are 0..1. Reads like a hardware console meter, not a bar."""
    level = max(0.0, min(1.0, level))
    peak = max(0.0, min(1.0, peak))
    segs = max(4, width)
    lit = int(segs * level)
    peak_idx = int(segs * peak)
    green, amber, red = attrs
    # zone boundaries (fractions of full scale)
    amber_at = int(segs * 0.70)
    red_at = int(segs * 0.88)
    buf = []
    for i in range(segs):
        if i < lit:
            attr = green if i < amber_at else (amber if i < red_at else red)
            buf.append(("█", attr))
        elif i == peak_idx and peak > level + 0.02:
            buf.append(("▏", red if i >= red_at else amber))  # peak-hold tick
        else:
            buf.append(("·", dim_attr))
    for i, (ch, attr) in enumerate(buf):
        try:
            win.addch(y, x + i, ch, attr)
        except Exception:
            pass


def spectrum_bars(win, x, y, width, height, bars, attr=0, dim_attr=0):
    """FFT spectrum analyzer (v3.14, wave-2 #2). Vertical bars from a list
    of 0..1 heights, one column per bar, drawn bottom-up with block glyphs.
    Peak caps (▔) sit above each bar. Degrades to a flat baseline if bars
    is empty. Fits `width`×`height`; bars are spaced 1 cell apart."""
    if width < 3 or height < 2:
        return
    n = len(bars)
    if n == 0:
        # idle baseline
        try:
            win.addstr(y + height - 1, x, "▁" * min(width, 40), dim_attr)
        except Exception:
            pass
        return
    # map bars into the available width (1 col each, skip if too many)
    step = max(1, n // max(1, width))
    cols = []
    for i in range(0, n, step):
        cols.append(bars[i])
        if len(cols) >= width:
            break
    blocks = " ▁▂▃▄▅▆▇█"
    for cx, v in enumerate(cols):
        v = max(0.0, min(1.0, v))
        full = int(v * height)
        col_x = x + cx
        # draw from the bottom up
        for row in range(height):
            from_bottom = height - 1 - row
            if from_bottom < full:
                ch = "█"
            elif from_bottom == full and v > 0.02:
                ch = "▔"   # peak cap
            else:
                ch = " "
            if ch != " ":
                try:
                    win.addch(y + row, col_x, ch, attr if ch == "█" else dim_attr)
                except Exception:
                    pass


def radial_gauge(win, cx, cy, radius, pct, t=0.0, attr=0, dim_attr=0):
    """Small arc gauge (for GPU/RAM/VRAM) drawn in braille."""
    cols = radius // 2 + 2
    rows = radius // 4 + 2
    x0 = cx - cols // 2
    y0 = cy - rows // 2
    maxy, maxx = win.getmaxyx()
    if x0 < 0 or y0 < 0 or y0 + rows >= maxy or x0 + cols >= maxx:
        return
    g = BrailleGrid(win, x0, y0, cols, rows)
    g2 = BrailleGrid(win, x0, y0, cols, rows)
    pcx, pcy = g.px / 2.0, g.py / 2.0
    # background arc: 135° → 405° (270° sweep)
    a0 = math.radians(135)
    sweep = math.radians(270)
    for i in range(48):
        a = a0 + (i / 48) * sweep
        x = pcx + math.cos(a) * radius
        y = pcy + math.sin(a) * radius * 0.5
        g.set(int(x), int(y))
    # filled portion
    n_fill = int(48 * max(0.0, min(1.0, pct)))
    for i in range(n_fill):
        a = a0 + (i / 48) * sweep
        x = pcx + math.cos(a) * radius
        y = pcy + math.sin(a) * radius * 0.5
        g2.set(int(x), int(y))
    g.blit(dim_attr)
    g2.blit(attr)


def frame(win, x, y, w, h, title="", attr=0, title_attr=None, heavy=False,
          rounded=False):
    """Draw a panel frame. heavy uses double-line corners for the HUD;
    rounded uses arc corners (╭╮╰╯) for the v3.4 glass look."""
    if w < 2 or h < 2:
        return
    if heavy:
        tl, tr, bl, br = "╔", "╗", "╚", "╝"
        hh, hv = "═", "║"
    elif rounded:
        tl, tr, bl, br = "╭", "╮", "╰", "╯"
        hh, hv = "─", "│"
    else:
        tl, tr, bl, br = "┌", "┐", "└", "┘"
        hh, hv = "─", "│"
    title_attr = title_attr or attr
    try:
        win.addstr(y, x, tl, attr)
        win.addstr(y, x + 1, hh * (w - 2), attr)
        win.addstr(y, x + w - 1, tr, attr)
        for r in range(1, h - 1):
            win.addstr(y + r, x, hv, attr)
            try:
                win.addstr(y + r, x + w - 1, hv, attr)
            except Exception:
                pass
        win.addstr(y + h - 1, x, bl, attr)
        win.addstr(y + h - 1, x + 1, hh * (w - 2), attr)
        try:
            win.addstr(y + h - 1, x + w - 1, br, attr)
        except Exception:
            pass   # bottom-right cell raises when the frame is full-screen
        if title:
            label = f" {title} "
            if len(label) <= w - 2:
                win.addstr(y, x + 2, label, title_attr)
    except Exception:
        pass


def text(win, y, x, s, attr=0, maxw=None):
    """Safe addstr with width clamp."""
    if maxw is not None:
        s = s[:maxw]
    try:
        win.addstr(y, x, s, attr)
    except Exception:
        pass


def heatmap_bars(win, x, y, w, h, values, vmax=None, level_attrs=None):
    """Half-block latency heatmap (v3.3, research #5 — ratatui HalfBlock).

    Each column = one sample; vertical resolution is doubled via ▄/█ so the
    result reads like thermal imaging, not text. Column color comes from a
    4-step ramp (cool→hot) passed as level_attrs [ok, primary, warn, crit].
    Draws bottom-up; no-op on tiny regions.
    """
    if w < 2 or h < 1 or not values:
        return
    if level_attrs is None:
        level_attrs = [0, 0, 0, 0]
    vals = values[-w:]
    vmax = vmax or max(max(vals), 1e-6)
    pad = w - len(vals)
    sub_h = h * 2                      # half-pixel rows
    for i, v in enumerate(vals):
        cx = x + pad + i
        frac = max(0.0, min(1.0, v / vmax))
        height = int(frac * sub_h)     # in half-pixels
        if height <= 0:
            continue
        # ramp: which heat level is this column
        lvl = 0 if frac < 0.4 else (1 if frac < 0.65 else (2 if frac < 0.85 else 3))
        attr = level_attrs[lvl]
        full = height // 2
        half = height % 2
        # full blocks from the bottom
        for b in range(full):
            try:
                win.addch(y + h - 1 - b, cx, "█", attr)
            except Exception:
                pass
        if half:
            try:
                win.addch(y + h - 1 - full, cx, "▄", attr)
            except Exception:
                pass


def hatch(win, x, y, w, h, attr=0, char="·", sparse=True):
    """Sparse hatch fill for standby/inactive regions (v3.7, research #9 —
    Textual 'hatch' style). Diagonal pattern reads as 'quiet texture', not
    clutter. sparse=True dots every other diagonal for extra restraint."""
    if w < 1 or h < 1:
        return
    for r in range(h):
        for c in range(w):
            d = (r + c) % 2
            if sparse and d != 0:
                continue
            try:
                win.addch(y + r, x + c, char, attr)
            except Exception:
                pass


def keyline(win, rects, attr=0):
    """Draw thin connector keylines BETWEEN sibling panel rects (v3.7,
    research #9 — Textual 'keyline'). rects: list of (y, x, w, h). Links
    each rect's mid-edge to the next with ─/│ hairlines in the gap, so
    panels read as one connected instrument cluster."""
    for i in range(len(rects) - 1):
        y0, x0, w0, h0 = rects[i]
        y1, x1, w1, h1 = rects[i + 1]
        # horizontal gap between right edge of A and left edge of B
        ax = x0 + w0
        bx = x1
        if bx > ax and y0 == y1:
            my = y0 + h0 // 2
            for c in range(ax, bx):
                try:
                    win.addch(my, c, "─", attr)
                except Exception:
                    pass
        else:
            # vertical gap
            ay = y0 + h0
            by = y1
            if by > ay:
                mx = x0 + w0 // 2
                for r in range(ay, by):
                    try:
                        win.addch(r, mx, "│", attr)
                    except Exception:
                        pass
