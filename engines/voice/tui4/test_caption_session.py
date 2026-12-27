"""F8 owns captions only while visible, and parks before a bench handoff."""
import asyncio
import json
import queue
import threading
import time

from textual.app import App, ComposeResult

from engines.voice.tui4.caption_session import CaptionSession
from engines.voice.tui4.kitwidgets import SttCaption, SttFinals
from engines.voice.tui4.pages import stt
from engines.voice.tui4.pages.stt import SttPage
from engines.voice.tui4.store import STORE


def test_bench_final_is_timed_at_commit_and_clears_the_previous_partial():
    """Run the ASR websocket loop without a server, device or audio player."""
    class Peer:
        def __init__(self):
            self.events = asyncio.Queue()
            self.commits = 0

        async def recv(self):
            return json.dumps(await self.events.get())

        async def send(self, message):
            if isinstance(message, bytes):
                if not self.commits:
                    await self.events.put({"type": "transcript.partial",
                                           "committed": "first", "provisional": "word"})
                return
            event = json.loads(message)["type"]
            if event == "session.start":
                await self.events.put({"type": "session.created"})
            if event == "input.commit":
                self.commits += 1
                timing = {"commit_to_final_ms": 38, "first_partial_ms": 156} if self.commits == 1 else {}
                await self.events.put({"type": "transcript.final", "text": "the final", "timing": timing})

    async def run():
        state = stt._State()
        state.hidden = False
        state.quiet.extend([0] * 24)
        audio = queue.Queue()
        peer = Peer()
        connection = stt.ASRClient(audio, state)
        task = asyncio.create_task(connection._session(peer, True))
        try:
            for turn in (1, 2):
                audio.put_nowait(b"\x00\x40" * 1600)
                for _ in range(200):
                    if state.n_finals == turn or task.done():
                        break
                    await asyncio.sleep(.02)
                assert state.n_finals == peer.commits == turn
                assert not state.committed and not state.provisional and not state.partial
                if turn == 1:
                    assert list(state.lat) == [156] and state.finals[-1][1] == 38
                else:
                    # With no partial at all, the end marker must still be sent.
                    assert not state.lat and state.finals[-1][1] >= 0
        finally:
            state.hidden = True
            state.generation += 1
            await asyncio.wait_for(task, 1)
        assert not state.connected and not state.utt_open
    asyncio.run(run())


def test_bench_custom_host_is_labelled_without_connection_details():
    source = stt._resolve({"backend": "service",
                           "service_ws": "wss://test:secret@asr.example:9443/v1/?token=private"})
    assert source[2] == "service asr.example:9443"
    for bad in (float("inf"), -1, None, "1", False):
        assert stt._measured_ms(bad) == -1
    assert stt._measured_ms(0) == 0


def test_lost_acquire_reply_does_not_replay_or_start_bench_early(monkeypatch):
    from engines.voice.tui4 import caption_session
    monkeypatch.setattr(caption_session, "_UNCONFIRMED_TTL", .25)
    sent, parked = threading.Event(), threading.Event()
    calls = []

    def no_reply(action, token):
        calls.append(action)
        sent.set()
        raise TimeoutError

    lease = CaptionSession(no_reply, retry_s=.01)
    try:
        lease.set_visible(True)
        assert sent.wait(1)
        lease.set_visible(False, parked=parked.set)
        assert not parked.wait(.06)
        assert parked.wait(1) and calls == ["acquire"]
    finally:
        lease.close()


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
