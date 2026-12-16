"""Three-tier speak frontend: routing, streaming, memory, experience, privacy."""
import json
import os
import time
from types import SimpleNamespace

import pytest

from brain import experience, frontend, memory, universal as U
import intent_router
import realtime_voice


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("STARLIGHT_EXPERIENCE_LEDGER", str(tmp_path / "experiences.jsonl"))
    experience._cache.clear()
    frontend.reset_for_tests()
    U.reset_meta()
    yield
    frontend.reset_for_tests()
    experience._cache.clear()


def archive(path, rows):
    path = str(path)
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.mark.parametrize("text,expected", [
    ("hey, how are you feeling tonight?", "converse"),
    ("tell me something nice about tonight", "converse"),
    ("why did you say that?", "converse"),
    ("I love you", "converse"),
    ("open firefox", "quick"),
    ("play some music", "quick"),
    ("what time is it", "quick"),
    ("create a python clock and run it", "worker"),
    ("check gpu usage", "worker"),
    ("search the web for the RTX 5090 price", "worker"),
    ("write a python script that renames my files", "worker"),
])
def test_deterministic_router(text, expected):
    started = time.perf_counter()
    assert frontend.classify(text) == expected
    assert (time.perf_counter() - started) < 0.05


def test_quick_action_speaks_a_natural_sentence(monkeypatch, tmp_path):
    class Result:
        action = "local"
        intent = "open_app"
        reply = "Opening Firefox for you, Starlight. Just a moment."
    monkeypatch.setattr(intent_router, "route_intent", lambda text, persona: Result())
    out = list(frontend.stream_reply(
        "open firefox", "moonlight", [], str(tmp_path / "history"),
        speaker="starlight"))
    assert out == ["Opening Firefox for you, Starlight. Just a moment."]
    meta = frontend.last_meta()
    assert meta["route"] == "quick" and meta["provider"] == "local_action"
    assert "terminal" not in out[0].lower()


def test_quick_action_escalates_instead_of_leaking_raw_output(monkeypatch, tmp_path):
    class Result:
        action = "agent"
        intent = "terminal"
        reply = "$ cat /home/starlight/secret\nreturncode 0"
    monkeypatch.setattr(intent_router, "route_intent", lambda text, persona: Result())
    started = []

    def fake_worker(text, persona, history, path, speaker="starlight"):
        started.append(text)
        return SimpleNamespace(ack="On it, Starlight. I'll tell you as soon as it's finished.",
                               id="job123")
    monkeypatch.setattr(frontend, "start_worker", fake_worker)
    out = list(frontend.stream_reply(
        "open the secret folder", "moonlight", [], str(tmp_path / "history"),
        speaker="starlight"))
    assert started == ["open the secret folder"]
    assert out == ["On it, Starlight. I'll tell you as soon as it's finished."]
    assert "/home/" not in out[0] and "returncode" not in out[0]


def test_converse_streams_clauses_and_records_experience(monkeypatch, tmp_path):
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "local")

    def fake_deltas(messages, persona, *, cloud, cancelled=None, max_tokens=None):
        yield "Tonight feels like a calm and gentle moment, "
        yield "the room is warm and quiet. "
        yield "I am glad you are here."
    monkeypatch.setattr(frontend, "_stream_deltas", fake_deltas)
    out = list(frontend.stream_reply(
        "tell me something nice about tonight", "moonlight", [],
        str(tmp_path / "history"), speaker="starlight"))
    # The first comma clause starts audio before the full reply exists.
    assert out[0] == "Tonight feels like a calm and gentle moment,"
    assert out[-1].startswith("I am glad you are here")
    assert wait_for(lambda: "glad you are here" in
                    experience.context("tonight", persona="moonlight"))


def test_publish_exposes_route_and_prompt_facts():
    frontend._publish("converse", provider_name="local", model="spark-x2.6-4b",
                      prompt_tokens=678, first_ms=78.8,
                      conversation_route="route-key")
    meta = frontend.last_meta()
    assert meta["route"] == "converse"
    assert meta["prompt_tokens"] == 678
    assert meta["provider"] == "local"
    shared = U.last_meta()
    assert shared["route"] == "converse"
    assert shared["prompt_tokens"] == 678
    assert shared["outcome"] == "completed"
    assert shared["conversation_route"] == "route-key"


def test_clause_buffer_starts_on_first_complete_sentence():
    buf = frontend._ClauseBuffer()
    assert buf.feed("Tonight feels like a calm and gentle moment, ") == [
        "Tonight feels like a calm and gentle moment,"]
    assert buf.feed("the light is soft. And warm") == [
        "the light is soft."]
    assert buf.flush() == ["And warm"]


def test_failed_stream_uses_the_loop_fallback_and_does_not_persist(monkeypatch, tmp_path):
    import voice_loop as V
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "local")

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic")
        yield ""
    monkeypatch.setattr(frontend, "_stream_deltas", fail)
    out = list(frontend.stream_reply(
        "hey how are you", "moonlight", [], str(tmp_path / "history"),
        speaker="starlight"))
    assert out == [V.SOFT_FALLBACK_LINES["moonlight"]]
    assert frontend.last_meta().get("outcome") == "error"
    assert U.last_meta()["outcome"] == "error"
    assert not wait_for(
        lambda: os.path.exists(str(tmp_path / "experiences.jsonl")), timeout=0.3)


def test_local_memory_survives_restart_without_the_word_remember(tmp_path):
    path = archive(tmp_path / "history", [
        {"ts": time.time() - 5, "persona": "moonlight",
         "user": "I am considering Nova for my cat.",
         "assistant": "Nova is a lovely name for her.",
         "meta": {"speaker": "starlight", "path": "llm"}},
    ])
    messages = frontend.build_messages(
        "And what name did I pick for my cat?", "moonlight", [], path,
        speaker="starlight", cloud=False)
    system = messages[0]["content"]
    assert system.startswith(frontend._static_prefix("moonlight", "starlight", False))
    # The stable persona prefix stays cacheable; remembered dialogue travels
    # as ordinary user/assistant messages, not as a rewritten system block.
    assert any(m["role"] == "assistant" and "Nova is a lovely name" in m["content"]
               for m in messages[1:-1])
    assert messages[-1] == {"role": "user",
                            "content": "And what name did I pick for my cat?"}


def test_cloud_memory_uses_only_same_route_rows(tmp_path):
    key = "cloud-route"
    path = archive(tmp_path / "history", [
        {"ts": time.time() - 5, "persona": "moonlight",
         "user": "LOCAL SECRET hostname", "assistant": "local reply",
         "meta": {"speaker": "starlight", "path": "llm"}},
        {"ts": time.time() - 4, "persona": "moonlight",
         "user": "I am considering Nova for my cat.",
         "assistant": "Nova is a lovely name for her.",
         "meta": {"speaker": "starlight", "path": "llm",
                  "conversation_route": key}},
    ])
    same = frontend.build_messages(
        "And what name did I pick for my cat?", "moonlight", [], path,
        speaker="starlight", cloud=True, cloud_key=key)
    same_text = json.dumps(same)
    assert "Nova" in same_text
    assert "LOCAL SECRET" not in same_text
    other = frontend.build_messages(
        "And what name did I pick for my cat?", "moonlight", [], path,
        speaker="starlight", cloud=True, cloud_key="different")
    assert "Nova" not in json.dumps(other)
    none = frontend.build_messages(
        "And what name did I pick for my cat?", "moonlight", [], path,
        speaker="starlight", cloud=True)
    assert "Nova" not in json.dumps(none)


def test_universal_cloud_prompt_never_quotes_local_only_speech(tmp_path):
    path = archive(tmp_path / "history", [
        {"ts": time.time() - 5, "persona": "moonlight",
         "user": "LOCAL SECRET", "assistant": "local reply",
         "meta": {"speaker": "starlight", "path": "llm"}},
        {"ts": time.time() - 4, "persona": "moonlight",
         "user": "CLOUD Nova", "assistant": "Nova sounds lovely",
         "meta": {"speaker": "starlight", "path": "llm",
                  "conversation_route": "same"}},
    ])
    text = U.messages_for("what was the cat name?", "moonlight", [], path,
                          True, True, cloud_key="same")[0]["content"]
    assert "CLOUD Nova" in text and "LOCAL SECRET" not in text


def test_experience_ledger_is_private_bounded_and_nonblocking(tmp_path):
    started = time.perf_counter()
    for index in range(30):
        assert experience.record_async(
            kind="conversation", user=f"note {index}",
            assistant=f"reply {index}", persona="moonlight")
    elapsed = time.perf_counter() - started
    assert elapsed < 0.5, "the hot voice path must never wait for disk"

    assert experience.record(kind="conversation", user="my cat is Nova",
                             assistant="Nova is a lovely name.",
                             persona="moonlight")
    assert experience.record(kind="worker", user="check the private note",
                             assistant="the secret code is 4242",
                             persona="moonlight", private=True)
    target = experience.ledger_path()
    assert target.exists()
    assert (target.stat().st_mode & 0o777) == 0o600
    assert wait_for(lambda: len(target.read_text(encoding="utf-8").splitlines()) >= 2)
    local = experience.context("secret code", persona="moonlight", cloud=False)
    assert "4242" in local
    cloud = experience.context("secret code", persona="moonlight", cloud=True)
    assert "4242" not in cloud
    assert "Nova" in experience.context("cat name", persona="moonlight", cloud=True)


def test_experience_block_sits_after_the_stable_prefix(tmp_path):
    experience.record(kind="conversation", user="my cat is Nova",
                      assistant="Nova is a lovely name.", persona="moonlight")
    messages = frontend.build_messages("what is my cat called", "moonlight", [],
                                       str(tmp_path / "history"),
                                       speaker="starlight", cloud=False)
    prefix = frontend._static_prefix("moonlight", "starlight", False)
    assert messages[0]["content"].startswith(prefix)
    assert "Nova" in messages[0]["content"][len(prefix):]


def test_worker_ack_and_status_are_spoken_not_command_dumps():
    job = frontend.WorkerJob("check gpu usage", "moonlight", [], None, "starlight")
    frontend._JOBS["moonlight"] = [job]
    assert "finished" in job.ack and "gpu" not in job.ack.lower()
    running = frontend.status_reply("what's the status?", "moonlight")
    assert running and "working on it" in running.lower()
    assert "check gpu" not in running.lower()
    job.state = "completed"
    job.summary = "The graphics card is cool and quiet right now."
    job.finished = time.monotonic()
    assert frontend.status_reply("what's the status?", "moonlight") == job.summary


def test_worker_summary_strips_paths_and_tracebacks():
    result = (
        "I put the new clock together.\n"
        "```\n/home/starlight/clock.py\nTraceback (most recent call last):\n```\n"
        "returncode 1\n"
        "The clock is ready and running now.")
    summary = frontend._spoken_summary(result, "make a clock", "moonlight",
                                       "completed", {})
    low = summary.lower()
    assert "clock" in low
    assert "/home/" not in summary and "traceback" not in low
    assert "returncode" not in low and "```" not in summary


def test_self_control_bypasses_the_frontend_router(monkeypatch):
    monkeypatch.setattr(frontend, "_sync_control", lambda text: True)

    def inline(text, persona, history, path, speaker, cancelled):
        yield "Sleeping. VAD and ASR remain on for wake requests."
    monkeypatch.setattr(frontend, "_agent_inline", inline)
    out = list(frontend.stream_reply(
        "mute yourself", "moonlight", [], "/tmp/none", speaker="starlight"))
    assert out == ["Sleeping. VAD and ASR remain on for wake requests."]
