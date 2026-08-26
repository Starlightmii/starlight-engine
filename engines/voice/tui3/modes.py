"""Mission Modes for TUI v3 (v3.25, wave-3 #7).

btop-style named layout presets. One key cycles whole-deck personalities:
REACTOR (hero visuals), OPS (telemetry), COMMS (chat/captions),
ZEN (calm wallpaper). Each mode is a bundle of (layout + wave-2/3
toggles + animation level) applied atomically, so one window can be a
dashboard, a monitor, or ambient wallpaper as the moment demands.

A mode only sets the keys it names — everything else is left alone.
The active mode name is persisted so the HUD comes back in the same mode.
"""

__all__ = ["MODES", "MODE_ORDER", "apply_mode"]

# name -> {settings key: value}. Only listed keys are touched.
MODES = {
    "REACTOR": {
        "layout": "default",
        "animation": "full",
        "enable_starfield": True,
        "enable_aurora": True,
        "enable_spectrum": True,
        "borderless": False,
    },
    "OPS": {
        "layout": "performance",
        "animation": "full",
        "enable_spectrum": True,
        "enable_starfield": False,
        "enable_aurora": False,
    },
    "COMMS": {
        "layout": "voice",
        "animation": "full",
        "enable_spectrum": True,
        "enable_starfield": True,
        "enable_aurora": False,
    },
    "ZEN": {
        "layout": "minimal",
        "animation": "subtle",
        "enable_starfield": True,
        "enable_aurora": True,
        "enable_spectrum": False,
        "borderless": True,
    },
}

MODE_ORDER = ["REACTOR", "OPS", "COMMS", "ZEN"]

# short flavor text shown in the toast when a mode engages
_MODE_LINE = {
    "REACTOR": "reactor online — full suit.",
    "OPS": "ops mode — telemetry forward.",
    "COMMS": "comms mode — conversation forward.",
    "ZEN": "zen mode — just breathe.",
}


def mode_line(name):
    return _MODE_LINE.get(name, "")


def apply_mode(app, name):
    """Apply a named mode to the live App. Returns True if applied.

    Sets layout/animation/toggles directly on the app object (live
    preview) and records the mode name so _save_settings persists it.
    """
    name = (name or "").strip().upper()
    if name not in MODES:
        return False
    bundle = MODES[name]
    for key, val in bundle.items():
        if key == "layout":
            app.layout = val
        elif key == "animation":
            app.animation = val
        elif key == "borderless":
            app.borderless = val
        elif key == "enable_starfield":
            app.enable_starfield = val
        elif key == "enable_aurora":
            app.enable_aurora = val
        elif key == "enable_spectrum":
            # spectrum is a live subprocess — only restart on enable change
            if val and app.spectrum is None and app.enable_spectrum is False:
                app.enable_spectrum = True
                try:
                    from .data import SpectrumFeed
                    app.spectrum = SpectrumFeed(bars=16)
                    app.spectrum.start()
                except Exception:
                    app.spectrum = None
            elif not val and app.spectrum is not None:
                try:
                    app.spectrum.stop()
                except Exception:
                    pass
                app.spectrum = None
                app.enable_spectrum = False
            else:
                app.enable_spectrum = val
        else:
            setattr(app, key, val)
    app.mode = name
    return True


def next_mode(current):
    """Cycle to the next mode name (wraps)."""
    try:
        i = MODE_ORDER.index((current or "").upper())
    except ValueError:
        i = -1
    return MODE_ORDER[(i + 1) % len(MODE_ORDER)]
