"""Exercise clicks, keyboard focus and live task feedback with a fake engine."""
import asyncio
from threading import Event

from textual.widgets import Input, OptionList

from . import palette
from .app import ContextBar, StarlightApp, TabStrip
from .engine import EngineOffline
from .pages import chat, dash
from .test_snapshots import _patch_canned_engine


async def click_hint(pilot, key, offset=1):
    bar = pilot.app.query_one(ContextBar)
    for group, hits in bar._hit_ranges.items():
        for start, _, name in hits:
            if key == name:
                await pilot.click("#"+group, offset=(start+offset, 0))
                await pilot.pause(.05)
                return
    raise AssertionError((key, bar._hit_ranges, pilot.app.focused))


def test_controls_and_focus(monkeypatch):
    _patch_canned_engine(monkeypatch)

    async def exercise():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(144, 42)) as pilot:
            await pilot.pause(.2)
            await click_hint(pilot, "ctrl+s")
            assert app.voice_shader == "live"
            await click_hint(pilot, "ctrl+g")
            assert app.motion_paused
            await click_hint(pilot, "F10")
            assert app.has_class("voice-view")
            await click_hint(pilot, "F10")
            tabs = app.query_one(TabStrip)
            left, _ = tabs._tab_hits["chat"]
            await pilot.hover("#ts-tabs", offset=(left, 0))
            assert tabs._hover_page == "chat"
            await pilot.click("#ts-under", offset=(left, 0))
            assert app.query_one("#page-chat").display
            await click_hint(pilot, "e")
            assert not app.query_one("#chat-rail").display
            await pilot.press("/", "a", "b")
            field = app.query_one("#chat-input")
            assert field.has_focus and field.value == "ab"
            await click_hint(pilot, "esc")
            assert app.focused.id == "page-chat" and field.value == "ab"
            await pilot.click("#chat-input")
            await pilot.press("escape")
            assert app.focused.id == "page-chat" and field.value == "ab"
            await pilot.resize_terminal(80, 24)
            await pilot.press("f1")
            await click_hint(pilot, "F9")
            assert type(app.screen).__name__ == "ActivityConsole"
            await pilot.press("escape", "slash", "m", "escape")
            assert app.focused.id == "page-dash"
            assert app.query_one("#speak-input").value == "m"
            assert not app._mic_muted

    asyncio.run(exercise())


def test_palette_click_no_match_and_keyboard(monkeypatch):
    _patch_canned_engine(monkeypatch)
    monkeypatch.setattr(palette, "actions", lambda: [])

    async def exercise():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(124, 38)) as pilot:
            await pilot.pause(.15)
            await click_hint(pilot, "ctrl+p")
            pal = app.screen
            assert isinstance(pal, palette.Palette)
            field = pal.query_one(Input)
            field.value = "zzzzzzzzzzz"
            await pilot.pause()
            await pilot.press("enter")
            assert app.screen is pal and field.has_focus
            field.value = "Go chat"
            await pilot.pause()
            assert pal.query_one(OptionList).highlighted == 0
            await pilot.click("#pal-list", offset=(4, 1))
            await pilot.pause(.2)
            assert app.query_one("#page-chat").display
            await pilot.press("ctrl+p")
            app.screen.query_one(Input).value = "Toggle voice view"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause(.2)
            assert app.has_class("voice-view")
    asyncio.run(exercise())


def test_sending_does_not_block_or_destroy_the_next_draft(monkeypatch):
    _patch_canned_engine(monkeypatch)
    attempted, release = Event(), Event()
    sent = []

    class Fake:
        def chat(self, text, **kwargs):
            sent.append(text)
            attempted.set()
            release.wait(4)
            if text != "hello":
                raise EngineOffline()
            return {"status": "accepted"}

    monkeypatch.setattr(dash, "ENGINE", Fake())
    monkeypatch.setattr(chat, "ENGINE", Fake())

    async def exercise():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(.15)
            field = app.query_one("#speak-input")
            field.value = "one"
            try:
                await pilot.click("#voice-submit")
                assert await asyncio.to_thread(attempted.wait, 1)
                field.value = "two"
                await pilot.press("enter")
                assert sent == ["one"] and field.value == "two"
                await pilot.press("f2")
                assert app.query_one("#page-chat").display
            finally:
                release.set()
            await pilot.pause(.2)
            assert field.value == "two"
            field.value = ""
            await pilot.press("f1", "slash", "ctrl+r")
            assert field.value == "one"
            await pilot.press("f2")
            other = app.query_one("#chat-input")
            other.value = "failed"
            await pilot.click("#chat-submit")
            await pilot.pause(.15)
            assert other.value == "failed"
            other.value = "hello"
            await pilot.click("#chat-submit")
            await pilot.pause(.15)
            assert not other.value and sent == ["one", "failed", "hello"]
            assert "sent" in app._speak_msg

    asyncio.run(exercise())



def test_theme_preview_and_help_fit_a_tiled_window(monkeypatch):
    from .themes import ThemeScreen, ThemeSwatch
    from .app import HelpOverlay

    _patch_canned_engine(monkeypatch)

    async def exercise():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            orig = app.theme
            await pilot.press("ctrl+t")
            await pilot.pause(.15)
            picker = app.screen
            assert isinstance(picker, ThemeScreen) and picker.columns == 2
            swatches = picker.query(ThemeSwatch)
            other = swatches[picker.sel ^ 1]
            await pilot.click(other, offset=(4, 1))
            assert app.theme == other.th.name != orig
            await pilot.click("#theme-cancel")
            assert app.theme == orig
            await pilot.press("ctrl+t", "down")
            picker = app.screen
            assert app.theme != orig
            await pilot.resize_terminal(133, 42)
            await pilot.pause(.2)
            assert picker.columns == 3
            preview = app.theme
            await pilot.click("#theme-apply")
            assert app.theme == preview and app.screen is app.screen_stack[0]
            await pilot.resize_terminal(80, 24)
            await pilot.press("ctrl+h")
            await pilot.pause(.2)
            help_screen = app.screen
            assert isinstance(help_screen, HelpOverlay)
            pane = help_screen.query_one("#help-scroll")
            assert pane.max_scroll_y > 0
            await pilot.press("pagedown")
            await pilot.pause(.3)
            assert pane.scroll_y > 0
            await pilot.click("#help-close")
            assert app.screen is app.screen_stack[0]

    asyncio.run(exercise())


def test_settings_controls_use_the_real_commands(monkeypatch):
    from .pages.settings_kit import SettingsKitPage, SettingRow
    _patch_canned_engine(monkeypatch)
    monkeypatch.setattr(SettingsKitPage, "_reload", lambda self: None)
    calls = []

    async def exercise():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(140, 42)) as pilot:
            await pilot.press("f5")
            page = app.query_one(SettingsKitPage)
            monkeypatch.setattr(page, "_apply_key", lambda key: calls.append(key))
            monkeypatch.setattr(page, "_nudge_bg", lambda key, d: calls.append((key, d)))
            page._apply_rows([
                ("Voice", "Test switch", "on", "toggle", "heartbeat"),
                ("Voice", "Test threshold", "0.4", "cycle", "vad_gate_thr"),
                ("Voice", "Test meter", "0", "live", "meter"),
            ])
            await pilot.pause(.25)
            rows = {row.spec["key"]: row for row in page.query(SettingRow)}
            await pilot.click(rows["heartbeat"]._label)
            assert page._sel_key == "heartbeat" and not calls
            await pilot.click(rows["heartbeat"]._ctrl)
            assert calls == ["heartbeat"]
            control = rows["vad_gate_thr"]._ctrl
            await pilot.click(control, offset=(1, 0))
            await pilot.click(control, offset=(control.size.width-1, 0))
            assert calls[1:] == [("vad_gate_thr", -1), ("vad_gate_thr", 1)]
            await pilot.click(rows["meter"]._ctrl)
            assert page._sel_key == "meter" and len(calls) == 3
            await pilot.press("slash")
            page.query_one("#set-filter", Input).value = "zzzxxx"
            await pilot.pause(.2)
            assert not page._visible_specs and page.query(".settings-empty")
            await pilot.press("enter", "escape")
            await pilot.pause(.2)
            assert len(page._visible_specs) == 3 and page.has_focus and len(calls) == 3

    asyncio.run(exercise())
