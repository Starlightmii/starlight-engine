"""Every advertised key must be bound — the footer's promise.

The footer prints a key chip for every shortcut the current page
offers. A chip that no binding answers is a lie the user can see:
they press it and nothing happens. Three of them did (the STT page's
"f finals only" — the ACTION existed, the binding did not; the
settings' "←→ nudge" — the router was forward-only by design, so the
chip was dropped; the memory page's "enter open" — there is no cursor
to open). The settings' nudge is REAL now (settings.nudge steps a
number in either direction), so the chip is back.

A bound key is not enough: it has to REACH the app. While a focused
Input has the focus, Textual deletes every printable-key binding from
the chain (Input.check_consume_key) — so the dash's own "v" and the
app's "m"/"n"/"z" were dead whenever the speak bar held the focus.
The last test pins that.

This walks every page, collects the bindings that can actually fire
(page + app + shell) and asserts the footer's chips all resolve.
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("TUI4_FROZEN", "1")

from textual.widgets import Input  # noqa: E402

from engines.voice.tui4.app import ContextBar, StarlightApp  # noqa: E402

# the pages the footer has hints for
_PAGES = {
    "dash": "#page-dash", "chat": "#page-chat", "workers": "#page-workers",
    "miclab": "#page-miclab", "settings": "#page-settings",
    "doctor": "#page-doctor", "memory": "#page-memory", "stt": "#page-stt",
    "memory-history": "#page-memory",
}

# the key names Textual uses, per the glyph the footer prints
_ALIAS = {"/": "slash", "↑↓": ("up", "down"), "←→": ("left", "right")}


def _keys_of(src) -> set[str]:
    out: set[str] = set()
    for b in getattr(src, "BINDINGS", []) or []:
        key = b.key if hasattr(b, "key") else b[0]
        out |= {x.strip().lower() for x in str(key).split(",")}
    return out


def test_every_advertised_key_is_bound():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.4)
            home = app.screen_stack[0]
            for name, selector in _PAGES.items():
                page = home.query_one(selector)
                bound = (_keys_of(page) | _keys_of(app) | _keys_of(home))
                # "enter" in a text field is the Input's submit, not a
                # binding — the dash's speak bar and the chat's input
                # both send on enter.
                has_input = any(isinstance(w, Input)
                                for w in page.walk_children())
                missing = []
                for key, _label in ContextBar.HINTS[name]:
                    if key == "enter" and has_input:
                        continue
                    want = _ALIAS.get(key, key.lower())
                    want = (want,) if isinstance(want, str) else want
                    if not any(w in bound for w in want):
                        missing.append(key)
                assert not missing, f"{name}: advertised but not bound {missing}"
    asyncio.run(run())


def test_the_footer_hints_cover_every_page():
    assert set(ContextBar.HINTS) == set(_PAGES)
    for name, hints in ContextBar.HINTS.items():
        assert hints, name
        for key, label in hints:
            assert key and label, (name, key)


def test_the_dash_keeps_the_page_focus(monkeypatch):
    """A bound key has to REACH the app.

    While a focused Input holds the focus, Textual deletes every
    printable-key binding from the chain (Input.check_consume_key) — so
    the dash's own "v" and the app's "m"/"n"/"z" were DEAD whenever the
    speak bar had the focus, and the footer chips lied. The dash keeps
    the PAGE focus; "/" opens the bar, where the letters type again.
    """
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.6)
            page = app.query_one("#page-dash")
            assert app.focused is page, app.focused
            # Keep the application frozen during startup and isolate the
            # actual key binding from any owner microphone or live service.
            from engines.voice.tui4 import app as shell
            monkeypatch.setattr(shell, "_post", lambda path, body: True)
            monkeypatch.setattr(shell.STORE, "refresh_capture", lambda: None)
            monkeypatch.setenv("TUI4_FROZEN", "0")
            await pilot.press("m")
            await pilot.pause(0.2)
            assert app._mic_muted is True, app._speak_msg
            await pilot.press("m")
            await pilot.pause(0.2)
            assert app._mic_muted is False
            monkeypatch.setenv("TUI4_FROZEN", "1")
            # "/" opens the speak bar — and there the letters type
            await pilot.press("/")
            await pilot.pause(0.3)
            assert type(app.focused).__name__ == "CommandInput"
            await pilot.press("m")
            await pilot.pause(0.2)
            assert app.focused.value == "m"
    asyncio.run(run())


def test_the_chat_keeps_the_page_focus():
    """The same trap, on the page whose footer promises two letter keys.

    The chat's "e events" and "y copy reply" chips were dead the moment
    the field took the focus — a focused Input deletes every printable-
    key binding from the chain above it. The chat keeps the PAGE focus
    (the kit's own F2 frame draws the field unfocused); Enter opens it.
    """
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.6)
            await pilot.press("f2")
            await pilot.pause(0.4)
            page = app.query_one("#page-chat")
            assert app.focused is page, app.focused
            # "e" toggles the Events card — the chip is honest
            before = page._events_on
            await pilot.press("e")
            await pilot.pause(0.2)
            assert page._events_on is (not before)
            await pilot.press("e")
            await pilot.pause(0.2)
            assert page._events_on is before
            # Enter opens the field — and there the letters type
            await pilot.press("enter")
            await pilot.pause(0.3)
            assert type(app.focused).__name__ == "Input"
            await pilot.press("h")
            await pilot.press("i")
            await pilot.pause(0.2)
            assert app.focused.value == "hi"
    asyncio.run(run())
