"""F8 owns captions only while visible, and parks before a bench handoff."""
import asyncio
import threading
import time

from textual.app import App, ComposeResult

from engines.voice.tui4.caption_session import CaptionSession
from engines.voice.tui4.kitwidgets import SttCaption, SttFinals
from engines.voice.tui4.pages.stt import SttPage
from engines.voice.tui4.store import STORE


def test_caption_lease_then_park_releases_before_optional_bench_callback():
    calls = []
    finished = threading.Event()
    started = threading.Event()

    def controller(action, token):
        calls.append(("api", action, token))
        if action == "acquire":
            started.set()
            return {"status": "ok", "token": "ticket", "ttl_s": 8}
        return {"status": "ok", "ttl_s": 8}

    lease = CaptionSession(controller, retry_s=.02)
    lease.set_visible(True)
    assert started.wait(1)
    lease.set_visible(False, parked=lambda: (calls.append(("bench",)), finished.set()))
    assert finished.wait(1)
    assert calls == [("api", "acquire", None), ("api", "release", "ticket"), ("bench",)]
    lease.close()


def test_partial_to_final_visible_in_f8_with_no_second_audio_client(monkeypatch):
    monkeypatch.delenv("TUI4_FROZEN", raising=False)
    calls = []
    def controller(action, token):
        calls.append(action)
        return {"status": "ok", "token": "ticket", "ttl_s": 8}
    monkeypatch.setattr("engines.voice.tui4.pages.stt.ENGINE.caption_session", controller)

    def stats(partial, caption_turn=True):
        STORE._set("stats", {"live_asr": {"active": True, "partial_count": 1,
                                           "last_partial": partial,
                                           "last_committed": "", "last_provisional": partial},
                             "stt_session": {"active": True, "caption_turn": caption_turn},
                             "capture": {"rms": .03}},
                   "audio fixture")

    class TestApp(App):
        def compose(self) -> ComposeResult:
            yield SttPage(id="fixture-stt")
        def flash(self, *args):
            pass

    async def run():
        STORE._set("core_up", True, "fixture")
        STORE._set("asr_up", None, "not probed")
        stale = {"event": "STTFinal", "timestamp": time.time() - 8,
                 "data": {"transcript": "old caption"}}
        STORE._set("timeline", {"timeline": [stale]}, "older ring")
        stats("previous partial", caption_turn=False)
        app = TestApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(.35)
            p = app.query_one("#fixture-stt", SttPage)
            assert calls == ["acquire"]
            assert not p._st.partial and not p._st.finals
            stats("listen lis")
            await pilot.pause(.25)
            assert "listen lis" in p.query_one(SttCaption).render().plain
            fresh = {"event": "STTFinal", "timestamp": time.time(),
                     "data": {"transcript": "listen listen", "asr_ms": 44}}
            STORE._set("events", {"events": [fresh]}, "fresh short ring")
            stats("", caption_turn=False)
            await pilot.pause(.25)
            assert "listen listen" in p.query_one(SttFinals).render().plain
            assert p._st.n_finals == 1
            assert not p._started  # originally F8 had a second WS and arecord
            p.display = False
            await pilot.pause(.25)
            assert calls == ["acquire", "release"]

    asyncio.run(run())
