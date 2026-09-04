"""tui4 theme — v1's proven visual language (09372c1) on Mono semantic roles.

Every status color ships with a symbol (§R3.4). Hexes come from v1's
build_palette so tui4 inherits the dashboard Starlight approved.
"""
from __future__ import annotations

from textual.theme import Theme as TextualTheme

# v1 palette — purple moonlight brand, pink zero_two, cyan accent
MOONLIGHT = "#C4B5FD"   # purple — brand, primary state
ZERO_TWO = "#F472B6"    # pink — persona 2, verify stage
HEALTHY = "#86EFAC"     # green — on / ok
FAILED = "#FCA5A5"      # red — off / error
WAITING = "#FDE047"     # yellow — attention / mid
DIM = "#6B7280"         # gray — secondary
ACCENT = "#67E8F9"      # cyan — highlights, selection
MUTED = "#A1A1AA"       # zinc-400 body text
TRACK = "#3F3F46"       # unfilled bar track
BG = "#1E1B2E"          # v1 deep background (borders/panels)

STATUS_GLYPH = {
    "ok": f"[{HEALTHY}]◉[/{HEALTHY}]",
    "err": f"[{FAILED}]✗[/{FAILED}]",
    "warn": f"[{WAITING}]▲[/{WAITING}]",
    "idle": f"[{DIM}]○[/{DIM}]",
}

def bar(frac: float, width: int, color: str, track: str = TRACK) -> str:
    """█░ meter with colored fill + track (v1's signature bar)."""
    frac = max(0.0, min(1.0, frac))
    filled = max(int(width * frac), 1) if frac > 0 else 0
    return (f"[{color}]" + "█" * filled + f"[/{color}]"
            + f"[{track}]" + "░" * (width - filled) + f"[/{track}]")


# ── Textual 0.89 Theme object (RESEARCH §3.1) ────────────────────────
# Single source of truth: $primary/$accent/$success… in TCSS resolve here.
STARLIGHT_THEME = TextualTheme(
    name="starlight",
    primary=MOONLIGHT,
    secondary=ZERO_TWO,
    accent=ACCENT,
    warning=WAITING,
    error=FAILED,
    success=HEALTHY,
    background=BG,
    surface="#26233A",
    panel="#2A2740",
    dark=True,
)
