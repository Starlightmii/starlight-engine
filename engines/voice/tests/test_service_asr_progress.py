"""Decoder progress must prevent false stalls without masking genuine failures."""
from __future__ import annotations

import ast
import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest
import service_asr as S


@pytest.fixture
def stream_state(monkeypatch):
    clock = SimpleNamespace(mono=100.0, wall=1000.0)
    fake_time = SimpleNamespace(monotonic=lambda: clock.mono,
                                time=lambda: clock.wall,
                                sleep=lambda _: pytest.fail("No readiness polling in this fixture"))
    monkeypatch.setattr(S, "time", fake_time)
    monkeypatch.setattr(S, "get_asr_config", lambda: {
        "backend": "service", "service_http": "http://fixture.invalid",
        "service_ws": "ws://fixture.invalid/stream"})
    monkeypatch.setattr(S.ServiceASRStream, "_ensure_gate", lambda self: None)

    class Worker:
        def __init__(self, **kwargs):
            self.alive = False
        def start(self):
            self.alive = True
        def is_alive(self):
            return self.alive
        def join(self, timeout=None):
            self.alive = False

    monkeypatch.setattr(S, "threading", SimpleNamespace(
        Thread=Worker, RLock=threading.RLock, Event=threading.Event,
        current_thread=threading.current_thread))
    stream = S.ServiceASRStream()
    assert stream.start()
    stream._connected.set()
    state = SimpleNamespace(stream=stream, clock=clock, events=[])
    state.pipe = SimpleNamespace(live_asr=stream, _asr_timed_out=False,
                                 _speech_start_ts=clock.wall - 6)

    # Execute the actual pure guard statement from the capture loop, without
    # constructing a microphone, model, VoicePipeline, or service listener.
    source = Path(S.__file__).with_name("main.py")
    tree = ast.parse(source.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "VoicePipeline")
    loop = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "_loop")
    guard = next(n for n in ast.walk(loop) if (
        isinstance(n, ast.If) and n.body and isinstance(n.body[0], ast.Assign)
        and any(isinstance(t, ast.Attribute) and t.attr == "_asr_timed_out"
                for t in n.body[0].targets)))
    function = ast.FunctionDef(
        name="tick", args=ast.arguments(posonlyargs=[], args=[ast.arg(arg="self")],
        kwonlyargs=[], kw_defaults=[], defaults=[]), body=[copy.deepcopy(guard)],
        decorator_list=[])
    module = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
    namespace = {"time": fake_time, "_asr_live_on": lambda: True,
                 "log_event": lambda name, data: state.events.append((name, data)),
                 "logger": SimpleNamespace(error=lambda *args: None)}
    exec(compile(module, str(source), "exec"), namespace)
    state.tick = lambda: namespace["tick"](state.pipe)

    def advance(seconds):
        clock.mono += seconds
        clock.wall += seconds
    state.advance = advance

    def receive(*messages):
        class Socket:
            async def recv(self):
                if pending:
                    return json.dumps(pending.pop(0))
                raise asyncio.CancelledError()
        pending = list(messages)
        async def run():
            try:
                await stream._recv_loop(Socket())
            except asyncio.CancelledError:
                pass
        asyncio.run(run())
    state.receive = receive
    return state


def ack(processed, dropped=0):
    return {"type": "ack", "rx_frames": 100, "processed_frames": processed,
            "dropped_frames": dropped, "rx_ms": 8000}


def test_advancing_decoder_without_words_is_not_a_stalled_stream(stream_state):
    state = stream_state
    for frames in (10, 20, 30):
        state.advance(2)
        state.receive(ack(frames))
        state.tick()
        assert state.stream.active
        assert not state.pipe._asr_timed_out
        assert not state.stream._cancelled
    assert state.stream.last_partial == ""
    assert state.events == []


@pytest.mark.parametrize("processed", [10, 9])
def test_duplicate_or_decreasing_ack_cannot_renew_progress(stream_state, processed):
    state = stream_state
    state.receive(ack(10))
    state.advance(5.1)
    state.receive(ack(processed))
    state.tick()
    assert state.pipe._asr_timed_out
    assert state.stream._cancelled
    assert len(state.events) == 1


@pytest.mark.parametrize("processed", [None, True, "20", -1, 1.5, {}, []])
def test_invalid_counter_cannot_extend_a_stream(stream_state, processed):
    state = stream_state
    state.receive(ack(processed))
    state.tick()
    assert state.pipe._asr_timed_out
    assert state.stream._cancelled


def test_missing_ack_and_transcript_still_trigger_bounded_fallback(stream_state):
    state = stream_state
    state.tick()
    assert state.pipe._asr_timed_out
    assert state.stream._cancelled
    assert state.events[0][0] == "ASRTimeout"


@pytest.mark.parametrize("failure", [
    ack(20, dropped=1),
    {"type": "error", "code": "timeout", "message": "synthetic decoder timeout", "retryable": True},
])
def test_progress_cannot_mask_transport_or_decoder_failure(stream_state, failure):
    state = stream_state
    state.receive(ack(10), failure)
    assert state.stream._connect_failed.is_set()
    state.tick()
    assert state.pipe._asr_timed_out
    assert state.stream._cancelled


def test_new_capture_does_not_inherit_previous_progress(stream_state):
    state = stream_state
    state.receive(ack(50))
    state.stream.cancel()
    assert state.stream.start()
    state.tick()
    assert state.pipe._asr_timed_out
    assert state.stream._cancelled


def test_late_previous_generation_ack_is_ignored(stream_state):
    state = stream_state
    async def run():
        receiving, release = asyncio.Event(), asyncio.Event()
        class Delayed:
            delivered = False
            async def recv(self):
                if self.delivered:
                    raise asyncio.CancelledError()
                receiving.set()
                await release.wait()
                self.delivered = True
                return json.dumps(ack(999))
        reader = asyncio.create_task(state.stream._recv_loop(Delayed()))
        await asyncio.wait_for(receiving.wait(), .5)
        state.stream.cancel()
        assert state.stream.start()
        release.set()
        try:
            await asyncio.wait_for(reader, .5)
        except asyncio.CancelledError:
            pass
    asyncio.run(run())
    assert state.stream.stats()["processed_frames"] == 0
    state.tick()
    assert state.pipe._asr_timed_out
    assert state.stream._cancelled


def test_progress_telemetry_has_real_monotonic_age(stream_state):
    state = stream_state
    state.receive(ack(20))
    state.advance(1.25)
    stats = state.stream.stats()
    assert stats["processed_frames"] == 20
    assert stats["progress_age_ms"] == 1250
    state.stream.cancel()
    assert state.stream.stats()["progress_age_ms"] is None


@pytest.mark.parametrize("final", ["", "synthetic final"])
def test_progress_does_not_change_authoritative_finalization(stream_state, final):
    state = stream_state
    state.stream._server_utt_open = True
    state.receive(ack(10), {"type": "transcript.final", "text": final})
    assert state.stream.finish(timeout=.01) == final
    assert not state.stream._connect_failed.is_set()
    assert not state.stream._cancelled


def test_legacy_stream_without_progress_api_keeps_existing_guard(stream_state):
    state = stream_state
    cancelled = []
    state.pipe.live_asr = SimpleNamespace(last_partial="", cancel=lambda: cancelled.append(True))
    state.tick()
    assert state.pipe._asr_timed_out
    assert cancelled == [True]
