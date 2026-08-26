"""Starlight TUI v3 — Jarvis/Ultron futuristic theme.

Color system is restrained: one primary hue per persona, amber for warn,
red for crit, dim grey for chrome. Glow is conveyed with braille density
and brightness steps, not rainbow noise.
"""
import curses

# ── palette slots (initialized in init_colors) ──────────────────────────
# We register pairs by name so panels never hard-code numbers.
PAIRS = {}
_next = [1]


def _reg(name, fg, bg=-1):
    """Register a color pair; bg=-1 means terminal default (transparent)."""
    idx = _next[0]
    _next[0] += 1
    curses.init_pair(idx, fg, bg if bg >= 0 else -1)
    PAIRS[name] = idx
    return idx


def init_colors(persona="moonlight"):
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except Exception:
        bg = curses.COLOR_BLACK

    # Persona primary hue
    hue = {
        "moonlight": curses.COLOR_CYAN,
        "zero_two": curses.COLOR_MAGENTA,
        "nebula": curses.COLOR_BLUE,
    }.get(persona, curses.COLOR_CYAN)

    _reg("primary", hue, bg)
    _reg("primary_dim", hue, bg)          # same hue; dimmed via A_DIM at draw
    _reg("bright", curses.COLOR_WHITE, bg)
    _reg("text", curses.COLOR_WHITE, bg)
    _reg("muted", curses.COLOR_WHITE, bg)  # drawn A_DIM
    _reg("chrome", curses.COLOR_WHITE, bg)  # frame lines, A_DIM
    _reg("ok", curses.COLOR_GREEN, bg)
    _reg("warn", curses.COLOR_YELLOW, bg)
    _reg("crit", curses.COLOR_RED, bg)
    _reg("accent", hue, bg)
    _reg("input", curses.COLOR_WHITE, bg)
    _reg("sel", curses.COLOR_BLACK, hue)   # selection highlight (inverted)
    _reg("thinking", curses.COLOR_BLUE, bg)
    return PAIRS


def A(name):
    """Attribute lookup: curses.color_pair(n)."""
    return curses.color_pair(PAIRS.get(name, 0))


# ── glyph set (angular, HUD-style) ──────────────────────────────────────
GLYPH = {
    # frame corners (angular brackets, not rounded)
    "tl": "┌", "tr": "┐", "bl": "└", "br": "┘",
    "h": "─", "v": "│",
    # heavy corner accents for the central HUD
    "htl": "╔", "htr": "╗", "hbl": "╚", "hbr": "╝", "hh": "═", "hv": "║",
    # ticks / meters
    "tick": "▁▂▃▄▅▆▇█",
    "block": "█", "half": "▌", "dot": "·", "bullet": "●", "ring": "○",
    # status
    "ok": "◆", "warn": "▲", "crit": "✕", "idle": "◇",
    "arrow": "▸", "pulse": "◈",
    # separators
    "sep": "·", "vsep": "┆",
}

# Stage → (label, color-name, glyph)
STAGE_STYLE = {
    "IDLE":      ("IDLE",      "muted",   "◇"),
    "LISTENING": ("LISTENING", "primary", "●"),
    "THINKING":  ("THINKING",  "thinking", "◈"),
    "SPEAKING":  ("SPEAKING",  "ok",      "▸"),
    "TOOL":      ("TOOL",      "accent",  "⚙"),
    "ERROR":     ("ERROR",     "crit",    "✕"),
}

HEALTH_STYLE = {
    "NOMINAL": ("NOMINAL", "ok"),
    "DEGRADED": ("DEGRADED", "warn"),
    "CRITICAL": ("CRITICAL", "crit"),
}

# ── persona voice-lines (Jarvis flavor, v3.2) ───────────────────────────
# Short status lines the UI speaks through notifications. Kept terse —
# they render in a corner toast, not a chat bubble.
PERSONA_LINES = {
    "moonlight": {
        "boot": "moonlight online · all systems luminous",
        "ok": "luminous",
        "error": "a shadow passed — recovering",
        "mute": "going quiet",
        "unmute": "listening again",
    },
    "zero_two": {
        "boot": "zero two online · let's fly, darling",
        "ok": "nailed it, darling",
        "error": "tsk — fixing it, darling",
        "mute": "muted… boring",
        "unmute": "say something, darling",
    },
    "nebula": {
        "boot": "nebula online · drift nominal",
        "ok": "stellar",
        "error": "turbulence detected",
        "mute": "radio silent",
        "unmute": "channel open",
    },
}


def persona_line(persona, key):
    """Flavor line for a persona; falls back to moonlight, then to key."""
    table = PERSONA_LINES.get(persona) or PERSONA_LINES["moonlight"]
    return table.get(key, key)
