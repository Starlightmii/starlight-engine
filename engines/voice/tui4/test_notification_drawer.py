"""Notification drawer truthfulness: clear is durable, unread clears, list scrolls."""
from __future__ import annotations

import asyncio
import time

from engines.voice.tui4.app import StarlightApp
from engines.voice.tui4.drawer import DrawerScreen, NotifList
from engines.voice.tui4.store import STORE


def _seed_alert() -> None:
    STORE._set("core_up", True, "test")
    STORE._set("voice_diagnostics", {
        "alerts": [{
            "level": "warn",
            "key": "slow_asr",
            "message": "ASR slow · 430 ms",
            "ts": time.time() - 1,
        }],
    }, "test")


def test_drawer_clear_persists_and_unread_clears(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")

    async def run():
        _seed_alert()
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(0.25)
            app.notice("ok", "saved", "wake words saved")
            await pilot.pause()
            await pilot.press("n")
            await pilot.pause(0.15)
            assert isinstance(app.screen, DrawerScreen)
            listing = app.screen.query_one(NotifList)
            text = listing.render().plain
            assert "saved" in text and "Voice · slow asr" in text
            assert "2 unread" in text

            # `c` must clear the app's history, not only this open copy.
            await pilot.press("c")
            await pilot.pause(0.1)
            assert app._notices == []
            assert "no notifications yet" in listing.render().plain
            await pilot.press("escape")
            await pilot.pause(0.1)
            await pilot.press("n")
            await pilot.pause(0.15)
            assert isinstance(app.screen, DrawerScreen)
            assert ("no notifications yet"
                    in app.screen.query_one(NotifList).render().plain)
            await pilot.press("escape")
            await pilot.pause(0.1)

            # New notices arrive unread, then drop their dots after viewing.
            app.notice("warn", "after", "new body")
            await pilot.press("n")
            await pilot.pause(0.15)
            first = app.screen.query_one(NotifList).render().plain
            assert "after" in first and "1 unread" in first
            await pilot.press("escape")
            await pilot.pause(0.1)
            await pilot.press("n")
            await pilot.pause(0.15)
            second = app.screen.query_one(NotifList).render().plain
            assert "after" in second and "0 unread" in second

    asyncio.run(run())


def test_drawer_scrolls_long_history_and_fits_narrow_terminal(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(0.25)
            for i in range(18):
                app.notice("info", f"notice {i}", "a message that wraps a line")
            await pilot.pause()
            await pilot.press("n")
            await pilot.pause(0.15)
            body = app.screen.query_one("#drawer-body")
            assert body.max_scroll_y > 0
            await pilot.press("pagedown")
            await pilot.pause(0.2)
            assert body.scroll_y > 0

            await pilot.resize_terminal(44, 16)
            await pilot.pause(0.2)
            drawer = app.screen.query_one("#drawer-card")
            assert drawer.region.width <= 44

    asyncio.run(run())
