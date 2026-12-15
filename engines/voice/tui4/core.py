"""F1 living core — braille sphere (AGI rebuild §2), self-built widget.

Textual 0.89 ships no Canvas, so this is a Widget that renders braille
dot cells directly via render_line() — the cheapest path (no Rich
markup parse; spans only). One shape per voice state:

  idle      slow rotation, gentle breath, 3 orbit moons
  listening fast spin + sonar ripples + breath
  thinking  spiral twist + fast orbit swarm (8 moons)
  speaking  speech pulses + bright "mouth" band
  alert     chaotic jitter spin + double ripples
  offline   near-still, all-dim sphere

State params lerp toward targets (~150ms) so transitions glide. 30fps
cap; the app pauses the interval entirely when F1 is not the visible
page. All math is per-frame int/float on a ~700-point budget.
"""
from __future__ import annotations

import math
import os
import time

from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip
from textual.widget import Widget

# textual ≥8.2 _apply_opacity calls style.color on every segment — a
# style=None segment crashes the styles cache when opacity is 0.
_NULL_STYLE = Style()

# ══ braille machinery ═══════════════════════════════════════════════
# matrix[row 0..3][col 0..1] → bit  (Unicode braille dot order)
_BIT = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))

# palette slots per cell: 0 soft, 1 ring(body), 2 accent(feature),
# 3 dim(back/limb) — resolved against persona colors at render time.
_SOFT, _RING, _ACCENT, _DIM = 0, 1, 2, 3

# fibonacci point cloud (unit sphere), built once
def _cloud(n: int) -> list[tuple[float, float, float]]:
    pts = []
    golden = math.pi * (3 - math.sqrt(5))
    for i in range(n):
        y = 1 - 2 * i / (n - 1)
        r = math.sqrt(max(0.0, 1 - y * y))
        th = golden * i
        pts.append((r * math.cos(th), y, r * math.sin(th)))
    return pts

_POINTS = _cloud(2000)


def _lerp(a: float, b: float, k: float) -> float:
    return a + (b - a) * min(1.0, k)


class StateSpec:
    """Motion parameters for one voice state."""
    __slots__ = ("rot", "breath", "ripple", "spiral", "pulse", "chaos",
                 "dim_all", "moons")

    def __init__(self, rot=0.0, breath=0.0, ripple=0, spiral=0.0,
                 pulse=0.0, chaos=0.0, dim_all=0.0, moons=3):
        self.rot, self.breath = rot, breath
        self.ripple, self.spiral = ripple, spiral
        self.pulse, self.chaos = pulse, chaos
        self.dim_all, self.moons = dim_all, moons


SPECS = {
    "idle":      StateSpec(rot=0.55, breath=0.035, moons=3),
    "listening": StateSpec(rot=1.5, breath=0.06, ripple=2, moons=4),
    "hearing":   StateSpec(rot=2.2, breath=0.10, ripple=3, moons=5),
    "thinking":  StateSpec(rot=2.6, spiral=1.1, moons=8),
    "tool":      StateSpec(rot=3.1, spiral=-.8, ripple=1, moons=6),
    "speaking":  StateSpec(rot=0.8, pulse=0.9, moons=5),
    "alert":     StateSpec(rot=3.2, chaos=1.0, ripple=2, moons=6),
    "offline":   StateSpec(rot=0.04, dim_all=1.0, moons=1),
}


class BrailleCore(Widget):
    """The living core. feed() voice state; render_line does the rest."""

    DEFAULT_CSS = """
    BrailleCore { width: 1fr; height: 1fr; }
    """

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._state = "idle"
        import copy
        self._cur = copy.copy(SPECS["idle"])
        self._last_tick = None
        self._elapsed = 0.
        self._theta = 0.0
        self._timer = None
        # cell buffer: (cx, cy) -> (mask:int, slot:int)
        self._buf: dict[tuple[int, int], tuple[int, int]] = {}
        self._cols = 0
        self._rows = 0

    # ── public API ────────────────────────────────────────────────
    def feed(self, state: str) -> None:
        if state in SPECS and state != self._state:
            self._state = state
            if os.environ.get("TUI4_FROZEN") == "1" and self.display:
                self._frame(frozen=True)

    def resume(self) -> None:
        # P15: frozen mode (snapshot gate) never animates — dash's
        # page-show calls resume() explicitly, bypassing the on_mount
        # guard, so this is the real choke point.
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        if self._timer is None and self.is_running:
            self._timer = self.set_interval(1 / 30, self._tick)

    def halt(self) -> None:
        self._last_tick = None
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    def on_resize(self, event) -> None:
        # the frozen frame is painted after the layout: at mount the size
        # is still zero, so the sphere would be a 3x3 dot in the corner
        if os.environ.get("TUI4_FROZEN") == "1":
            try:
                self._frame(frozen=True)
            except Exception:
                pass
            self.refresh()

    def on_mount(self) -> None:
        # P15: TUI4_FROZEN=1 (snapshot gate) stops the 30fps core tick so
        # goldens are deterministic; regular runs keep the sphere alive.
        if os.environ.get("TUI4_FROZEN") == "1":
            # paint one deterministic sphere — without this the buffer
            # stays empty and the moon is invisible in the golden
            try:
                self._frame(frozen=True)
            except Exception:
                pass
            self.refresh()
            return
        self.resume()

    # ── frame ─────────────────────────────────────────────────────
    def _tick(self) -> None:
        if (not self.display or self.screen is not self.app.screen
                or getattr(self.app, "motion_paused", False)
                or any(not parent.display for parent in self.ancestors)):
            self._last_tick = None
            return
        self._frame()

    def _frame(self, frozen: bool = False) -> None:
        # the frozen frame pins t to 0 (and the rotation to 0) so the
        # golden is a pure function of the point cloud
        now = time.perf_counter()
        dt = 1/30 if self._last_tick is None else min(.085, max(0., now-self._last_tick))
        if not frozen:
            self._last_tick = now
            self._elapsed += dt
        t = 0. if frozen else self._elapsed
        tgt = SPECS[self._state]
        cur = self._cur
        k = 1. - math.exp(-dt/.134)
        for f in ("rot", "breath", "spiral", "pulse", "chaos", "dim_all"):
            setattr(cur, f, _lerp(getattr(cur, f), getattr(tgt, f), k))
        cur.ripple = tgt.ripple
        cur.moons = tgt.moons

        # rows are CELL rows, not dot rows: one cell row holds 4 dot rows
        # (gy>>2), so rows == height. The old `height // 4` divided twice
        # and squashed the sphere into the top sixth of the widget.
        # a braille cell is 2 dots wide × 4 tall: the dot space is
        # 2*width × 4*height. Halving the columns (the old maths) put the
        # sphere in the left quarter of the widget.
        cols = max(8, self.size.width)
        rows = max(1, self.size.height)
        self._cols, self._rows = cols, rows
        self._buf.clear()

        # breathing radius + speaking pulse
        r = 1.0 + cur.breath * math.sin(2 * math.pi * 0.45 * t)
        if cur.pulse > 0.01:
            r += cur.pulse * 0.09 * max(
                0.0, math.sin(2 * math.pi * 3.2 * t))
        dw = cols * 2                       # dot-space dims
        dh = rows * 4
        rad = 0.46 * min(dw, dh) * r
        cx, cy = dw / 2 - 0.5, dh / 2 - 0.5  # dot-space center

        tilt = 0.32
        sin_t, cos_t = math.sin(tilt), math.cos(tilt)
        theta = self._theta = (0.0 if frozen
                               else self._theta + cur.rot * dt)

        def put(gx: float, gy: float, slot: int) -> None:
            gxi, gyi = int(gx), int(gy)
            if gxi < 0 or gyi < 0 or gxi >= dw or gyi >= dh:
                return
            cxi, cyi = gxi >> 1, gyi >> 2
            bit = _BIT[gyi & 3][gxi & 1]
            old = self._buf.get((cxi, cyi))
            mask = (old[0] if old else 0) | bit
            # front-most slot wins for color
            self._buf[(cxi, cyi)] = (
                mask, slot if old is None or slot != _DIM else old[1])

        # sphere points
        for i, (px, py, pz) in enumerate(_POINTS):
            ang = math.atan2(pz, px) + theta + cur.spiral * py
            if cur.chaos > 0.01:
                ang += cur.chaos * 0.12 * math.sin(t * 31 + i * 1.7)
            rad_p = math.hypot(px, pz)
            x = rad_p * math.cos(ang)
            z = rad_p * math.sin(ang)
            y = py
            yt = y * cos_t - z * sin_t
            zt = y * sin_t + z * cos_t
            gx = cx + x * rad
            gy = cy - yt * rad
            if cur.dim_all > 0.5:
                slot = _DIM
            elif zt >= 0:
                # depth shading: brighter toward the silhouette edge
                edge = rad_p  # ~1 at limb
                slot = _ACCENT if edge > 0.94 else (
                    _SOFT if edge > 0.82 else _RING)
            else:
                slot = _DIM
            put(gx, gy, slot)

        # sonar ripples (listening/alert) — expanding arcs on z=0 plane
        for ring in range(cur.ripple):
            ph = (t * 0.7 + ring / max(1, cur.ripple)) % 1.0
            rr = rad * (1.06 + ph * 0.5)
            a = 0
            while a < 2 * math.pi:
                gx = cx + math.cos(a) * rr
                gy = cy - math.sin(a) * rr * 0.5
                put(gx, gy, _ACCENT if ph < 0.7 else _DIM)
                a += 0.09

        # orbit moons
        n = cur.moons
        for j in range(n):
            ma = t * (0.9 + 0.13 * j) + j * 2 * math.pi / n
            mx = math.cos(ma) * rad * 1.22
            mz = math.sin(ma)
            my = math.sin(ma * 0.7 + j) * rad * 0.18
            yt = my * cos_t - mz * sin_t
            gx = cx + mx
            gy = cy - yt
            put(gx, gy, _ACCENT if mz >= 0 else _DIM)

        self.refresh()

    # ── paint ─────────────────────────────────────────────────────
    def render_line(self, y: int) -> Strip:
        width = self.size.width
        if y >= self._rows:
            return Strip([Segment(" " * width, style=_NULL_STYLE)])
        text = []
        for cx in range(min(width, self._cols)):
            cell = self._buf.get((cx, y))
            if not cell or cell[0] == 0:
                text.append((" ", None))
            else:
                text.append((chr(0x2800 + cell[0]), cell[1]))
        from .theme import shell_pal
        from .persona import PERSONA
        ink = shell_pal(self.app)
        if ink["signature"]:
            colors = (ink["muted"], ink["cyan"], ink["pink"], ink["faint"])
        else:
            voice = PERSONA.colors()
            colors = (voice.soft, voice.ring, voice.accent, voice.dim)
        # coalesce runs of same slot into styled runs
        out: list[Segment] = []
        run: list[str] = []
        run_slot: int | None = None
        for ch, slot in text:
            if slot != run_slot and run:
                self._flush(out, run, run_slot, colors)
                run = []
            run_slot = slot
            run.append(ch)
        if run:
            self._flush(out, run, run_slot, colors)
        pad = width - len(text)
        if pad > 0:
            out.append(Segment(" " * pad, style=_NULL_STYLE))
        return Strip(out)

    @staticmethod
    def _flush(out: list[Segment], run: list[str], slot: int | None, colors) -> None:
        hx = colors[slot] if slot is not None else None
        # textual ≥8.2 _apply_opacity dereferences style.color on every
        # segment — a style=None segment crashes the render cache when the
        # widget opacity is 0 (2026-09-23 dash boot crash). Never emit None.
        out.append(Segment("".join(run),
                           style=Style(color=hx) if hx else _NULL_STYLE))
