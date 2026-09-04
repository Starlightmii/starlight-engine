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
