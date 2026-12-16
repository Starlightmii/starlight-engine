"""Owner request continuity across actions, failures, and overlapping turns."""
import json
import time

import numpy as np
import pytest

from brain import memory, self_control, task_runtime, universal as U
import voice_loop as V


CLOCK = "Create a new Python clock and open it in a terminal; do not use prebuilt clocks."


@pytest.fixture(autouse=True)
def isolated_memory(monkeypatch, tmp_path):
    for key in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "universal")
    monkeypatch.setattr(memory, "_cache", {})
    monkeypatch.setattr(self_control, "_MODE_CACHE", None)
    monkeypatch.setattr(V, "_SHARED_HISTORY", {})
    monkeypatch.setattr(V, "tts_stop", lambda: None)
    monkeypatch.setattr(V, "tts_cancel_playback", lambda *a: None)


def archive(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_request_order_survives_out_of_order_completion(tmp_path):
    path = tmp_path / "history"
    archive(path, [
        {"ts": 200, "user": "Newer request", "assistant": "New answer",
         "meta": {"request_ts": 150}},
        {"ts": 210, "user": "Older slow request", "assistant": "Old answer",
         "meta": {"request_ts": 100}},
    ])
    assert memory.previous_utterance(path)[0] == "Newer request"
    assert [r["user"] for r in memory.recent_requests(path)] == [
        "Older slow request", "Newer request",
    ]
    assert memory.recent_history(path, "moonlight")[-2]["content"] == "Newer request"


@pytest.mark.parametrize("bad_stamp", [None, "invalid", float("nan"), float("inf"), -1])
def test_invalid_request_timestamp_uses_archive_time(tmp_path, bad_stamp):
    path = tmp_path / "history"
    archive(path, [
        {"ts": 100, "user": "First", "assistant": "yes"},
        {"ts": 200, "user": "Latest", "assistant": "yes",
         "meta": {"request_ts": bad_stamp}},
    ])
    assert memory.previous_utterance(path)[0] == "Latest"


def test_action_constraints_survive_acknowledgement_and_failure(tmp_path):
    path = tmp_path / "history"
    archive(path, [
        {"ts": 100, "user": CLOCK, "assistant": "",
         "meta": {"text_input": True, "path": "owner_request", "outcome": "approval"}},
        {"ts": 110, "user": "approved", "assistant": "Waiting"},
        {"ts": 115, "user": "Foot.", "assistant": "irrelevant",
         "meta": {"text_input": False}},
        {"ts": 120, "user": "not opended", "assistant": "PRIVATE TOOL OUTPUT",
         "meta": {"text_input": True, "error": True}},
    ])
    context = memory.recent_requests(path)
    assert [r["user"] for r in context] == [CLOCK, "not opended"]
    assert "PRIVATE" not in json.dumps(context)
    assert memory.previous_utterance(path)[0] == "not opended"


def test_exact_recall_keeps_acknowledgements_but_request_recall_skips_them(tmp_path):
    path = tmp_path / "history"
    archive(path, [
        {"ts": 100, "user": CLOCK, "assistant": ""},
        {"ts": 110, "user": "approved", "assistant": "yes"},
    ])
    assert memory.previous_utterance(path)[0] == "approved"
    assert memory.previous_utterance(path, request=True)[0] == CLOCK
    assert memory.recent_requests(path) == [{"persona": "moonlight", "user": CLOCK}]


def test_recent_requests_excludes_visitors_and_recall_probes_and_is_bounded(tmp_path):
    path = tmp_path / "history"
    archive(path, [
        {"ts": 100, "user": CLOCK, "assistant": ""},
        {"ts": 110, "user": "VISITOR SECRET", "assistant": "",
         "meta": {"speaker": "other"}},
        {"ts": 120, "user": "what was my last prompt?", "assistant": CLOCK},
        {"ts": 130, "user": CLOCK, "assistant": ""},
    ])
    context = memory.recent_requests(path, max_chars=35)
    assert len(context) == 1 and len(context[0]["user"]) == 35
    assert "VISITOR" not in str(context)
    assert memory.recent_requests(path, limit=0) == []


def test_recent_requests_recovers_older_unarchived_tool_goal(tmp_path):
    path = tmp_path / "history"
    now = time.time()
    archive(path, [{"ts": now, "user": "not opened", "assistant": "",
                    "meta": {"text_input": True}}])
    store = task_runtime.Store()
    with store.connect() as db:
        db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)",
                   ("task1", task_runtime.scope_key(path), "moonlight", CLOCK,
                    "local", "synthetic", "synthetic-owner", "approval", now-20, now-19))
        db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,?)",
                   ("op1", "task1", "host_command", "digest", "approval", "{}", now-20, now-19))
    assert [r["user"] for r in memory.recent_requests(path)] == [CLOCK, "not opened"]


@pytest.mark.parametrize("outcome", ["completed", "approval", "partial", "error"])
def test_voice_action_history_keeps_request_and_timestamp_without_private_output(
        monkeypatch, tmp_path, outcome):
    path = tmp_path / "conversation.jsonl"
    monkeypatch.setattr(V, "CONVO_LOG_PATH", str(path))
    monkeypatch.setattr(V, "LLM_STREAM_ENABLED", True)

    def respond(*args, **kwargs):
        U._TLS.meta.update(private=True, outcome=outcome)
        yield "PRIVATE COMMAND OUTPUT"

    monkeypatch.setattr(V, "llm_stream_guarded", respond)
    V.VoiceLoop().process_command(np.zeros(1600, dtype=np.int16), "moonlight",
        pre_transcript=CLOCK, text_input=True, speak=False, speaker="starlight")
    row, = [json.loads(line) for line in path.read_text().splitlines()]
    assert row["user"] == CLOCK and row["assistant"] == ""
    assert row["meta"]["outcome"] == outcome and row["meta"]["text_input"] is True
    assert 0 < row["meta"]["request_ts"] <= row["ts"]
    assert "PRIVATE" not in path.read_text()
    assert memory.recent_requests(path)[-1]["user"] == CLOCK


def test_legacy_desktop_action_keeps_owner_request_without_private_result(monkeypatch, tmp_path):
    from desktop import actions
    import realtime_voice
    path = tmp_path / "conversation.jsonl"
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "legacy")
    monkeypatch.setattr(V, "CONVO_LOG_PATH", str(path))
    monkeypatch.setattr(V, "FAST_REPLY_ENABLED", False)
    monkeypatch.setattr(actions, "dispatch", lambda *a: "PRIVATE COMMAND OUTPUT")
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "local")
    V.VoiceLoop().process_command(np.zeros(1600, dtype=np.int16), "moonlight",
        pre_transcript=CLOCK, text_input=True, speak=False, speaker="starlight")
    row, = [json.loads(line) for line in path.read_text().splitlines()]
    assert row["user"] == CLOCK and row["assistant"] == ""
    assert row["meta"]["intent"] == "desktop_control"
    assert 0 < row["meta"]["request_ts"] <= row["ts"]
    assert "PRIVATE" not in path.read_text()


def test_provider_failure_preserves_request(monkeypatch, tmp_path):
    from brain.provider import ProviderError
    path = tmp_path / "conversation.jsonl"
    monkeypatch.setattr(V, "CONVO_LOG_PATH", str(path))
    monkeypatch.setattr(V, "LLM_STREAM_ENABLED", True)

    def fail(*args, **kwargs):
        raise ProviderError("Synthetic failure")

    monkeypatch.setattr(V, "llm_stream_guarded", fail)
    result = V.VoiceLoop().process_command(np.zeros(1600, dtype=np.int16), "moonlight",
        pre_transcript=CLOCK, text_input=True, speak=False, speaker="starlight")
    assert result["error"]
    row, = [json.loads(line) for line in path.read_text().splitlines()]
    assert row["user"] == CLOCK and row["assistant"] == ""
    assert 0 < row["meta"]["request_ts"] <= row["ts"]


def test_full_owner_fresh_request_keeps_quoted_dialogue_without_reusing_it(tmp_path):
    from desktop import access
    access.set_mode("system")
    path=tmp_path/"history"
    past="Create a Python script with the unique obsolete formula x squared."
    archive(path,[{"ts":time.time()-1,"user":past,"assistant":"The unique obsolete formula is ready."}])
    history=[{"role":"user","content":past},{"role":"assistant","content":"The unique obsolete formula is ready."}]
    fresh="Create a new original Python program to add integers from one through twenty and execute the saved program."
    messages=U.messages_for(fresh,"moonlight",history,path,True,False)
    assert messages[-1]=={"role":"user","content":fresh}
    system=messages[0]["content"]
    # Earlier dialogue is remembered, but only as quoted context: it is never
    # authorization to re-run the earlier action in a fresh request.
    assert "unique obsolete formula" in system
    assert "quoted context only" in system
    assert "Use earlier context only to interpret the latest explicit request" in system
    assert memory.previous_utterance(path,request=True)[0]==past
    followup="Change it so the program adds integers instead of the previous operation."
    assert "unique obsolete formula" in U.messages_for(followup,"moonlight",history,path,True,False)[0]["content"]
    assert past in U.messages_for("change its output","moonlight",[],path,True,False)[0]["content"]


def test_prior_context_budget_keeps_references_without_action_routing():
    assert memory.wants_prior_turn_context("open it")
    assert memory.wants_prior_turn_context("Continue working on the app and fix all of the remaining issues")
    assert memory.wants_prior_turn_context("Change it so that the generated code uses a different color scheme")
    assert not memory.wants_prior_turn_context("Write a new Python script that calculates factorials and run the saved script")


def test_referential_conversation_recovers_context_without_contaminating_new_work(tmp_path):
    from desktop import access
    access.set_mode("system")
    path=tmp_path/"history"
    past="I am considering the name Nova for my fictional cat."
    history=[{"role":"user","content":past},{"role":"assistant","content":"Nova sounds lovely."}]
    followup="And what name did I just suggest for that cat? Answer in one natural sentence."
    assert memory.wants_prior_turn_context(followup)
    assert "Nova" in U.messages_for(followup,"moonlight",history,path,True,False)[0]["content"]
    fresh="Create a new standalone program to calculate the sum of the integers from one to twenty."
    fresh_messages=U.messages_for(fresh,"moonlight",history,path,True,False)
    assert fresh_messages[-1]=={"role":"user","content":fresh}
    # A new task still remembers the conversation, quoted as context, while
    # the latest request remains the only executable instruction.
    assert "Nova" in fresh_messages[0]["content"]
    assert "quoted context only" in fresh_messages[0]["content"]


def test_cloud_dialogue_uses_only_same_route_public_exchanges(tmp_path):
    path=tmp_path/"history"
    def row(stamp,user,assistant,route=None,**meta):
        return {"ts":stamp,"persona":"moonlight","user":user,"assistant":assistant,
                "meta":{"speaker":"starlight","path":"llm","conversation_route":route,**meta}}
    history=[row(1,"LOCAL SECRET","local reply"),row(2,"CLOUD Nova","Nova sounds lovely","same")]
    archive(path,history)
    followup="And what was the name I just suggested for that cat?"
    system=U.messages_for(followup,"moonlight",[],path,True,True,cloud_key="same")[0]["content"]
    assert "CLOUD Nova" in system and "LOCAL SECRET" not in system
    # A different route or no route never receives this exchange.
    assert "CLOUD Nova" not in U.messages_for(followup,"moonlight",[],path,True,True,cloud_key="different")[0]["content"]
    assert "CLOUD Nova" not in U.messages_for(followup,"moonlight",[],path,True,True)[0]["content"]
    # A fresh cloud task still remembers the same-route conversation, quoted.
    fresh=U.messages_for("Write a new original Python program to calculate one hundred factorials in an independent file","moonlight",[],path,True,True,cloud_key="same")
    assert fresh[-1]["content"].startswith("Write a new original Python program")
    assert "CLOUD Nova" in fresh[0]["content"]
    assert "quoted context only" in fresh[0]["content"]
    assert "LOCAL SECRET" not in fresh[0]["content"]
    archive(path,history+[row(3,"newer local dialogue","private reply")])
    assert not memory.recent_cloud_dialogue(path,"moonlight","same")
