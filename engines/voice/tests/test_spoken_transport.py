"""Conversation transport and local memory boundaries, no external services."""
from http.server import BaseHTTPRequestHandler
import json
import threading
import time

import pytest

import hybrid_memory as hm
import realtime_voice
from brain import experience, frontend, memory, provider, universal
from test_provider_stream import event, frame, server as server
from test_universal_agent import Fake, call, final


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for key in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv("STARLIGHT_EXPERIENCE_LEDGER", str(tmp_path / "experience"))
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "local")
    frontend.reset_for_tests()
    universal.reset_meta()
    yield
    frontend.reset_for_tests()
    universal.reset_meta()


def connect(server, monkeypatch, respond, *, mode="local"):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Type", mode if "/" in mode else "text/event-stream")
            self.end_headers()
            try:
                respond(self.wfile, data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    endpoint = server(Handler)
    p = provider.Provider("local", f"http://127.0.0.1:{endpoint.server_port}/v1",
                          "test-model", llama_cpp=True)
    monkeypatch.setattr(provider, "configured", lambda route: p)
    return p


def speak(tmp_path, cancelled=None, speaker="starlight"):
    return frontend.stream_reply("How are you?", "moonlight", [], tmp_path / "dialogue",
                                 speaker=speaker, cancelled=cancelled)


def test_early_speech_checked_finish_and_receipt(tmp_path, server, monkeypatch):
    release = threading.Event()
    sent = []

    def respond(output, data):
        sent.append(data)
        output.write(frame(event({"reasoning_content": "not for speech"})))
        output.write(frame(event({"content": "I am doing well. "})))
        output.flush()
        release.wait(4)
        output.write(frame(event({"content": "How are you?"}, "stop")))
        output.write(frame({"usage": {"prompt_tokens": 112}, "choices": []}))
        output.write(frame("[DONE]"))

    connect(server, monkeypatch, respond)
    stream = speak(tmp_path)
    try:
        assert next(stream) == "I am doing well."
        assert universal.last_meta()["outcome"] == "running"
    finally:
        release.set()
    assert list(stream) == ["How are you?"]
    assert len(sent) == 1 and sent[0]["stream"] and "tools" not in sent[0]
    assert not sent[0]["chat_template_kwargs"]["enable_thinking"]
    assert frontend.last_meta()["prompt_tokens"] == 112
    assert universal.last_meta()["outcome"] == "completed"


@pytest.mark.parametrize("suffix", [
    b"", frame("[DONE]"), frame(event(finish="stop")), frame("broken"),
    frame(event(finish="length")) + frame("[DONE]"),
    frame(event(finish="content_filter")) + frame("[DONE]"),
])
def test_cut_stream_is_never_saved_or_replayed(tmp_path, server, monkeypatch, suffix):
    def respond(output, data):
        output.write(frame(event({"content": "Here is the first part. Incomplete"})) + suffix)

    connect(server, monkeypatch, respond)
    assert list(speak(tmp_path)) == ["Here is the first part.", "My reply was cut short."]
    assert universal.last_meta()["outcome"] == "partial"
    assert not experience.ledger_path().exists()


def test_model_swap_rejected_before_audible_text(tmp_path, server, monkeypatch):
    def respond(output, data):
        output.write(frame(event({"content": "Wrong model."}, "stop", "other")) + frame("[DONE]"))

    connect(server, monkeypatch, respond)
    assert "Wrong model." not in list(speak(tmp_path))
    assert universal.last_meta()["outcome"] == "error"


def test_stalled_stream_can_be_interrupted_without_audio(tmp_path, server, monkeypatch):
    stalled = threading.Event()
    release = threading.Event()

    def respond(output, data):
        stalled.set()
        release.wait(5)

    connect(server, monkeypatch, respond)
    try:
        start = time.monotonic()
        assert list(speak(tmp_path, cancelled=stalled.is_set)) == []
        assert stalled.is_set() and time.monotonic() - start < 1.5
        assert universal.last_meta()["outcome"] == "cancelled"
    finally:
        release.set()


def test_gateway_batch_response_delivered_once(tmp_path, server, monkeypatch):
    def respond(output, data):
        output.write(json.dumps({"choices": [final("A single answer.")]}).encode())

    connect(server, monkeypatch, respond, mode="application/json")
    assert list(speak(tmp_path)) == ["A single answer."]


def test_raw_callback_never_available_to_tool_calls():
    p = provider.Provider("local", "http://127.0.0.1:1/v1", "test")
    with pytest.raises(provider.ProviderError, match="without tools"):
        p.request_stream([], [{}], on_content=lambda s: pytest.fail())


@pytest.mark.parametrize("mode,expected", [
    ("omni", ["omni"]), ("both", ["omni", "local"]), ("local", ["local"]),
    ("invalid", ["local"]),
])
def test_only_combined_mode_retries_cloud_locally(tmp_path, monkeypatch, mode, expected):
    routes = []

    def configured(route):
        routes.append(route)
        if route == "omni":
            raise provider.ProviderError("synthetic failure")
        return provider.Provider("local", "http://127.0.0.1:1/v1", "test")

    monkeypatch.setattr(provider, "configured", configured)
    monkeypatch.setattr(provider.Provider, "request_stream", lambda *a, **kw: final("Ready."))
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: mode)
    out = list(speak(tmp_path))
    assert routes == expected
    assert (out == ["Ready."]) == (mode != "omni")


def test_frozen_cloud_route_no_profile_identity_or_local_experience(tmp_path, monkeypatch):
    import memory_vault
    import starlight_profile

    monkeypatch.setattr(memory_vault, "load_identity", lambda p: "SECRET_IDENTITY")
    monkeypatch.setattr(starlight_profile, "profile_prompt", lambda: "SECRET_PROFILE")
    experience.record(user="How are you?", assistant="SECRET_LEDGER", private=False)
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "omni")
    p = provider.Provider("cloud", "https://example.invalid/v1", "test")
    resolved = []
    sent = []

    def configured(route):
        resolved.append(route)
        return p

    def respond(self, messages, *args, **kwargs):
        sent.append(json.dumps(messages))
        return final("Doing well.")

    monkeypatch.setattr(provider, "configured", configured)
    monkeypatch.setattr(provider.Provider, "request_stream", respond)
    row = {"user": "Allowed question.", "assistant": "ROUTE_PUBLIC",
           "persona": "moonlight", "meta": {"path": "llm",
           "conversation_route": memory.cloud_context_key(p)}}
    (tmp_path / "dialogue").write_text(json.dumps(row) + "\n")
    assert list(speak(tmp_path)) == ["Doing well."]
    assert resolved == ["omni"]
    assert "ROUTE_PUBLIC" in sent[0] and "SECRET_" not in sent[0]
    assert universal.last_meta()["conversation_route"] == memory.cloud_context_key(p)


def test_guest_input_never_enters_owner_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(frontend, "_stream_deltas", lambda *a, **kw: iter(["Hello."]))
    monkeypatch.setattr(experience, "record_async", lambda **kw: pytest.fail("guest retained"))
    assert list(speak(tmp_path, speaker="other")) == ["Hello."]


def test_cloud_native_memory_dispatch_filters_before_next_call(tmp_path, monkeypatch):
    p = Fake(call("memory", {"action": "recall", "text": "cat"}),
             final("Your shared record mentions Nova."))
    p.name, p.base = "cloud", "https://example.invalid/v1"
    monkeypatch.setattr(provider, "configured", lambda route: p)
    monkeypatch.setattr(memory, "recall", lambda *a, **k: pytest.fail("unfiltered recall"))
    hm.add_memory(title="Cat", body="SECRET_CAT", private=True)
    hm.add_memory(title="Cat", body="Nova", private=False)
    list(universal.generate("What did I say about the cat?", "moonlight", [],
                            tmp_path / "dialogue", mode="omni"))
    sent = json.dumps(p.requests)
    assert "Nova" in json.dumps(p.requests[1][0][-1])
    assert "SECRET_CAT" not in sent
    assert "list_notes" not in sent
    with pytest.raises(ValueError, match="local mode"):
        universal.memory_tool({"action": "list_notes"}, tmp_path / "dialogue", "moonlight")


def test_legacy_automatic_rows_local_only_without_editing_records():
    hm.add_episode(summary="SECRET_SUMMARY", persona="moonlight", started_at=101.,
                   ended_at=105., turn_count=1, session_id="moonlight-101-12345678", now=200.)
    hm.add_memory(title="Cat", body="SECRET_ARCHIVE", private=False, created_at=200.)
    assert hm.recall("Cat") and hm.recent_episodes()
    assert hm.recall("Cat", cloud=True) == []
    assert hm.top_memories(cloud=True) == []
    assert hm.recent_episodes(cloud=True) == []
    assert hm.episodes_context(cloud=True) == ""
    assert hm.recall("Cat")[0]["private"] is False
