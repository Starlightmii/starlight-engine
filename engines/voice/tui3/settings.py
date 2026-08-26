"""Settings persistence for TUI v3 (v3.19, wave-3).

Persists user preferences (persona, layout, animation, toggles) to
~/.hermes/starlight/tui3_settings.json so the HUD comes back exactly as
you left it. Best-effort I/O — a full/unwritable HOME never kills the TUI.

Design: a flat JSON dict of known keys with safe defaults. Unknown keys
are ignored on load (forward-compatible); missing keys fall back to
defaults. Only whitelisted keys are ever written, so the file can't
accumulate junk.
"""
import json
import os

SETTINGS_FILE = "~/.hermes/starlight/tui3_settings.json"

# key -> default. Keep in sync with App.__init__ defaults.
DEFAULTS = {
    "persona": "moonlight",
    "layout": "default",
    "animation": "full",
    "borderless": False,
    "high_contrast": False,
    "density": "normal",
    "mouse": False,
    "speak": True,
    "privacy": False,
    "enable_spectrum": True,
    "enable_starfield": True,
    "enable_aurora": True,
    "idle_screensaver": True,
    "idle_after": 45.0,
    "notify_enabled": True,
    "notify_when": "unfocused",
    "mode": "",
    "calm_mode": False,
    "commentary": True,
    "enable_lumi": True,
}

_VALID = {
    "persona": ("moonlight", "zero_two", "nebula"),
    "layout": ("default", "voice", "debug", "performance", "minimal", "line"),
    "animation": ("full", "subtle", "off"),
    "density": ("normal", "compact"),
    "notify_when": ("unfocused", "always"),
}


def load(path=SETTINGS_FILE):
    """Return a settings dict: defaults overlaid with valid saved values."""
    out = dict(DEFAULTS)
    try:
        with open(os.path.expanduser(path)) as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            for k, v in saved.items():
                if k not in DEFAULTS:
                    continue                      # unknown key → ignore
                if k in _VALID and v not in _VALID[k]:
                    continue                      # invalid value → keep default
                if isinstance(DEFAULTS[k], bool) and not isinstance(v, bool):
                    continue                      # type guard
                if isinstance(DEFAULTS[k], float) and not isinstance(v, (int, float)):
                    continue
                out[k] = v
    except Exception:
        pass
    return out


def save(settings, path=SETTINGS_FILE):
    """Persist only whitelisted keys. Best-effort; never raises."""
    try:
        os.makedirs(os.path.dirname(os.path.expanduser(path)), exist_ok=True)
        payload = {k: settings.get(k, DEFAULTS[k]) for k in DEFAULTS}
        with open(os.path.expanduser(path), "w") as f:
            json.dump(payload, f, indent=1)
    except Exception:
        pass
