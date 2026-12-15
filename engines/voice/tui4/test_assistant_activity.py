"""Sleep/task status must stay visible even if capture is muted."""
import asyncio
import time
from engines.voice.tui4.app import StarlightApp,TopBar
from engines.voice.tui4.store import STORE
from engines.voice.tui4.test_snapshots import _patch_canned_engine
from engines.voice.tui4 import activity_view

def test_activity_stale_does_not_claim_running():
    data={"active":[{"phase":"tool","label":"calculator","updated":1}]}
    assert activity_view.active(activity_view.view({"activity":data},stale=True)) is None

def test_sleep_and_tool_activity_visible_at_all_sizes(monkeypatch):
    _patch_canned_engine(monkeypatch)
    from engines.voice.tui4.pages import setup
    monkeypatch.setattr(setup,"setup_done",lambda:{"completed":True})
    STORE.refresh(force=True)
    stats=dict(STORE.get("stats") or {})
    stats.update(mic_muted=True,voice_loop_enabled=True,post_wake=False,
                 activity={"assistant":{"sleeping":True,"wake_listener":False,"notes":3,"temporary":2},
                 "counts":{"tasks":4,"tools":5,"completed":4,"errors":0},
                 "active":[],"recent":[],"pending_approvals":[]})
    STORE._set("stats",stats,"test")
    async def run():
        app=StarlightApp(no_login=True)
        async with app.run_test(size=(188,45)) as pilot:
            await pilot.pause(.25)
            for size in ((188,45),(120,40),(100,30),(80,24)):
                await pilot.resize_terminal(*size)
                await pilot.pause(.12)
                STORE._set("stats",stats,"test")
                page=app.query_one("#page-dash")
                page._poll()
                app.query_one(TopBar).render_from(app)
                await pilot.pause(.15)
                card=page.query_one("#assistant-activity-card")
                assert card.display and card.region.height>=3 and card.region.bottom<=size[1],(size,card.region)
                svg=app.export_screenshot()
                assert "SLEEPING" in svg,(size,"sleep state missing")
                if size[0]>=120 and size[1]>=40:
                    assert "working" in svg
            stats["activity"]["assistant"]["sleeping"]=False
            stats["activity"]["active"]=[{"id":"t1","persona":"moonlight","phase":"tool","label":"calculator",
                                          "updated":time.time(),"started":time.time(),"status":"running"}]
            STORE._set("stats",stats,"test")
            await pilot.resize_terminal(188,45)
            await pilot.pause(.15)
            page._poll()
            app.query_one(TopBar).render_from(app)
            await pilot.pause(.15)
            svg=app.export_screenshot()
            assert "calculator" in svg and "using" in svg
    asyncio.run(run())
