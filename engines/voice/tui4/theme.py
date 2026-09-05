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


# ── B6: alternate palettes — same Textual Theme object, swapped colors ──
# Registered alongside starlight; cycle via settings (ui_theme action).
NORD_THEME = TextualTheme(
    name="nord",
    primary="#88C0D0",      # nord8 frost
    secondary="#81A1C1",    # nord9
    accent="#8FBCBB",       # nord10
    warning="#EBCB8B",      # nord13
    error="#BF616A",        # nord11
    success="#A3BE8C",      # nord14
    background="#2E3440",
    surface="#3B4252",
    panel="#434C5E",
    dark=True,
)

ROSE_DAWN_THEME = TextualTheme(
    name="rose-dawn",
    primary="#EB6F92",      # rose
    secondary="#C4A7E7",    # iris
    accent="#9CCFD8",       # foam
    warning="#F6C177",      # gold
    error="#EB6F92",
    success="#31748F",      # pine
    background="#191724",
    surface="#1F1D2E",
    panel="#26233A",
    dark=True,
)

GRAPHITE_THEME = TextualTheme(
    name="graphite",
    primary="#A8B3CF",
    secondary="#8B93A7",
    accent="#7DC4E4",
    warning="#E5C890",
    error="#E78284",
    success="#A6D189",
    background="#17181C",
    surface="#1E2025",
    panel="#24262C",
    dark=True,
)

ALL_THEMES = (STARLIGHT_THEME, NORD_THEME, ROSE_DAWN_THEME, GRAPHITE_THEME)

