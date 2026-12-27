"""Outbound mute is one app flag shared by dash, chat and the sleep screen."""
from __future__ import annotations

import asyncio

from textual.widgets import Input

from engines.voice.tui4.app import StarlightApp
from engines.voice.tui4.pages.chat import ChatPage
from engines.voice.tui4.sleep import SleepScreen


async def _mute_in(page, pilot) -> None:
    """Type /mute into the page's own input and submit it."""
    selector = "#chat-input" if isinstance(page, ChatPage) else "#speak-input"
    field = page.query_one(selector, Input)
    field.focus()
    await pilot.pause(0.05)
    field.value = "/mute"
    await pilot.press("enter")
    await pilot.pause(0.1)


def test_chat_and_dash_share_outbound_mute(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    sent: list[bool] = []

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            dash = app.query_one("#page-dash")
            chat = app.query_one("#page-chat")
            await pilot.press("f2")
            await pilot.pause(0.2)
            await _mute_in(chat, pilot)
            assert app._muted is True
            # Chat's send path must carry the shared flag.
            from engines.voice.tui4.composer import Composer

            def capture(self, engine, text, *, speak):
                sent.append(speak)

            monkeypatch.setattr(Composer, "send", capture)

            field = chat.query_one("#chat-input", Input)
            field.focus()
            field.value = "hello"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert sent and sent[-1] is False

            # Dashboard reflects the same state, and un-muting there also
            # reaches chat.
            await pilot.press("f1")
            await pilot.pause(0.2)
            placeholder = dash.query_one("#speak-input", Input).placeholder
            assert "muted" in placeholder.lower(), placeholder
            await _mute_in(dash, pilot)
            assert app._muted is False
            assert "muted" not in dash.query_one(
                "#speak-input", Input).placeholder.lower()
            await pilot.press("f2")
            await pilot.pause(0.2)
            field = chat.query_one("#chat-input", Input)
            field.focus()
            field.value = "again"
            await pilot.press("enter")
            await pilot.pause(0.1)
            assert sent[-1] is True

    asyncio.run(run())


def test_sleep_wake_up_action_restores_outbound_voice(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause(0.3)
            app.set_outbound_muted(True, announce=False)
            await pilot.press("z")
            await pilot.pause(0.25)
            assert isinstance(app.screen, SleepScreen)
            await pilot.press("ctrl+alt+q")
            await pilot.pause(0.25)
            assert not isinstance(app.screen, SleepScreen)
            assert app._muted is False
            # The screen also keeps a ticking clock and unmounts cleanly.
            await pilot.press("z")
            await pilot.pause(0.25)
            sleep = app.screen
            assert isinstance(sleep, SleepScreen)
            sleep._tick_clock()
            await pilot.press("x")
            await pilot.pause(0.25)
            assert not isinstance(app.screen, SleepScreen)

    asyncio.run(run())
