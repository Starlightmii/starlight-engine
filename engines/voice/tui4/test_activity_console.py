"""Activity Console view-model and TUI interaction regression tests."""
from __future__ import annotations

import asyncio
import time

from textual.widgets import Static

from . import activity_view
from .activity_console import ActivityConsole, recent_rows, render_snapshot
from .app import StarlightApp
from .pages import setup
from .test_snapshots import _patch_canned_engine


_COLORS = {key: "white" for key in ("amber", "mint", "muted", "text", "cyan", "rose", "faint", "lav")}


def _data() -> dict:
    now = time.time()
    return {
        "active": [{"label":"searching docs", "started":now - 2, "updated":now, "persona":"moonlight"}],
        "counts": {"tools":2, "tasks":1, "completed":0, "errors":1},
        "pending_approvals": [{"id":"starlight-test-id", "expires":now + 60}],
        "recent": [
            {"label":"compose reply", "status":"running", "phase":"answering", "at":now - 3},
            {"label":"find_apps", "status":"completed", "phase":"tool", "ms":42, "at":now - 2},
            {"label":"open_project", "status":"error", "phase":"tool", "ms":2, "at":now - 1},
        ],
    }


def test_activity_console_filters_and_disconnect():
    data = _data()
    assert [r["label"] for r in recent_rows(data, "tools")] == ["open_project", "find_apps"]
    assert [r["label"] for r in recent_rows(data, "attention")] == ["open_project"]
    status, stats, feed = render_snapshot(data, "all", _COLORS)
    assert "LIVE" in status.plain and "Tools 2" in stats.plain
    assert "42 ms" in feed.plain and "starlight-test-id" in feed.plain and "searching docs" in feed.plain
    data["stale"] = True
    status, _, feed = render_snapshot(data, "all", _COLORS, paused=True)
    assert "LAST KNOWN" in status.plain and "LIVE" not in status.plain
    assert "searching docs" not in feed.plain and "Current task state unavailable" in feed.plain
    assert "last known" in feed.plain


def test_starlight_activity_console_keyboard_and_pause(monkeypatch):
    _patch_canned_engine(monkeypatch)
    monkeypatch.setattr(setup, "setup_done", lambda: {"completed": True})
    current = _data()
    monkeypatch.setattr(activity_view, "view", lambda *args, **kwargs: current.copy())

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(.2)
            await pilot.press("f9")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, ActivityConsole)
            def output(key):
                return screen.query_one(f"#ac-{key}", Static).renderable.plain
            assert "LIVE" in output("title") and "compose reply" in output("body")
            await pilot.press("2")
            assert screen._filter == "tools"
            assert "find_apps" in output("body") and "compose reply" not in output("body")
            await pilot.press("3")
            assert "open_project" in output("body") and "find_apps" not in output("body")
            await pilot.press("p")
            current["recent"] = []
            paused_feed = screen.query_one("#ac-body", Static).renderable
            screen._paint()
            assert "VIEW PAUSED" in output("title") and "open_project" in output("body")
            assert screen.query_one("#ac-body", Static).renderable is paused_feed
            current["stale"] = True
            screen._paint()
            assert "DISCONNECTED" in output("title") and "open_project" in output("body")
            assert "Current task state unavailable" in output("body")
            current.pop("stale")
            current["active"] = [{"label": "new task"}]
            screen._paint()
            assert "VIEW PAUSED" in output("title") and "DISCONNECTED" not in output("title")
            assert "TASKS AT PAUSE" in output("body") and "APPROVALS AT PAUSE" in output("body")
            assert "searching docs" in output("body") and "new task" not in output("body")
            assert "open_project" in output("body")
            await pilot.press("p")
            assert "LIVE" in output("title") and "open_project" not in output("body")
            await pilot.press("escape")
            assert not isinstance(app.screen, ActivityConsole)
            await pilot.press("ctrl+p")
            await pilot.press(*"activity")
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ActivityConsole)
            await pilot.press("f9")
            assert not isinstance(app.screen, ActivityConsole)

    asyncio.run(run())


def test_chat_renders_active_tool_without_shadowing_elapsed(monkeypatch):
    _patch_canned_engine(monkeypatch)
    monkeypatch.setattr(setup, "setup_done", lambda: {"completed": True})
    from .store import STORE

    current = _data()
    active = current["active"][0]
    active["phase"] = "tool"
    monkeypatch.setattr(activity_view, "view", lambda *args, **kwargs: current.copy())

    async def run():
        app = StarlightApp(no_login=True, page="chat")
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(.2)
            STORE._set("tts_playing", False, "test")
            STORE._set("stats", {"barge_in": {"is_playing": False}}, "test")
            page = app.query_one("#page-chat")
            page._turn_refresh(active["started"] + 2)
            rendered = page.query_one("#chat-turn", Static).renderable.plain
            assert "using tool" in rendered
            assert "searching docs" in rendered
            assert "T+2.0s" in rendered

    asyncio.run(run())
