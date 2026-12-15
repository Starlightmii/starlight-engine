"""A temporarily small startup window must never strand the full dashboard."""
import asyncio
from engines.voice.tui4.app import StarlightApp,TopBar
from engines.voice.tui4.store import STORE
from engines.voice.tui4.test_snapshots import _patch_canned_engine

def test_resize_during_intro_restores_full_dashboard(monkeypatch):
    _patch_canned_engine(monkeypatch)
    monkeypatch.setattr(STORE,"_m",{})
    from engines.voice.tui4.pages import setup
    monkeypatch.setattr(setup,"setup_done",lambda:{"completed":True})
    STORE.refresh(force=True)
    STORE._set("stats",{"llm_mode":"local"},"test")
    STORE._set("llm_up",True,"test")
    async def run():
        app=StarlightApp(no_login=False)
        async with app.run_test(size=(80,24)) as pilot:
            await pilot.pause(.2)
            assert app.has_class("compact")
            await pilot.resize_terminal(188,45)
            await pilot.pause(.2)
            await pilot.press("enter")
            await pilot.pause(.4)
            assert not app.has_class("compact")
            assert app.has_class("wide")
            app._tick()
            app.query_one("#page-dash")._poll()
            await pilot.pause(.3)
            assert app.query_one("#dash-main").display
            assert not app.query_one("#dash-compact").display
            assert "TURNS" in app.export_screenshot()
    asyncio.run(run())

def test_tick_recovers_stale_layout_and_compact_health(monkeypatch):
    _patch_canned_engine(monkeypatch)
    monkeypatch.setattr(STORE,"_m",{})
    from engines.voice.tui4.pages import setup
    monkeypatch.setattr(setup,"setup_done",lambda:{"completed":True})
    STORE.refresh(force=True)
    STORE._set("stats",{"llm_mode":"local"},"test")
    STORE._set("llm_up",True,"test")
    async def run():
        app=StarlightApp(no_login=True)
        async with app.run_test(size=(188,45)) as pilot:
            await pilot.pause(.3)
            app.add_class("compact")
            app.query_one(TopBar).render_from(app)
            assert app._last_triad.get("llm") is True
            app._tick()
            await pilot.pause(.2)
            assert not app.has_class("compact")
            assert app.has_class("wide")
            app._tick()
            app.query_one("#page-dash")._poll()
            await pilot.pause(.3)
            assert app.query_one("#dash-main").display
            assert not app.query_one("#dash-compact").display
            assert "TURNS" in app.export_screenshot()
            await pilot.resize_terminal(80,24)
            await pilot.pause(.2)
            app._tick()
            assert app.has_class("compact")
            await pilot.resize_terminal(188,45)
            await pilot.pause(.2)
            app._tick()
            assert not app.has_class("compact")
    asyncio.run(run())
