"""Starlight's terminal palettes. IDs remain stable for saved preferences."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile

from textual.theme import Theme

# Keep the shell, graphics and settings picker in the same order. For each
# theme the first row is canvas, glass, control, text. The second row is
# focus, input, output, success, warning, error.
LABELS: dict[str, tuple[str, str]] = {}


def _palette(key, title, note, bg, surface, panel, text,
             focus, mic, voice, ok, warning, error, *, dark=True):
    LABELS[key] = (title, note)
    return Theme(
        name=key, background=bg, surface=surface, panel=panel, foreground=text,
        primary=focus, secondary=mic, accent=voice, success=ok,
        warning=warning, error=error, dark=dark,
        variables={"footer-key-foreground": focus, "block-cursor-text-style": "none"},
    )


DEFAULT = "starlight-night"
# Only canonical names appear in the picker and the F5 cycle.
ALIASES = {
    "starlight": DEFAULT,
    "tokyo-night": DEFAULT,
    "zero-signal": "zero-two",
    "graphite": "pitch-black",
}
MARKS = {"moonlight": "☾", "zero-two": "◈", "pitch-black": "◐"}


def canonical(name: str) -> str:
    return ALIASES.get(name, name)


PALETTES = (
    _palette("moonlight", "Moonlight", "Moonstone · champagne",
             "#030718", "#081330", "#14254A", "#F2F7FF",
             "#98B0FF", "#88EAFF", "#FFE0A0", "#71F4D3", "#FFBB77", "#FF8EAA"),
    _palette("zero-two", "Zero Two", "Crimson · seafoam",
             "#100307", "#200910", "#3E111D", "#FFF4EF",
             "#FF657D", "#6BF9DA", "#FFB5CA", "#9FF6BD", "#FFD276", "#FF937D"),
    _palette("pitch-black", "Pitch Black", "Pure black · platinum",
             "#000000", "#000000", "#000000", "#F5F5F5",
             "#FFFFFF", "#C9C9C9", "#E5E5E5", "#DCDCDC", "#FAFAFA", "#F0F0F0"),
    _palette("starlight-night", "Starlight Night", "Midnight · ion blue",
             "#030712", "#0B1324", "#162641", "#F0F6FF",
             "#B5ACFF", "#5CEBFF", "#FF9ECB", "#65F1C1", "#FFD078", "#FF8394"),
    _palette("astra", "Astra", "Ultraviolet · citrus",
             "#10071E", "#1C1030", "#301A46", "#F8F2FF",
             "#E39EFF", "#BDFA74", "#FF95C4", "#63EABF", "#FFD36F", "#FF8B81"),
    _palette("runefire", "Runefire", "Brass · hot coral",
             "#160D0A", "#251713", "#3C2621", "#FFF5E5",
             "#FFBA73", "#89DEFF", "#FF938D", "#BAED98", "#FFE372", "#FF899D"),
    _palette("moonwell", "Moonwell", "Sea glass · orchid",
             "#031316", "#092226", "#10353C", "#E7FFFB",
             "#6CFFE0", "#83D9FF", "#DBAEFF", "#A8EC87", "#FFD280", "#FF928D"),
    _palette("stellar-orbit", "Stellar Orbit", "Aurora · forest jade",
             "#04130E", "#0C211C", "#17372B", "#EFFFF0",
             "#BDFF81", "#60F2D2", "#FFE194", "#93F9AC", "#FFB672", "#FF8A9B"),
    _palette("catppuccin-mocha", "Mocha", "Cocoa · lilac",
             "#170F17", "#231A24", "#362839", "#FBF2EB",
             "#F1C8A9", "#A0E3DA", "#D6AEFF", "#BEE398", "#FFE290", "#FF939E"),
    _palette("nord", "Nord", "Glacier · arctic mint",
             "#09131F", "#122135", "#20344C", "#F2FAFF",
             "#A7CEFF", "#81F2DC", "#C6B0FF", "#AAEEA2", "#FFD682", "#FF98A9"),
    _palette("rose-dawn", "Rosé Dawn", "Porcelain · red plum",
             "#F6E9E0", "#FFF9F4", "#F0DCD8", "#331B29",
             "#922754", "#006572", "#9F350D", "#00633E", "#804300", "#AC1437", dark=False),
    _palette("starlight-dawn", "Starlight Dawn", "Daylight · indigo",
             "#E4EBF7", "#F8FBFF", "#D9E4F5", "#152442",
             "#4935AE", "#005D80", "#93235B", "#006047", "#784700", "#AC1734", dark=False),
)

BY_NAME = {th.name: th for th in PALETTES}
COCKPIT_THEMES = (BY_NAME["stellar-orbit"], BY_NAME["zero-two"])

def _preference_path():
    # Share the TUI state directory, never overwrite the setup marker.
    root = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    return root / "starlight/tui/theme"


def preferred():
    if os.environ.get("TUI4_FROZEN") == "1":
        return DEFAULT
    try:
        key = canonical(_preference_path().read_text(encoding="utf-8").strip())
    except (OSError, UnicodeError):
        return DEFAULT
    return key if key in BY_NAME else DEFAULT


def remember(name):
    """Persist only an explicit selection. Previewing must never write."""
    key = canonical(name)
    if key not in BY_NAME:
        return False
    if os.environ.get("TUI4_FROZEN") == "1":
        return True
    path = _preference_path()
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".theme-", delete=False) as out:
            temp = Path(out.name)
            out.write(key + "\n")
        temp.replace(path)
        return True
    except OSError:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        return False
