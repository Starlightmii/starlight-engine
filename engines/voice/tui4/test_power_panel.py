"""F11 keyboard, layout and write isolation. Never use a live control transport."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest
from textual.widgets import Input, Static

from . import power, power_panel
from .app import StarlightApp
from .composer import Composer
from .power_panel import PowerPanel
from .store import STORE


def _status():
    return {
        "ok": True, "mode": "boost", "gpu": {"starlight_mib": 5050},
        "components": {key: {"enabled": True, "ready": True, "gpu_mib": mib}
                       for key, mib in zip(("stt", "llm", "tts"), (1250, 2800, 1000))},
        "wake_lock": {"locked": False, "listener": "off"},
    }


@pytest.fixture
def local(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    monkeypatch.setattr(STORE, "_m", {})
    STORE._set("core_up", True, "fixture")
    STORE._set("stats", {"mic_muted": True, "activity": {"active": []}}, "fixture")
    state = SimpleNamespace(status=_status(), reads=0, writes=[], notices=[], lost=False, chat=[])

    def read():
        state.reads += 1
        return deepcopy(state.status)

    def write(path, body):
        state.writes.append((path, body))
        if state.lost:
            raise power.runtime_control.ControlError("Lost receipt", uncertain=True)
        if path == "/power/lock":
            state.status["wake_lock"]["locked"] = True
            # Deliberately simulate an unhelpful service echoing sensitive input.
            return {"ok": True, "message": "Echo " + body["phrase"].upper()}
        if path == "/power/unlock":
            state.status["wake_lock"]["locked"] = False
        if "mode" in body:
            state.status["mode"] = body["mode"]
        return {"ok": True, "message": "Applied"}

    engine = SimpleNamespace(power_status=read, change_power=write)
    monkeypatch.setattr(power, "ENGINE", engine)
    monkeypatch.setattr(power_panel, "ENGINE", engine)
    monkeypatch.setattr(Composer, "send", lambda *args, **kw: state.chat.append(args))
    monkeypatch.setattr(StarlightApp, "notice", lambda app, *args: state.notices.append(args))
    return state


async def _open(pilot):
    await pilot.press("f11")
    await pilot.pause(.15)
    assert isinstance(pilot.app.screen, PowerPanel)
    return pilot.app.screen


def test_read_only_open_resize_then_one_explicit_apply(local):
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            panel = await _open(pilot)
            assert local.reads == 1 and not local.writes
            assert "5,050 MiB" in str(panel.query_one("#power-reading", Static).render())
            assert "Mic paused" in str(panel.query_one("#power-wake", Static).render())
            assert panel.query_one("#power-apply").disabled
            await pilot.press("tab", "tab")
            assert app.screen is panel
            await pilot.click("#mode-boost")
            assert panel.query_one("#power-apply").disabled
            await pilot.click("#mode-balanced")
            assert not panel.query_one("#power-apply").disabled
            assert not local.writes
            await pilot.resize_terminal(80, 24)
            await pilot.pause(.15)
            assert panel.query_one("#power-apply").region.bottom <= 24
            await pilot.click("#power-apply")
            await pilot.pause(.2)
            assert len(local.writes) == 1
            assert local.writes[0][1]["mode"] == "balanced"
            assert local.reads == 2 and panel.query_one("#power-apply").disabled
            assert panel.query_one("#mode-balanced").has_class("current")
            await pilot.press("escape")
            await pilot.pause(.2)
            assert len(app.screen_stack) == 1
            assert app.has_class("compact") and app.has_class("short")
            assert app.query_one("#compact-exchange").region.height >= 2
            assert not app.query_one("#dash-main").display
            assert not local.chat
    asyncio.run(run())


def test_refresh_preserves_draft_and_secret_never_reaches_chat(local):
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(91, 28)) as pilot:
            app._muted = True
            panel = await _open(pilot)
            field = panel.query_one("#power-phrase", Input)
            field.focus()
            await pilot.press("r", "m", "space", "x")
            assert field.value == "rm x" and field.password
            assert local.reads == 1 and not local.writes
            assert "rm x" not in app.export_screenshot().lower()
            panel.action_refresh_status()
            await pilot.pause(.1)
            assert field.has_focus and field.value == "rm x"
            await pilot.press("enter")
            await pilot.pause(.2)
            assert local.writes == [("/power/lock", {"phrase": "rm x", "audible": False})]
            assert not field.value and not field.display
            assert panel.query_one("#mode-power_save").disabled
            assert "rm x" not in str(local.notices).lower() + app._speak_msg.lower()
            assert "rm x" not in str(panel.query_one("#power-feedback").render()).lower()
            await pilot.click("#power-lock")
            await pilot.pause(.2)
            assert field.display and len(local.writes) == 2
            assert local.writes[-1][0] == "/power/unlock"
            field.value = "discarded draft"
            await pilot.press("f11")
            assert len(app.screen_stack) == 1 and not field.value
            assert not local.chat
    asyncio.run(run())


def test_partial_report_preserves_only_confirmed_manual_unlock(local):
    async def run():
        local.status = {"ok": False, "mode": "partial", "errors": ["GPU sample unavailable"],
                        "wake_lock": {"locked": True, "listener": "unavailable"}}
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            panel = await _open(pilot)
            assert panel.query_one("#mode-boost").disabled
            assert panel.query_one("#unit-llm").disabled
            assert not panel.query_one("#power-lock").disabled
            assert "GPU sample unavailable" in str(panel.query_one("#power-feedback").render())
            await pilot.click("#power-lock")
            await pilot.pause(.15)
            assert len(local.writes) == 1 and local.writes[0][0] == "/power/unlock"
            assert panel.query_one("#power-lock").disabled
            assert panel.query_one("#mode-balanced").disabled
            assert panel.query_one("#power-phrase").disabled
    asyncio.run(run())


def test_uncertain_response_rechecks_without_replay_and_drops_stale_target(local):
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(110, 35)) as pilot:
            panel = await _open(pilot)
            await pilot.click("#unit-stt")
            assert panel._choice == ("component", "stt", False)
            local.status["components"]["stt"]["enabled"] = False
            panel.action_refresh_status()
            await pilot.pause(.15)
            assert not panel._choice and panel.query_one("#power-apply").disabled
            await pilot.click("#unit-llm")
            local.lost = True
            await pilot.click("#power-apply")
            await pilot.pause(.2)
            assert len(local.writes) == 1 and local.writes[0][1]["enabled"] is False
            assert local.reads == 3
            assert "Unconfirmed" in str(panel.query_one("#power-feedback").render())
            await pilot.press("r")
            await pilot.pause(.15)
            assert local.reads == 4 and len(local.writes) == 1
            assert panel.query_one("#power-apply").disabled
            local.status = {"ok": True, "components": "broken"}
            panel.action_refresh_status()
            await pilot.pause(.1)
            assert "unavailable" in str(panel.query_one("#power-reading").render())
            assert panel.query_one("#power-lock").disabled
            assert panel.query_one("#unit-stt").disabled and panel.query_one("#mode-boost").disabled
            assert len(local.writes) == 1
    asyncio.run(run())
