"""Spoken desktop routing must preserve the request and the real outcome."""
import threading
from types import SimpleNamespace

import pytest

import intent_router
import realtime_voice
import voice_loop
from brain import experience, frontend, universal
from desktop import access


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "local")
    monkeypatch.setattr(access, "mode", lambda: "system")
    monkeypatch.setattr(experience, "record_async", lambda **kw: None)
    monkeypatch.setattr(experience, "record", lambda **kw: None)
    monkeypatch.setattr(voice_loop, "_log_turn", lambda *args: None)
    monkeypatch.setattr(frontend, "announce_worker", lambda job: None)
    frontend.reset_for_tests()
    universal.reset_meta()
    yield
    frontend.reset_for_tests()
    universal.reset_meta()


@pytest.mark.parametrize("text", [
    "play my favorite song on YouTube in Firefox", "play some music",
    "open YouTube and play a song", "open Firefox and open Google",
    "play a song by The Weeknd", "open spotify and play my next track",
    "open the terminal clock", "play the song Next To You",
    "open broswer and open amazon in it and add a toy car in cart",
    "open browser and open amazon in it and add a toy car in cart",
])
def test_forward_whole_media_or_compound_request(text, tmp_path, monkeypatch):
    work = []
    monkeypatch.setattr(intent_router, "_run", lambda *a: pytest.fail("wrong player"))
    monkeypatch.setattr(intent_router.subprocess, "Popen", lambda *a, **k: pytest.fail("premature action"))
    monkeypatch.setattr(frontend, "start_worker",
                        lambda q, *a: work.append(q) or SimpleNamespace(ack="Starting."))
    assert list(frontend.stream_reply(text, "moonlight", [], tmp_path / "h")) == ["Starting."]
    assert work == [text]
    assert intent_router._intent_playback(text.lower(), "moonlight") is None


def test_ask_mode_bypasses_direct_launch(monkeypatch, tmp_path):
    monkeypatch.setattr(access, "mode", lambda: "ask")
    monkeypatch.setattr(intent_router, "route_intent", lambda *a: pytest.fail("bypassed consent"))
    monkeypatch.setattr(frontend, "start_worker", lambda *a: SimpleNamespace(ack="Preparing."))
    assert list(frontend.stream_reply("open firefox", "moonlight", [], tmp_path / "h")) == ["Preparing."]


@pytest.mark.parametrize("text,action", [("pause", "pause"), ("resume", "play"),
                                         ("next track", "next"), ("volume up", "volume")])
def test_exact_player_controls_once_and_report_failure(monkeypatch, tmp_path, text, action):
    sent = []
    monkeypatch.setattr(intent_router, "_run", lambda argv: sent.append(argv) or (1, ""))
    monkeypatch.setattr(frontend, "start_worker", lambda *a: pytest.fail("action repeated"))
    out = list(frontend.stream_reply(text, "moonlight", [], tmp_path / "h"))
    assert len(sent) == 1 and sent[0][1] == action
    assert "couldn't" in out[0] and universal.last_meta()["outcome"] == "error"


def test_open_unknown_reaches_agent_instead_of_refusal(monkeypatch):
    monkeypatch.setattr(intent_router, "route_intent",
                        lambda *a: intent_router.IntentResult("local", "I don't know.", intent="open_unknown"))
    assert frontend.quick_action("open YouTube", "moonlight", "starlight") is None


@pytest.mark.parametrize("outcome", ["partial", "approval", "cancelled", "error", "running"])
def test_incomplete_jobs_never_claim_success_or_enter_memory(monkeypatch, tmp_path, outcome):
    def reply(*args, **kw):
        universal._TLS.meta.update(outcome=outcome)
        yield "/a/private/file\nreturncode 0"

    monkeypatch.setattr(universal, "generate", reply)
    monkeypatch.setattr(voice_loop, "_log_turn", lambda *a: pytest.fail("persisted incomplete work"))
    job = frontend.WorkerJob("make a dashboard", "moonlight", [], tmp_path / "h", "starlight")
    frontend._JOBS[job.persona] = [job]
    job.run()
    assert job.state == ("partial" if outcome == "running" else outcome)
    assert "done" not in job.summary.lower() and "/a/" not in job.summary
    assert list(frontend.stream_reply("are you done?", job.persona, [], job.path)) == [job.summary]
    assert job.announced


def test_job_limit_preserves_running_work_across_voices(tmp_path, monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    monkeypatch.setattr(frontend, "WORKER_MAX_JOBS", 2)
    first = frontend.start_worker("one", "moonlight", [], tmp_path / "h")
    other = frontend.start_worker("two", "zero_two", [], tmp_path / "h")
    out = list(frontend.stream_reply("build a dashboard", "moonlight", [], tmp_path / "h"))
    assert "haven't started" in out[0]
    assert frontend._running_jobs("moonlight") == [first]
    assert frontend._running_jobs("zero_two") == [other]
    first.state = "completed"
    assert frontend.start_worker("three", "moonlight", [], tmp_path / "h") is not None


def test_worker_ack_is_temporary_and_status_has_no_guest_access(tmp_path, monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    it = frontend.stream_reply("build a dashboard", "moonlight", [], tmp_path / "h")
    assert next(it)
    job = frontend._running_jobs("moonlight")[0]
    assert not job.ack_delivered.is_set()
    assert universal.last_meta()["private"] and universal.last_meta()["outcome"] == "running"
    assert list(it) == [] and job.ack_delivered.is_set()
    assert "working" in list(frontend.stream_reply("are you done?", job.persona, [], job.path))[0]
    monkeypatch.setattr(frontend, "_converse", lambda *a: iter(["Hello."]))
    assert list(frontend.stream_reply("are you done?", job.persona, [], job.path,
                                      speaker="other")) == ["Hello."]
