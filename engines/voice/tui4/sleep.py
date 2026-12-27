"""The sleep screen — `z` (the kit's round-4 surface, screens4.py:529).

The 2 a.m. screen: her orb dimmed to idle, the clock, the quiet-hours
strip and what she last said. Everything on it is real:

* the clock — now;
* the quiet hours — the engine's config when it has them, "not set"
  otherwise (never invented);
* the alarm — the engine's, or none;
* the last thing she said — the last reply in the event ring.

Any key wakes the screen; ctrl+alt+q ends the quiet hours.
"""
from __future__ import annotations

import contextlib
import time

from textual.app import ComposeResult
from textual.containers import Center, Vertical
from textual.screen import Screen
from textual.widgets import Digits

from .kitwidgets import SleepInfo, StateOrb


def _last_said() -> str:
    """The last thing she said — from the event ring (the real one)."""
    from .store import STORE
    try:
        events = (STORE.get("events") or {}).get("events") or []
    except Exception:
        events = []
    for e in reversed(events):
        if e.get("event") == "ReplyText":
            text = str((e.get("data") or {}).get("text") or "").strip()
            if text:
                return text
    return "nothing yet"


def _quiet_hours() -> tuple | None:
    """The engine's quiet hours, when it has them."""
    from .store import STORE
    try:
        cfg = STORE.get("config") or {}
    except Exception:
        cfg = {}
    q = cfg.get("quiet_hours") or cfg.get("quiet") or {}
    if isinstance(q, dict) and q.get("start") is not None:
        try:
            return (float(q["start"]), float(q.get("end", 8)))
        except (TypeError, ValueError):
            return None
    return None


def _alarm() -> tuple | None:
    """The engine's alarm, when it has one: (hour, label)."""
    from .store import STORE
    try:
        cfg = STORE.get("config") or {}
    except Exception:
        cfg = {}
    a = cfg.get("alarm") or {}
    if isinstance(a, dict) and a.get("hour") is not None:
        try:
            return (float(a["hour"]), str(a.get("label") or "07:30"))
        except (TypeError, ValueError):
            return None
    return None


class SleepScreen(Screen):
    """`z` — the quiet-hours screen."""

    BINDINGS = [
        ("escape", "app.pop_screen", "Wake"),
        ("ctrl+alt+q", "wake_up", "End quiet hours"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="sleep-stack"):
            yield StateOrb("idle", 0.1, 0.0, id="sleep-orb")
            with Center(id="sleep-clock-row"):
                yield Digits(self._clock(), id="sleep-clock")
            yield SleepInfo(now_h=(time.localtime().tm_hour
                                   + time.localtime().tm_min / 60),
                            quiet=_quiet_hours(), alarm=_alarm(),
                            last=_last_said(), id="sleep-info")

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        # the key that OPENED the screen also lands on it — "any key
        # wakes" would pop it on the same press. The first key is
        # swallowed; after that any key wakes.
        self._armed = False
        self._clock_timer = None

    @staticmethod
    def _clock() -> str:
        return time.strftime("%H:%M")

    def on_mount(self) -> None:
        self.set_timer(0.15, self._arm)
        self._clock_timer = self.set_interval(15.0, self._tick_clock)

    def on_unmount(self) -> None:
        with contextlib.suppress(Exception):
            self._clock_timer.stop()

    def _tick_clock(self) -> None:
        value = self._clock()
        with contextlib.suppress(Exception):
            clock = self.query_one("#sleep-clock", Digits)
            if clock.renderable != value:
                clock.update(value)

    def _arm(self) -> None:
        self._armed = True

    def on_key(self, event) -> None:
        # any key wakes the screen (the kit's r4: "any key wake the screen")
        if event.key == "ctrl+alt+q":
            return
        if not self._armed:
            event.stop()
            return
        self.app.pop_screen()
        event.stop()

    def action_wake_up(self) -> None:
        """End quiet hours: restore outbound voice and close the screen."""
        app = self.app
        if getattr(app, "_muted", False):
            setter = getattr(app, "set_outbound_muted", None)
            if callable(setter):
                setter(False, announce=False)
            else:
                app._muted = False
            with contextlib.suppress(Exception):
                app.flash("quiet hours ended · voice on")
        app.pop_screen()
