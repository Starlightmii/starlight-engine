"""widgets — shared realtime / statistics vocabulary (2026-10-18).

One visual system for every cockpit page: session stat bands, stage
meters, block sparks, percentile helpers, latency tail strips, human
latency formatting. All pure markup
builders producing strings — any Static can embed them, no new widget
lifecycle to get wrong, no second source of truth.

Design rules (inherited from the tui4 theme contract):
  · semantic colors only (theme.*), status always paired with a glyph
  · unmeasured renders "—" / dim, never a fabricated zero
  · bars use the v1 █░ look via theme.bar
"""
from __future__ import annotations

import math

from . import theme

SPARK = "▁▂▃▄▅▆▇█"


def fmt_ms(v) -> str:
    """Human latency: 540ms / 4.0s / — (never a fake 0)."""
    if not isinstance(v, (int, float)) or v <= 0:
        return "—"
    if v >= 1000:
        return f"{v / 1000:.1f}s"
    return f"{v:.0f}ms"


def fmt_secs(v) -> str:
    """Seconds from a second-valued float: 3.4s / —."""
    if not isinstance(v, (int, float)) or v <= 0:
        return "—"
    return f"{v / 1000:.1f}s" if v >= 1000 else f"{v:.2f}s"


def spark(vals, width: int = 12, color: str | None = None) -> str:
    """Block spark of the last `width` positive values, scaled to the
    window (fresh samples are never smoothed into history)."""
    xs = [v for v in vals
          if isinstance(v, (int, float)) and v > 0][-width:]
    if not xs:
        return ""
    lo, hi = min(xs), max(xs)
    out = []
    for v in xs:
        lvl = 0 if hi <= lo else min(int((v - lo) / (hi - lo) * 7.999), 7)
        ch = SPARK[lvl]
        out.append(f"[{color}]{ch}[/{color}]" if color else ch)
    return "".join(out)


def valid_ms(value) -> bool:
    return type(value) in (int, float) and value > 0 and math.isfinite(value)


def turn_totals(turns) -> list[float]:
    return [t["total_ms"] for t in turns or []
            if isinstance(t, dict) and valid_ms(t.get("total_ms"))]


def pct(vals, q: float) -> float | None:
    """Nearest-rank percentile (q in 0..1) over the positive finite
    values — the tail (p95) is what users remember, the median is what
    they feel. None for an empty sample: callers render a dim em-dash,
    never a fabricated zero."""
    xs = sorted(v for v in vals if valid_ms(v))
    if not xs:
        return None
    return float(xs[min(len(xs) - 1, max(0, math.ceil(q * len(xs)) - 1))])


def tail_strip(vals, width: int = 40) -> str:
    """Last `width` turn latencies as single-cell baseline-colored columns.

    Each column is colored against the session's own median — ≤p50 green,
    ≤1.5×p50 amber, beyond red (the same rule as dash._lat_color): a
    local model runs seconds, and a fixed cloud SLO would paint normal
    operation red. Flat height — the drift toward amber/red across the
    strip is the message, no per-poll number comparison required."""
    xs = [v for v in vals if isinstance(v, (int, float)) and v > 0][-width:]
    if not xs:
        return ""
    med = sorted(xs)[len(xs) // 2]

    def col(v: float) -> str:
        if v <= med:
            return theme.HEALTHY
        return theme.WAITING if v <= med * 1.5 else theme.FAILED

    return "".join(f"[{col(v)}]▁[/{col(v)}]" for v in xs)


def stat_band(pairs, header: str = "SESSION",
              header_color: str = theme.NOVA) -> str:
    """One-line session statistics band.

    pairs: iterable of (label, markup-value) tuples — values arrive
    pre-colored by the caller (semantic coloring is a page decision).
    Unmeasured values must be passed as "—" by the caller."""
    D = theme.DIM
    segs = [f" [b][{header_color}]✦ {header}[/{header_color}][/b] "]
    for label, value in pairs:
        segs.append(f"[{D}]{label}[/{D}] {value}")
    return f" [{D}]·[/{D}] ".join(segs)


def stage_meter(name: str, ms, top: float, color: str,
                width: int = 18, label_w: int = 6) -> str:
    """One per-stage statistics row: label · bar (scaled to the turn's
    longest stage) · human value. top<=0 renders an empty track."""
    D = theme.DIM
    frac = (ms / top) if (top and isinstance(ms, (int, float))
                          and ms > 0) else 0.0
    return (f"  [{D}]{name:<{label_w}}[/{D}]"
            f"{theme.bar(frac, width, color)}"
            f" [{theme.MUTED}]{fmt_ms(ms):>6}[/{theme.MUTED}]")


def meter_row(label: str, frac: float, right: str, width: int = 16,
              color: str = theme.ACCENT, label_w: int = 10) -> str:
    """Labeled meter row for compact stat blocks."""
    D = theme.DIM
    return (f"  [{D}]{label:<{label_w}}[/{D}]"
            f"{theme.bar(frac, width, color)}"
            f" [{theme.MUTED}]{right}[/{theme.MUTED}]")
