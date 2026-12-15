"""Capture-generation-safe ASR handoff through the actual pipeline method."""
from threading import Event, RLock, Thread
from types import SimpleNamespace

import pytest

import live_asr
from test_permissions_http import api


class Stream:
    def __init__(self, pipe):
        self.pipe = pipe
        self.sent = []
        self.cancelled = 0
    def send_chunk(self, chunk):
        # Pre-roll must only enter the stream published for this capture.
        assert self.pipe.live_asr is self
        self.sent.append(chunk)
    def cancel(self):
        self.cancelled += 1


@pytest.fixture
def pipeline(api):
    pipe = api.engine.PIPELINE
    pipe._asr_switch_lock = RLock()
    pipe._tts_state_lock = RLock()
    pipe._capture_generation = 11
    pipe._on_asr_partial = lambda text: None
    pipe.live_asr = Stream(pipe)
    return SimpleNamespace(pipe=pipe, engine=api.engine)


@pytest.mark.parametrize("reuse", [False, True])
def test_success_publishes_selected_stream_before_preroll(pipeline, monkeypatch, reuse):
    pipe = pipeline.pipe
    old = pipe.live_asr
    candidate = old if reuse else Stream(pipe)
    calls = []
    def choose(current, on_partial=None):
        calls.append((current, on_partial))
        return candidate, True
    monkeypatch.setattr(live_asr, "next_start", choose)
    frames = [object(), object()]
    result = pipeline.engine.VoicePipeline._start_live_asr(pipe, frames)
    assert result is True
    assert calls == [(old, pipe._on_asr_partial)]
    assert pipe.live_asr is candidate
    assert candidate.sent == frames and candidate.cancelled == 0
    if not reuse:
        assert old.sent == [] and old.cancelled == 0


def test_no_new_generation_does_not_publish_send_or_cancel(pipeline, monkeypatch):
    pipe = pipeline.pipe
    current = pipe.live_asr
    monkeypatch.setattr(live_asr, "next_start", lambda old, on_partial=None: (old, False))
    assert pipeline.engine.VoicePipeline._start_live_asr(pipe, [object()]) is False
    assert pipe.live_asr is current
    assert current.sent == [] and current.cancelled == 0


@pytest.mark.parametrize("reuse", [False, True])
def test_capture_generation_change_cancels_started_candidate_and_drops_preroll(pipeline, monkeypatch, reuse):
    pipe = pipeline.pipe
    old = pipe.live_asr
    candidate = old if reuse else Stream(pipe)
    def choose(current, on_partial=None):
        # The capture restart changes generation while the ASR startup releases
        # the state lock; no hardware or nondeterministic sleep is needed.
        with pipe._tts_state_lock:
            pipe._capture_generation += 1
        return candidate, True
    monkeypatch.setattr(live_asr, "next_start", choose)
    assert pipeline.engine.VoicePipeline._start_live_asr(pipe, [object()]) is False
    assert pipe.live_asr is old
    assert candidate.cancelled == 1 and candidate.sent == []
    if not reuse:
        assert old.cancelled == 0 and old.sent == []


def test_start_boundary_serializes_concurrent_selection(pipeline, monkeypatch):
    pipe = pipeline.pipe
    entered, release, second_called = Event(), Event(), Event()
    calls = []
    errors = []
    def choose(current, on_partial=None):
        calls.append(current)
        if len(calls) == 1:
            entered.set()
            assert release.wait(2)
        else:
            second_called.set()
        return current, False
    monkeypatch.setattr(live_asr, "next_start", choose)
    def invoke():
        try:
            assert pipeline.engine.VoicePipeline._start_live_asr(pipe) is False
        except BaseException as exc:
            errors.append(exc)
    first = Thread(target=invoke)
    second = Thread(target=invoke)
    first.start()
    assert entered.wait(2)
    second.start()
    # The second caller has started, but cannot select until the first yields.
    assert not second_called.wait(0.05)
    release.set()
    first.join(2)
    second.join(2)
    assert not first.is_alive() and not second.is_alive()
    assert second_called.is_set() and len(calls) == 2 and errors == []
