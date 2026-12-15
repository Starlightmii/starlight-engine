"""Shell navigation and shared mission-state checks."""
import asyncio
import time

from textual.widgets import Label

from engines.voice.tui4.app import StarlightApp, TabStrip
from engines.voice.tui4.mission_strip import MissionStrip, mission_signal
from engines.voice.tui4.store import STORE


def test_mission_signal_never_promotes_stale_or_unknown_activity():
    task = {"active": [{"phase": "tool", "label": "Run project tests", "updated": 2}]}
    assert mission_signal(None, task)[1] == "○ CONNECTING"
    assert mission_signal(False, task)[1] == "× ENGINE OFFLINE"
    assert mission_signal(True, None)[1] == "○ ACTIVITY UNAVAILABLE"
    assert mission_signal(True, {**task, "stale": True})[1] == "△ STALE TELEMETRY"
    assert mission_signal(True, task)[1:] == ("◉ USING TOOL", "Run project tests")
    assert mission_signal(True, {**task, "pending_approvals": [{}]})[1] == "◇ 1 TO REVIEW"


def test_header_tracks_model_discovery_and_preserves_running_task():
    provider = {"provider": "local", "model": "alias", "display_model": "New weights",
                "state": "ready"}
    data = {"provider": provider}
    assert mission_signal(True, data)[2] == "New weights"
    provider["state"] = "detecting"
    assert mission_signal(True, data)[1] == "○ DETECTING MODEL"
    provider["state"] = "unavailable"
    assert mission_signal(True, data)[1] == "△ MODEL UNAVAILABLE"
    data["active"] = [{"phase": "tool", "label": "Read notes", "model": "old",
                       "display_model": "Active weights"}]
    assert mission_signal(True, data, dashboard=True)[2] == "Active weights"
    assert mission_signal(True, data)[2] == "Read notes"


def test_cockpit_navigation_and_state_on_compact_and_wide_terminals(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    monkeypatch.setattr(STORE, "_m", {})

    async def run():
        STORE._set("core_up", True, "test")
        STORE._set("stats", {"activity": {"active": [], "provider": {"model": "local-test"}}}, "test")
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(.3)
            mission = app.query_one(MissionStrip)
            assert mission.destination == "dash"
            assert app.has_class("compact")
            assert "ENGINE READY" in str(mission.query_one("#mission-signal", Label).render())

            # Pointer navigation uses the exact same page action as F2/F5.
            tabs = app.query_one(TabStrip)
            start, _ = tabs._tab_hits["chat"]
            await pilot.click("#ts-tabs", offset=(start, 0))
            await pilot.pause(.2)
            assert mission.destination == "chat"
            assert app.query_one("#page-chat").display
            assert not app.query_one("#chat-rail").display
            chat = app.query_one("#page-chat")
            chat.action_toggle_events()
            await pilot.pause(.1)
            assert app.query_one("#chat-rail").display
            assert app.query_one("#chat-rail").region.y >= app.query_one("#chat-main").region.bottom
            chat.action_toggle_events()
            assert not app.query_one("#chat-rail").display
            assert "Conversation" in str(mission.query_one("#mission-destination", Label).render())
            await pilot.press("f5")
            await pilot.pause(.2)
            assert mission.destination == "settings"
            assert app.query_one("#page-settings").display

            await pilot.resize_terminal(140, 40)
            await pilot.pause(.3)
            mission.render_from(app)
            assert "Configure the engine" in str(mission.query_one("#mission-destination", Label).render())
            STORE._set("stats", {"activity": {"active": [], "pending_approvals": [{}]}}, "test")
            mission.render_from(app)
            assert "1 TO REVIEW" in str(mission.query_one("#mission-signal", Label).render())

            STORE._set("core_up", False, "test")
            mission.render_from(app)
            assert "ENGINE OFFLINE" in str(mission.query_one("#mission-signal", Label).render())
            await pilot.press("f12")
            await pilot.pause(.1)
            assert app.has_class("zen")

    asyncio.run(run())
