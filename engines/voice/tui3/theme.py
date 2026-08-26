"""Starlight TUI v3 — Jarvis/Ultron futuristic theme.

Color system is restrained: one primary hue per persona, amber for warn,
red for crit, dim grey for chrome. Glow is conveyed with braille density
and brightness steps, not rainbow noise.

v3.6 (research #4): on truecolor terminals (foot ✓) the persona palette
is defined in RGB and persona switches MORPH live — every frame lerps the
custom color indices toward the target persona over ~0.8s ("suit-up
crossfade"). Non-truecolor terminals fall back to instant ANSI swaps.
"""
import curses
import time

# ── palette slots (initialized in init_colors) ──────────────────────────
# We register pairs by name so panels never hard-code numbers.
PAIRS = {}
_next = [1]
_PAIRS_DONE = False
_TRUECOLOR = False
_bg = -1

# Custom color indices reserved for the lerped persona tokens.
_CUSTOM = {"primary": 16, "accent": 17, "thinking": 18}

# Truecolor anchors per persona (RGB 0-255). Calm cyan vs playful magenta.
PERSONA_RGB = {
    "moonlight": {"primary": (80, 200, 255), "accent": (80, 200, 255),
                  "thinking": (95, 125, 255)},
    "zero_two":  {"primary": (255, 85, 180), "accent": (255, 85, 180),
                  "thinking": (205, 95, 255)},
    "nebula":    {"primary": (110, 135, 255), "accent": (110, 135, 255),
                  "thinking": (145, 105, 255)},
}
_current_rgb = {}
_fade = None   # {"from": {name:rgb}, "to": {name:rgb}, "t0": mono, "dur": s}


def truecolor_available():
    """True when the terminal can redefine colors (foot truecolor ✓)."""
    try:
        return bool(curses.can_change_color()) and curses.COLORS >= 256
    except Exception:
        return False


def _reg(name, fg, bg=-1):
    """Register a color pair; bg=-1 means terminal default (transparent)."""
    idx = _next[0]
    _next[0] += 1
    curses.init_pair(idx, fg, bg if bg >= 0 else -1)
    PAIRS[name] = idx
    return idx


def _rgb_to_curses(rgb):
    return tuple(v * 1000 // 255 for v in rgb)


def set_persona_colors(persona):
    """Instant palette set: RGB via init_color on truecolor, else ANSI hue."""
    global _current_rgb
    if _TRUECOLOR:
        rgb = PERSONA_RGB.get(persona) or PERSONA_RGB["moonlight"]
        for name, idx in _CUSTOM.items():
            try:
                curses.init_color(idx, *_rgb_to_curses(rgb[name]))
            except Exception:
                pass
        _current_rgb = {k: tuple(v) for k, v in rgb.items()}
    else:
        hue = {
            "moonlight": curses.COLOR_CYAN,
            "zero_two": curses.COLOR_MAGENTA,
            "nebula": curses.COLOR_BLUE,
        }.get(persona, curses.COLOR_CYAN)
        for name in ("primary", "primary_dim", "accent"):
            if name in PAIRS:
                try:
                    curses.init_pair(PAIRS[name], hue, _bg)
                except Exception:
                    pass
        if "sel" in PAIRS:
            try:
                curses.init_pair(PAIRS["sel"], curses.COLOR_BLACK, hue)
            except Exception:
                pass


def init_colors(persona="moonlight"):
    global _PAIRS_DONE, _TRUECOLOR, _bg
    curses.start_color()
    try:
        curses.use_default_colors()
        _bg = -1
    except Exception:
        _bg = curses.COLOR_BLACK
    _TRUECOLOR = truecolor_available()

    if not _PAIRS_DONE:
        if _TRUECOLOR:
            # persona tokens point at custom indices — crossfade rewrites
            # the indices, so every pair morphs live.
            _reg("primary", _CUSTOM["primary"], _bg)
            _reg("primary_dim", _CUSTOM["primary"], _bg)
            _reg("bright", curses.COLOR_WHITE, _bg)
            _reg("text", curses.COLOR_WHITE, _bg)
            _reg("muted", curses.COLOR_WHITE, _bg)
            _reg("chrome", curses.COLOR_WHITE, _bg)
            _reg("ok", curses.COLOR_GREEN, _bg)
            _reg("warn", curses.COLOR_YELLOW, _bg)
            _reg("crit", curses.COLOR_RED, _bg)
            _reg("accent", _CUSTOM["accent"], _bg)
            _reg("input", curses.COLOR_WHITE, _bg)
            _reg("sel", curses.COLOR_BLACK, _CUSTOM["primary"])
            _reg("thinking", _CUSTOM["thinking"], _bg)
        else:
            _reg("primary", curses.COLOR_CYAN, _bg)
            _reg("primary_dim", curses.COLOR_CYAN, _bg)
            _reg("bright", curses.COLOR_WHITE, _bg)
            _reg("text", curses.COLOR_WHITE, _bg)
            _reg("muted", curses.COLOR_WHITE, _bg)
            _reg("chrome", curses.COLOR_WHITE, _bg)
            _reg("ok", curses.COLOR_GREEN, _bg)
            _reg("warn", curses.COLOR_YELLOW, _bg)
            _reg("crit", curses.COLOR_RED, _bg)
            _reg("accent", curses.COLOR_CYAN, _bg)
            _reg("input", curses.COLOR_WHITE, _bg)
            _reg("sel", curses.COLOR_BLACK, curses.COLOR_CYAN)
            _reg("thinking", curses.COLOR_BLUE, _bg)
        _PAIRS_DONE = True

    set_persona_colors(persona)
    return PAIRS


# ── live crossfade (v3.6) ───────────────────────────────────────────────
def start_crossfade(to_persona, dur=0.8):
    """Begin lerping the palette toward `to_persona`. Instant on non-truecolor."""
    global _fade
    if not _TRUECOLOR:
        set_persona_colors(to_persona)
        return False
    to = PERSONA_RGB.get(to_persona) or PERSONA_RGB["moonlight"]
    _fade = {"from": dict(_current_rgb), "to": to,
             "t0": time.monotonic(), "dur": dur}
    return True


def tick_crossfade():
    """Advance the crossfade one frame; call from the draw loop.
    Returns True while a fade is active."""
    global _fade, _current_rgb
    if _fade is None:
        return False
    p = min(1.0, (time.monotonic() - _fade["t0"]) / _fade["dur"])
    e = 1.0 - (1.0 - p) ** 3                      # ease-out cubic
    for name, idx in _CUSTOM.items():
        f = _fade["from"].get(name, (128, 128, 128))
        t = _fade["to"][name]
        rgb = tuple(int(f[i] + (t[i] - f[i]) * e) for i in range(3))
        try:
            curses.init_color(idx, *_rgb_to_curses(rgb))
        except Exception:
            pass
        _current_rgb[name] = rgb
    if p >= 1.0:
        _fade = None
    return True


def switch_persona(persona):
    """Public entry: crossfade on truecolor, instant swap otherwise."""
    if _TRUECOLOR:
        start_crossfade(persona)
    else:
        set_persona_colors(persona)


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

# v4.3 (wave-4 #4): persona stage glyphs — the emotional states get a
# cuter, in-character mark while TOOL/ERROR stay functional. moonlight is
# a calm crescent spirit; zero_two is a magenta imp with heart eyes.
PERSONA_STAGE_GLYPHS = {
    "moonlight": {
        "IDLE":      "☾",
        "LISTENING": "✧",
        "THINKING":  "✦",
        "SPEAKING":  "♪",
        "TOOL":      "⚙",
        "ERROR":     "✕",
    },
    "zero_two": {
        "IDLE":      "♡",
        "LISTENING": "♥",
        "THINKING":  "✧",
        "SPEAKING":  "♪",
        "TOOL":      "⚙",
        "ERROR":     "✕",
    },
}


def stage_style(stage, persona="moonlight"):
    """v4.3: (label, color, glyph) for a stage, with the persona's cuter
    glyph swapped in. Falls back to the neutral STAGE_STYLE glyph when the
    persona has no override. Never raises."""
    label, color, glyph = STAGE_STYLE.get(stage, STAGE_STYLE["IDLE"])
    pg = (PERSONA_STAGE_GLYPHS.get(persona) or {}).get(stage)
    if pg:
        glyph = pg
    return label, color, glyph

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
