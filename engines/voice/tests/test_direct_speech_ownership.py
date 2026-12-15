"""Direct reply paths retain turn identity without hardware or model calls."""
import importlib.util
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
import voice_loop as V


@pytest.fixture
def direct(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "_direct_speech_pipeline_test", Path(V.__file__).with_name("main.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_tts_playing_watchdog", lambda: None)
    monkeypatch.setattr(module, "_assistant_sleeping", lambda: False)
    monkeypatch.setattr(module, "_selected_tts_base", lambda: "http://speech-a.invalid")
    monkeypatch.setattr(module, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(V, "tts_base", lambda: "http://speech-a.invalid")
    pipe = module.VoicePipeline.__new__(module.VoicePipeline)
    pipe._tts_state_lock = threading.RLock()
    pipe._tts_lease = None
    pipe._tts_endpoint = None
    pipe._tts_playing_since = 0.0
    pipe._tts_stop_time = 0.0
    pipe._capture_generation = 1
    pipe._quiet_interrupts = 0
    pipe.post_wake = False
    pipe.last_wake_persona = "moonlight"
    pipe._sysmon_spoke = {}
    pipe.barge_in = module.BargeInController()
    pipe.cmd_buf = SimpleNamespace(is_recording=False, cancel=lambda: None)
    pipe.live_asr = SimpleNamespace(cancel=lambda: None)
    state = SimpleNamespace(
        module=module, pipe=pipe, begin_id=11, begins=[], says=[], waits=[], cancels=[],
        playback={"playing": False}, unavailable=False, after_speak=None,
        speak_error=False, receipt={"status": "ok", "played": True, "queued": True},
    )
    def begin(**kwargs):
        state.begins.append(kwargs)
        return state.begin_id
    def speak(text, voice, **kwargs):
        state.says.append((text, voice, kwargs))
        if state.speak_error:
            raise RuntimeError("fixture synthesis failure")
        if state.after_speak:
            state.after_speak()
        return dict(state.receipt)
    def wait(**kwargs):
        state.waits.append(kwargs)
        return True
    def cancel(turn_id=None, **kwargs):
        state.cancels.append((turn_id, kwargs))
        return {"ok": True}
    monkeypatch.setattr(V, "tts_begin_turn", begin)
    monkeypatch.setattr(V, "tts_speak", speak)
    monkeypatch.setattr(V, "tts_wait_done", wait)
    monkeypatch.setattr(V, "tts_cancel_playback", cancel)

    class Reply:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return json.dumps(state.playback).encode()
    def open_playback(*args, **kwargs):
        if state.unavailable:
            raise OSError("fixture unavailable")
        return Reply()
    monkeypatch.setattr(module.urllib.request, "urlopen", open_playback)
    def call(kind):
        if kind == "fallback":
            return pipe._speak_fallback_ack()
        if kind == "sysmon":
            return pipe._sysmon_speak("fixture alert", "fixture")
        loop = V.VoiceLoop.__new__(V.VoiceLoop)
        loop._timeline = lambda *args, **kwargs: None
        return loop._wake_only_ack({}, "moonlight", "qiqi", pipeline=pipe)
    state.call = call
    return state


@pytest.mark.parametrize("kind", ["fallback", "sysmon", "wake"])
@pytest.mark.parametrize("invalid_id", [None, 0])
def test_failed_begin_never_submits_ungated_speech(direct, kind, invalid_id):
    direct.begin_id = invalid_id
    direct.call(kind)
    assert direct.says == []
    assert direct.waits == []
    assert direct.pipe._tts_lease is None
    assert not direct.pipe.barge_in.is_playing


@pytest.mark.parametrize("kind", ["fallback", "sysmon", "wake"])
def test_old_direct_reply_cannot_release_a_replacement_turn(direct, kind):
    replacement = []
    direct.after_speak = lambda: replacement.append(
        direct.pipe.claim_tts_playback(22, endpoint="http://speech-b.invalid"))
    direct.call(kind)
    assert direct.pipe._tts_lease is replacement[0]
    assert not replacement[0].cancelled.is_set()
    assert direct.pipe.barge_in.is_playing
    assert direct.pipe._tts_endpoint == "http://speech-b.invalid"


@pytest.mark.parametrize("kind", ["fallback", "sysmon", "wake"])
def test_direct_speak_exception_releases_its_latch(direct, kind):
    direct.speak_error = True
    try:
        direct.call(kind)
    except RuntimeError:
        pass
    assert not direct.pipe.barge_in.is_playing
    assert direct.pipe._tts_lease is None


@pytest.mark.parametrize("payload", [
    {}, [], {"playing": None}, {"playing": "false"},
    {"playing": True}, {"playing": False, "busy": True},
    {"playing": False, "pending_segments": 2},
    {"playing": False, "waiting_gap": True},
])
def test_sysmon_holds_alert_without_explicit_unqueued_idle(direct, payload):
    direct.playback = payload
    direct.call("sysmon")
    assert direct.begins == []
    assert direct.says == []
    assert "fixture" not in direct.pipe._sysmon_spoke


def test_sysmon_holds_alert_when_playback_state_is_unreachable(direct):
    direct.unavailable = True
    direct.call("sysmon")
    assert direct.begins == []
    assert "fixture" not in direct.pipe._sysmon_spoke


def test_sysmon_explicit_idle_is_allowed_and_cooldown_follows_completion(direct):
    direct.playback = {"playing": False, "busy": False,
                       "pending_segments": 0, "waiting_gap": False}
    direct.call("sysmon")
    assert len(direct.says) == 1
    assert direct.says[0][2]["endpoint"] == "http://speech-a.invalid"
    assert not direct.pipe.barge_in.is_playing
    assert "fixture" in direct.pipe._sysmon_spoke

def test_delayed_direct_cleanup_keeps_new_lease_and_original_endpoint(direct, monkeypatch):
    drains = []
    def thread(*, target, **kwargs):
        return SimpleNamespace(start=lambda: drains.append(target))
    monkeypatch.setattr(V.threading, "Thread", thread)
    result = V.tts_speak_direct("fixture", "qiqi", pipeline=direct.pipe,
                               wait_for_playback=False, endpoint="http://speech-a.invalid")
    assert result["playback_pending"] is True
    old = direct.pipe._tts_lease
    newer = direct.pipe.claim_tts_playback(22, endpoint="http://speech-b.invalid")
    assert old.cancelled.is_set()
    drains[0]()
    assert direct.pipe._tts_lease is newer
    assert direct.pipe.barge_in.is_playing
    assert not newer.cancelled.is_set()
    assert direct.cancels == [(11, {"timeout": 1.0, "endpoint": "http://speech-a.invalid"})]
    assert direct.waits == []


def test_unconfirmed_direct_submission_is_not_replayed(direct):
    direct.receipt = {"status": "error", "played": False, "error": "TimeoutError",
                      "outcome": "unconfirmed"}
    result = V.tts_speak_direct("fixture", "qiqi", pipeline=direct.pipe,
                               endpoint="http://speech-a.invalid")
    assert result["outcome"] == "unconfirmed"
    assert result["playback_complete"] is False
    assert len(direct.says) == 1 and not direct.waits
    assert direct.cancels == [(11, {"timeout": 1.0, "endpoint": "http://speech-a.invalid"})]
    assert not direct.pipe.barge_in.is_playing


def test_direct_wait_failure_releases_lease_without_replay(direct, monkeypatch):
    def broken_wait(**kwargs):
        raise TimeoutError("fixture playback probe")
    monkeypatch.setattr(V, "tts_wait_done", broken_wait)
    result = V.tts_speak_direct("fixture", "qiqi", pipeline=direct.pipe)
    assert result["playback_complete"] is False
    assert len(direct.says) == 1 and len(direct.cancels) == 1
    assert direct.pipe._tts_lease is None
    assert not direct.pipe.barge_in.is_playing


def test_selection_change_during_begin_cannot_redirect_direct_speech(direct, monkeypatch):
    begin = V.tts_begin_turn
    def switch(**kwargs):
        value = begin(**kwargs)
        monkeypatch.setattr(V, "tts_base", lambda: "http://speech-b.invalid")
        return value
    monkeypatch.setattr(V, "tts_begin_turn", switch)
    result = V.tts_speak_direct("fixture", "qiqi", pipeline=direct.pipe)
    assert result["playback_complete"] is True
    assert direct.begins[0]["endpoint"] == "http://speech-a.invalid"
    assert direct.says[0][2]["endpoint"] == "http://speech-a.invalid"
    assert direct.waits[0]["endpoint"] == "http://speech-a.invalid"


@pytest.mark.parametrize("value,expected", [
    ({"turn_id": 17}, 17), ({"turn_id": 0}, None), ({"turn_id": -1}, None),
    ({"turn_id": True}, None), ({"turn_id": "17"}, None),
    ({"turn_id": 1.5}, None), ({}, None), ([], None),
])
def test_begin_requires_positive_integer_server_identity(monkeypatch, value, expected):
    import io
    monkeypatch.setattr(V.urllib.request, "urlopen",
                        lambda *args, **kwargs: io.BytesIO(json.dumps(value).encode()))
    assert V.tts_begin_turn(endpoint="http://fixture.invalid") == expected


def _process_direct(direct, branch, monkeypatch, *, wait=False):
    import contextlib
    import sys
    import numpy as np
    from brain import activity, self_control, universal
    import fast_reply
    import realtime_voice

    monkeypatch.setattr(universal, "enabled", lambda: False)
    monkeypatch.setattr(self_control, "sleeping", lambda: False)
    monkeypatch.setattr(self_control, "is_control", lambda text: branch == "control")
    monkeypatch.setattr(self_control, "dispatch", lambda *args, **kwargs: SimpleNamespace(
        persona=None, ignored=False, text="fixture reply", kind="wake", speak=True))
    monkeypatch.setattr(self_control, "epoch", lambda: 1)
    monkeypatch.setattr(self_control, "temporary_relevant", lambda *args: False)
    monkeypatch.setattr(self_control, "interrupted", lambda *args: False)
    monkeypatch.setattr(activity, "task", lambda *args, **kwargs: contextlib.nullcontext())
    monkeypatch.setattr(activity, "tool", lambda *args, **kwargs: contextlib.nullcontext())
    monkeypatch.setattr(V, "FAST_REPLY_ENABLED", True)
    monkeypatch.setattr(V, "fix_asr_mishears", lambda text: text)
    monkeypatch.setattr(V, "_log_turn", lambda *args, **kwargs: None)
    monkeypatch.setattr(V, "_trace_mark", lambda *args, **kwargs: None)
    monkeypatch.setattr(fast_reply, "match_fast_reply",
                        lambda *args: "fixture reply" if branch == "fast" else None)
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "omni")
    intent = SimpleNamespace(action="local", reply="fixture reply", intent="fixture")
    monkeypatch.setitem(sys.modules, "intent_router", SimpleNamespace(
        route_intent=lambda *args: intent, IntentResult=SimpleNamespace))
    monkeypatch.setitem(sys.modules, "desktop.actions", SimpleNamespace(
        dispatch=lambda *args: None, is_plan=lambda *args: False))
    monkeypatch.setitem(sys.modules, "brain.task_agent", SimpleNamespace(scope=lambda *args: False))
    def no_model(*args, **kwargs):
        pytest.fail("direct speech path attempted model or ASR work")
    monkeypatch.setattr(V, "llm_complete", no_model)
    monkeypatch.setattr(V, "llm_stream", no_model)
    monkeypatch.setattr(V, "transcribe_audio", no_model)
    loop = V.VoiceLoop()
    loop.conversation_history = {}
    return loop.process_command(
        np.zeros(0, dtype=np.int16), "moonlight", pipeline=direct.pipe,
        pre_transcript="fixture request", text_input=True, speaker="starlight",
        speak=True, wait_for_playback=wait)


@pytest.mark.parametrize("branch", ["control", "fast", "intent"])
def test_process_direct_paths_reject_failed_begin(direct, monkeypatch, branch):
    direct.begin_id = None
    result = _process_direct(direct, branch, monkeypatch)
    assert result["response"] == "fixture reply"
    assert result["speech"]["status"] == "error"
    assert direct.says == [] and direct.waits == []
    assert not direct.pipe.barge_in.is_playing


@pytest.mark.parametrize("branch", ["control", "fast", "intent"])
def test_process_direct_background_cleanup_keeps_new_turn(direct, monkeypatch, branch):
    drains = []
    monkeypatch.setattr(V.threading, "Thread",
                        lambda *, target, **kwargs: SimpleNamespace(start=lambda: drains.append(target)))
    result = _process_direct(direct, branch, monkeypatch)
    assert result["speech"]["playback_pending"] is True
    assert direct.says[0][2]["seq"] == 0
    replacement = direct.pipe.claim_tts_playback(22, endpoint="http://speech-b.invalid")
    drains[0]()
    assert direct.pipe._tts_lease is replacement
    assert not replacement.cancelled.is_set()
    assert direct.pipe.barge_in.is_playing

def test_contradictory_queued_false_receipt_cannot_confirm_playback(direct):
    direct.receipt = {"status": "ok", "played": True, "queued": False}
    result = V.tts_speak_direct("fixture", "qiqi", pipeline=direct.pipe,
                               endpoint="http://speech-a.invalid")
    assert result["playback_complete"] is False
    assert result["outcome"] == "unconfirmed"
    assert len(direct.says) == 1
    assert direct.waits == []
    assert direct.cancels == [(11, {"timeout": 1.0, "endpoint": "http://speech-a.invalid"})]
    assert not direct.pipe.barge_in.is_playing


def test_sysmon_preserves_capture_started_during_begin(direct, monkeypatch):
    begin = V.tts_begin_turn
    discarded = []
    direct.pipe.cmd_buf.cancel = lambda: discarded.append(True)
    captures = []
    def capture_starts(**kwargs):
        value = begin(**kwargs)
        ready = threading.Event()
        def capture():
            with direct.pipe._tts_state_lock:
                direct.pipe.post_wake = True
                direct.pipe.cmd_buf.is_recording = True
            ready.set()
        worker = threading.Thread(target=capture, daemon=True)
        captures.append(worker)
        worker.start()
        assert ready.wait(1), "blocking begin held the capture state lock"
        return value
    monkeypatch.setattr(V, "tts_begin_turn", capture_starts)
    try:
        direct.call("sysmon")
    finally:
        for worker in captures:
            worker.join(1)
    assert direct.says == [] and direct.waits == []
    assert discarded == [], "monitor alert discarded a capture that started during begin"
    assert direct.pipe.cmd_buf.is_recording
    assert direct.pipe.post_wake
    assert not direct.pipe.barge_in.is_playing
    assert direct.cancels == [(11, {"timeout": 1.0, "endpoint": "http://speech-a.invalid"})]
    assert "fixture" not in direct.pipe._sysmon_spoke


def test_health_fallback_null_busy_cannot_confirm_idle(monkeypatch):
    import io
    import urllib.error
    calls = []
    def response(request, **kwargs):
        calls.append(request.full_url)
        if request.full_url.endswith("/playing"):
            raise urllib.error.HTTPError(request.full_url, 404, "fixture", {}, None)
        return io.BytesIO(json.dumps({"playback": {
            "busy": None, "pending": {}, "waiting_gap": False}}).encode())
    monkeypatch.setattr(V.urllib.request, "urlopen", response)
    assert V.tts_wait_done(timeout=.05, endpoint="http://fixture.invalid") is False
    assert calls == ["http://fixture.invalid/playing", "http://fixture.invalid/health"]
