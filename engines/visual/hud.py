"""Reactive HUD overlay — telemetry drawn around the scene edges.

The HUD reacts to state: gauges brighten/fill as subsystems activate,
labels only appear when relevant. Data becomes visual behavior.

Layout (braille dot coordinates):
    top-left     — stage + persona
    top-right    — GPU / VRAM / RAM gauges
    bottom-left  — mic energy meter
    bottom-right — mode + health
"""

from . import primitives as P


def _hbar(cv, x, y, w, pct):
    """Tiny horizontal bar gauge in dot coordinates."""
    for i in range(int(w * max(0.0, min(1.0, pct)))):
        cv.set_dot(x + i, y)
        cv.set_dot(x + i, y + 1)


def draw(cv, t, state, persona):
    """Overlay HUD onto the canvas (call after scene.draw)."""
    w, h = cv.w, cv.h
    a = state.active

    # ── top-left: stage + persona ─────────────────────────
    # (text labels are drawn by the core app; HUD draws geometry only)
    # stage indicator: small arc that fills with activity
    P.arc(cv, 6, 6, 4, -3.14, -3.14 + 6.28 * (0.25 + state.energy * 0.75),
          segments=12)

    # ── top-right: GPU / VRAM / RAM / SWAP gauges ─────────
    gx = w - 26
    _hbar(cv, gx, 2, 22, state.gpu_util / 100.0)
    _hbar(cv, gx, 6, 22, state.vram_pct / 100.0)
    _hbar(cv, gx, 10, 22, state.ram_pct / 100.0)
    # swap gauge: dim below 40%, drawn only when meaningful (>=40%)
    if state.swap_pct >= 40.0:
        _hbar(cv, gx, 14, 22, min(state.swap_pct, 100.0) / 100.0)
        # alert ticks (double) when swap is high — silent killer indicator
        for i in range(2):
            cv.set_dot(gx - 3 + i, 14)
    # gauge ticks
    for i, yy in enumerate((2, 6, 10)):
        cv.set_dot(gx - 2, yy)
        cv.set_dot(gx - 2, yy + 1)

    # ── bottom-left: mic energy meter (audio-reactive) ────
    mx = 4
    my = h - 6
    bars = 12
    for i in range(bars):
        level = state.energy * bars
        bh = 1 if i < level else 0
        for j in range(int(bh * 4) + 1):
            cv.set_dot(mx + i * 2, my - j)

    # ── bottom-right: mode + health ring ──────────────────
    hx, hy = w - 10, h - 8
    P.ring(cv, hx, hy, 5, t * 0.3, dash=0.2 if state.health != "NOMINAL" else 0.0)
    if state.health != "NOMINAL":
        # alert: cross in the ring
        cv.line(hx - 2, hy - 2, hx + 2, hy + 2)
        cv.line(hx - 2, hy + 2, hx + 2, hy - 2)

    # ── subsystem activity nodes along the bottom edge ────
    # MIC ASR LLM TTS GPU NET — light up when active
    names = ("MIC", "ASR", "LLM", "TTS", "GPU", "NET")
    span = w - 40
    x0 = 20
    for i, name in enumerate(names):
        nx = x0 + int(span * i / max(1, len(names) - 1))
        ny = h - 3
        if a.get(name):
            # active: filled diamond
            cv.set_dot(nx, ny - 1)
            cv.set_dot(nx - 1, ny)
            cv.set_dot(nx + 1, ny)
            cv.set_dot(nx, ny + 1)
        else:
            cv.set_dot(nx, ny)
