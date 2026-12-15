"""P8.3: UI poll cadence — the thing the "Refresh interval" setting drives.

Module-level holder (no circular imports): app → palette → settings, so
settings/palette can't import app. Pages read MS at mount and rebuild their
set_interval timers via reschedule() when the setting cycles.
"""
from __future__ import annotations

MS = 500                       # current UI poll cadence (dash + chat)
CYCLE = (250, 500, 1000, 2000)  # settings row cycle order


def next_ms(cur: int) -> int:
    return CYCLE[(CYCLE.index(cur) + 1) % len(CYCLE)] if cur in CYCLE else 500


def reschedule_pages(app) -> None:
    """Rebuild dash/chat poll timers at the new cadence (UI thread only)."""
    for pid in ("page-dash", "page-chat"):
        try:
            page = app.query_one(f"#{pid}")
        except Exception:
            continue  # page not mounted (modal up, etc.)
        if hasattr(page, "reschedule"):
            page.reschedule(MS / 1000)


def after_run(key: str, app) -> None:
    """Call from a WORKER thread right after settings.run(key)."""
    if key == "refresh":
        app.call_from_thread(reschedule_pages, app)

DEFAULT_MS = 500


def _preferences_path():
    from pathlib import Path
    import os
    root = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    return root / "starlight/tui/preferences.json"


def _validate_ms(value):
    if type(value) is not int or value not in CYCLE:
        raise ValueError("Refresh interval must be 250, 500, 1000 or 2000 milliseconds")
    return value


def restore():
    """Restore the saved owner preference before starting UI pollers."""
    import os
    global MS
    if os.environ.get("TUI4_FROZEN") == "1":
        return MS
    from ..atomic_preferences import read_json
    data = read_json(_preferences_path())
    value = _validate_ms(data.get("refresh_ms", DEFAULT_MS))
    MS = value
    return MS


def save_ms(value):
    """Persist first; a failed or uncertain save never claims a new cadence."""
    import os
    global MS
    value = _validate_ms(value)
    if os.environ.get("TUI4_FROZEN") != "1":
        from ..atomic_preferences import update_json
        update_json(_preferences_path(), lambda current: {**current, "refresh_ms": value})
    MS = value
    return value
