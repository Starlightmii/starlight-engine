"""Shared colors for the Starlight shell, terminal widgets and voice graphics."""
from __future__ import annotations

from .cockpit_themes import BY_NAME, DEFAULT, MARKS, PALETTES as ALL_THEMES, canonical

# Legacy imports refer to the same objects as their replacements. Picker
# order is independent of public names and the initial palette.
STARLIGHT_THEME = STARLIGHT_NIGHT_THEME = TOKYO_NIGHT_THEME = BY_NAME[DEFAULT]
STARLIGHT_DAWN_THEME = BY_NAME["starlight-dawn"]
MOONLIGHT_THEME = BY_NAME["moonlight"]
ZERO_TWO_THEME = BY_NAME["zero-two"]
GRAPHITE_THEME = PITCH_BLACK_THEME = BY_NAME["pitch-black"]
ASTRA_THEME = BY_NAME["astra"]
MOONWELL_THEME = BY_NAME["moonwell"]
RUNEFIRE_THEME = BY_NAME["runefire"]
NORD_THEME = BY_NAME["nord"]
ROSE_DAWN_THEME = BY_NAME["rose-dawn"]
CATPPUCCIN_MOCHA_THEME = BY_NAME["catppuccin-mocha"]
_night = STARLIGHT_NIGHT_THEME
NIGHT_BG, NIGHT_SURFACE = _night.background, _night.surface
NIGHT_PANEL, NIGHT_TEXT = _night.panel, _night.foreground
LAV, CYAN, PINK = _night.primary, _night.secondary, _night.accent
MINT, AMBER, ROSE = _night.success, _night.warning, _night.error
MOONLIGHT, ZERO_TWO, HEALTHY, FAILED, WAITING = LAV, PINK, MINT, ROSE, AMBER
ACCENT, BG, NOVA = CYAN, NIGHT_BG, LAV


def blend(fg: str, bg: str, t: float) -> str:
    """Mix two #rrggbb hexes: t=0 → bg, t=1 → fg (kit §3)."""
    f, b = fg.lstrip("#"), bg.lstrip("#")
    out = []
    for i in (0, 2, 4):
        lo, hi = int(b[i:i + 2], 16), int(f[i:i + 2], 16)
        out.append(f"{round(lo + (hi - lo) * t):02x}")
    return "#" + "".join(out)


NIGHT_MUTED = MUTED = TEXT_MUTED = blend(NIGHT_TEXT, NIGHT_SURFACE, .72)
NIGHT_FAINT = DIM = blend(NIGHT_TEXT, NIGHT_SURFACE, .56)
TRACK = blend(NIGHT_TEXT, NIGHT_SURFACE, .20)


def auto_muted(fg: str, bg: str) -> str:
    """Textual's `$text-muted` — the AUTO colour at 60% over the background.

    "auto" means black or white, whichever gives the contrast; the kit's
    inactive tabs use `$text-muted`, so the tab strip's tone has to be
    exactly this and not a grey blend: on the dawn theme the blend gave
    #726f81 where the reference reads #646366.
    """
    b = bg.lstrip("#")
    lum = 0.2126 * int(b[0:2], 16) + 0.7152 * int(b[2:4], 16) \
        + 0.0722 * int(b[4:6], 16)
    base = (0, 0, 0) if lum > 127 else (255, 255, 255)
    out = []
    for i in (0, 2, 4):
        lo = int(b[i:i + 2], 16)
        out.append(f"{round(base[i // 2] * 0.6 + lo * 0.4):02x}")
    return "#" + "".join(out)


def palette(th) -> dict:
    """Map a Textual theme to the semantic roles shared by all surfaces."""
    th = th or _night
    bg = getattr(th, "background", None) or NIGHT_BG
    fg = getattr(th, "foreground", None) or NIGHT_TEXT
    surface = getattr(th, "surface", None) or bg
    primary = getattr(th, "primary", None) or LAV
    # Darken secondary ink on the two daylight surfaces. Use the actual
    # panel as a base so the same ink also reads on the outer canvas.
    light = not getattr(th, "dark", True)
    muted = blend(fg, surface, .80 if light else .72)
    name = getattr(th, "name", "")
    return {
        "signature": name if name in MARKS else "",
        "mark": MARKS.get(name, "✦"),
        "bg": bg, "surface": surface, "panel": getattr(th, "panel", None) or surface,
        "text": fg, "text_muted": muted, "muted": muted,
        "faint": blend(fg, surface, .68 if light else .56),
        "line": blend(fg, surface, .20),
        "brand": primary, "lav": primary,
        "cyan": getattr(th, "secondary", None) or primary,
        "pink": getattr(th, "accent", None) or primary,
        "mint": getattr(th, "success", None) or fg,
        "amber": getattr(th, "warning", None) or fg,
        "rose": getattr(th, "error", None) or fg,
    }


def shell_pal(app) -> dict:
    return palette(getattr(app, "current_theme", None))


def key_chip(key: str, label: str) -> str:
    """HintBar chip (kit §4): key on a tinted slot + muted label."""
    return (f"[b {LAV} on {blend(LAV, NIGHT_SURFACE, .16)}] {key} [/]"
            f" [{NIGHT_MUTED}]{label}[/{NIGHT_MUTED}]")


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


# Color aliases for older Astra banners and the STT speaker strip.
PULSE, FLUX, ION = ASTRA_THEME.secondary, ASTRA_THEME.accent, ASTRA_THEME.primary
QUANTA, SOLAR, ASTRA_ROSE = ASTRA_THEME.success, ASTRA_THEME.warning, ASTRA_THEME.error
ASTRA_BG, ASTRA_SURFACE, ASTRA_PANEL = ASTRA_THEME.background, ASTRA_THEME.surface, ASTRA_THEME.panel
ASTRA_TRACK = blend(ASTRA_THEME.foreground, ASTRA_SURFACE, .2)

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
