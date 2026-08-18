"""Rendering primitives for the Visual Core.

Every primitive draws into a canvas (BrailleCanvas or HalfBlockCanvas)
in dot coordinates. Primitives are pure functions of (canvas, t, state)
so scenes can compose them freely.

Primitives: ring, arc, wave, particles, gauge, scanner, field, grid
"""

import math
import random


def ring(cv, cx, cy, r, t=0.0, dash=0.0, segments=64):
    """Circle outline. dash>0 → rotating dashed ring (scanner feel)."""
    for i in range(segments):
        a = 2 * math.pi * i / segments
        if dash > 0:
            phase = (i / segments + t * dash) % 1.0
            if phase > 0.6:
                continue
        cv.set_dot(cx + r * math.cos(a), cy + r * math.sin(a))


def arc(cv, cx, cy, r, a0, a1, segments=32):
    """Arc from angle a0 to a1 (radians)."""
    for i in range(segments + 1):
        a = a0 + (a1 - a0) * i / segments
        cv.set_dot(cx + r * math.cos(a), cy + r * math.sin(a))


def wave(cv, x0, x1, cy, amp, freq, t, thickness=1):
    """Sine wave — the voice signature. amp in dots, freq in cycles/width."""
    w = max(1, x1 - x0)
    for x in range(int(x0), int(x1) + 1):
        p = (x - x0) / w
        y = cy + amp * math.sin(2 * math.pi * (freq * p - t))
        for th in range(thickness):
            cv.set_dot(x, y + th)


def particles(cv, parts):
    """Draw particle list [(x, y), ...] — caller owns physics."""
    for x, y in parts:
        cv.set_dot(x, y)


class ParticleField:
    """Simple drifting particle system (ambient consciousness)."""

    def __init__(self, w, h, n=40, seed=7):
        self.w, self.h = w, h
        rng = random.Random(seed)
        self.parts = [[rng.uniform(0, w), rng.uniform(0, h),
                       rng.uniform(-2, 2), rng.uniform(-1.5, 1.5)]
                      for _ in range(n)]

    def step(self, dt, energy=0.3):
        """energy 0–1 scales drift speed (mic RMS / speaking state)."""
        speed = 0.5 + energy * 4.0
        for p in self.parts:
            p[0] += p[2] * speed * dt
            p[1] += p[3] * speed * dt
            if p[0] < 0 or p[0] >= self.w:
                p[2] = -p[2]
                p[0] = max(0, min(self.w - 1, p[0]))
            if p[1] < 0 or p[1] >= self.h:
                p[3] = -p[3]
                p[1] = max(0, min(self.h - 1, p[1]))

    def draw(self, cv):
        particles(cv, [(p[0], p[1]) for p in self.parts])


def gauge(cv, cx, cy, r, pct, t=0.0):
    """Radial gauge: ring + filled arc proportional to pct (0–1)."""
    ring(cv, cx, cy, r, t, dash=0.0)
    if pct and pct > 0:
        a0 = -math.pi / 2
        arc(cv, cx, cy, r - 2, a0, a0 + 2 * math.pi * max(0, min(1, pct)),
            segments=40)


def scanner(cv, cx, cy, r, t, sweep=0.25):
    """Radar sweep: rotating arc segment."""
    a = (t % 1.0) * 2 * math.pi
    arc(cv, cx, cy, r, a, a + 2 * math.pi * sweep, segments=16)
    # sweep trail fading inward
    for i in range(1, 4):
        rr = r - i * 2
        if rr > 2:
            arc(cv, cx, cy, rr, a - i * 0.15, a + 2 * math.pi * sweep * 0.5,
                segments=10)


def field(cv, x0, y0, x1, y1, t, density=0.15, seed=3):
    """Deterministic shimmering dot field (background texture)."""
    rng = random.Random(seed)
    n = int((x1 - x0) * (y1 - y0) * density / 8)
    for _ in range(n):
        x = rng.uniform(x0, x1)
        y = rng.uniform(y0, y1)
        # twinkle: only draw some dots, cycling with t
        if (rng.random() + t * 0.5) % 1.0 < 0.5:
            cv.set_dot(x, y)


def grid(cv, x0, y0, x1, y1, step=8):
    """Faint reference grid."""
    for x in range(int(x0), int(x1) + 1, step):
        cv.line(x, y0, x, y1)
    for y in range(int(y0), int(y1) + 1, step):
        cv.line(x0, y, x1, y)
