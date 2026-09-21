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
NOVA = "#A78BFA"        # violet — cycle/held-choice rows (moonlight spec #2)

STATUS_GLYPH = {  # all tokens defined above this line — import-time safe
    "ok": f"[{HEALTHY}]◉[/{HEALTHY}]",
    "err": f"[{FAILED}]✗[/{FAILED}]",
    "warn": f"[{WAITING}]▲[/{WAITING}]",
    "idle": f"[{DIM}]○[/{DIM}]",
    # MOONLIGHT SPEC #2 (2026-09-21): cycle-row "selected state" glyph —
    # ◉/✗ stay strictly binary on/off; ◆ marks a held choice (violet,
    # matches the cycle pill + ⟳ mark so the whole row reads as one state).
    "sel": f"[{NOVA}]◆[/{NOVA}]",
}


def offline_line(context: str = "") -> str:
    """ROUND-3 (Moonlight spec C): ONE dead-state phrasing for status rows.

    Consumed by dash/stt/settings/memory chips; replaces the five
    per-widget phrasings ("— no telemetry", "ports & GPU unavailable",
    "○ vad-gate — offline", "✗ engine offline", "○:8765 down").
    Chat prose keeps its own sentences — this is for CHIPS/ROWS only.
    """
    ctx = f" · {context}" if context else ""
    return f"[{DIM}]○{ctx} — offline[/{DIM}]"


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


# ── B8: ASTRA — vivid cosmic layer (GPT-6 Astra day: star/quantum motifs) ──
# Vivid saturated accents on deep space; the "astra" theme is a real registered
# palette, the rest are markup helpers any theme can use.
# (NOVA moved to the top palette block — STATUS_GLYPH["sel"] needs it at
# import time; same hex, single definition.)
PULSE = "#22D3EE"        # cyan-400   — signal/energy
FLUX = "#F472B6"         # pink-400   — persona/voice
ION = "#818CF8"          # indigo-400 — compute/LLM
QUANTA = "#34D399"       # emerald-400 — success/live
SOLAR = "#FBBF24"        # amber-400  — TTS/speaking
ASTRA_ROSE = "#FB7185"   # rose-400   — errors
ASTRA_BG = "#0B0518"     # deep space violet-black
ASTRA_SURFACE = "#150A2E"
ASTRA_PANEL = "#1B0F3B"
ASTRA_TRACK = "#2E1F52"  # rule/track tone

ASTRA_THEME = TextualTheme(
    name="astra",
    primary=NOVA,
    secondary=ION,
    accent=PULSE,
    warning=SOLAR,
    error=ASTRA_ROSE,
    success=QUANTA,
    background=ASTRA_BG,
    surface=ASTRA_SURFACE,
    panel=ASTRA_PANEL,
    dark=True,
)

# ── MOONWELL — silver-on-midnight, the moon pool at 3am ─────────────
MOONWELL_THEME = TextualTheme(
    name="moonwell",
    primary="#BAC8E8",     # moonlit silver-blue
    secondary="#7C6BAE",   # dusk violet — persona 2
    accent="#6EDCD8",      # well-water teal
    warning="#E8C87A",     # lantern gold
    error="#E88A9A",       # rose-ember
    success="#93DCB0",     # pale jade
    background="#0A0E1C",  # midnight navy
    surface="#111827",
    panel="#182236",
    dark=True,
)

# ── RUNEFIRE — carved amber glow on warm charcoal ────────────────────
RUNEFIRE_THEME = TextualTheme(
    name="runefire",
    primary="#F0B45A",     # rune-lit amber
    secondary="#D97757",   # terracotta glow
    accent="#8FD4C8",      # verdigris patina
    warning="#FDE047",     # spark yellow
    error="#F27D72",       # cinder red
    success="#B7D96F",     # lichen green
    background="#141009",  # warm charcoal
    surface="#1E1810",
    panel="#292117",
    dark=True,
)

ALL_THEMES = (STARLIGHT_THEME, ASTRA_THEME, MOONWELL_THEME,
              RUNEFIRE_THEME, NORD_THEME,
              ROSE_DAWN_THEME, GRAPHITE_THEME)

# per-letter wordmark gradient cycle
ASTRA_CYCLE = (NOVA, PULSE, FLUX, ION)
ASTRA_OFFSET = 0  # shimmer phase — TopBar advances it each tick
ASTRA_SPARK = 0   # comet position — letter index under the spark, -1 = off


def astra_wordmark(word: str = "STARLIGHT", offset: int = 0,
                   spark: int = -1) -> str:
    """Per-letter gradient wordmark — 'S T A R L I G H T' in cycling vivid.

    offset shifts the color cycle, so rotating it per tick makes the
    gradient travel through the name (shimmer). spark puts a reversed
    bright comet on one letter — TopBar sweeps it across the word.
    """
    n = len(ASTRA_CYCLE)
    out = []
    for i, ch in enumerate(word):
        col = ASTRA_CYCLE[(i + offset) % n]
        if i == spark:
            out.append(f"[bold reverse]{ch}[/bold reverse]")
        else:
            out.append(f"[{col}]{ch}[/{col}]")
    return " ".join(out)


def astra_rule(width: int, glyph: str = "◆", cap: str = "✦") -> str:
    """◆────✦────◆ horizontal rule in the ASTRA_TRACK tone."""
    w = max(24, min(width - 2, 110))
    half = max(3, (w - 3) // 2)
    return (f"[{ASTRA_TRACK}]{glyph}{'─' * half}{cap}{'─' * half}"
            f"{glyph}[/{ASTRA_TRACK}]")


def astra_banner(width: int) -> str:
    """3-row dash header: rule / gradient wordmark with spark motes / rule."""
    stars = f"[{DIM}]✦ · ˚[/{DIM}]"
    return (astra_rule(width) + "\n "
            + stars + "  " + astra_wordmark() + "  " + stars
            + "\n" + astra_rule(width))

