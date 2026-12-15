"""Regression tests for Starlight's local model execution receipts."""
import json
import time
from types import SimpleNamespace

import pytest

from brain import universal as u


def test_compaction_batches_count_and_keeps_result_pairings(monkeypatch):
    samples = []
    def count(_url, messages, _reasoning, _schemas):
        samples.append(1)
        return len(json.dumps(messages)) // 4
    monkeypatch.setattr(u.L, "count_tokens", count)
    p = SimpleNamespace(bundled=True, url="http://test", context=3300)
    messages = [{"role": "system", "content": "Instructions"},
                {"role": "user", "content": "Fix the script."}]
    for i in range(10):
        messages.extend([
            {"role":"assistant", "content":"", "reasoning_content":"old" * 100,
             "tool_calls":[{"id":str(i),"type":"function","function":{
                 "name":"terminal","arguments":"{}"}}]},
            {"role":"tool","tool_call_id":str(i),"name":"terminal","content":json.dumps({
                "returncode": 7 if i==9 else 0, "output":"x" * 3000,
            })},
        ])
    u._fit(p, messages, [], True, 256)
    assert len(samples) <= 4
    assert messages[1]["content"] == "Fix the script."
    assert [(messages[i]["tool_calls"][0]["id"], messages[i+1]["tool_call_id"])
            for i in range(2,len(messages),2)] == [(str(i),str(i)) for i in range(10)]
    last = json.loads(messages[-1]["content"])
    assert last["returncode"] == 7 and last["truncated"]
    assert len(last["earlier_result_excerpt"]) >= len(json.loads(messages[3]["content"])["earlier_result_excerpt"])


@pytest.mark.parametrize("bad", [42, ["bad"], {"name": ["bad"], "arguments": "{}"}])
def test_malformed_tool_batch_is_atomic(bad):
    seen = set()
    first = {"id":"ok","function":{"name":"calculator","arguments":"{}"}}
    second = {"id":"bad","function":bad}
    with pytest.raises(u.provider.ProviderError):
        u._decode_calls({"tool_calls":[first, second]}, {"calculator"}, seen)
    assert seen == set()
    assert u._decode_calls({"tool_calls":[first]}, {"calculator"}, seen)[0][0] == "ok"


def test_unverified_launch_is_not_completion(monkeypatch):
    result={"application":"VLC", "status":"launch_requested", "window_verified":False}
    row=u._record_result("launch_app", {"application":"VLC"}, result)
    assert row["status"]=="observed" and row["tool_status"]=="launch_requested"
    monkeypatch.setattr(u, "_cancelled", lambda _:False)
    u.reset_meta()
    text=u._finish(None, [], [row], "Budget reached", time.monotonic()+1, 256, None)
    assert "not verified" in text
    assert u.last_meta()["outcome"]=="partial"


def test_finalization_uses_latest_user_message(monkeypatch):
    latest=[]
    class P:
        bundled=False
        context=8192
        def request(self,messages,*args):
            latest.append(messages[-1]["content"])
            return {"message":{"content":"Latest summary."},"finish_reason":"stop"}
    monkeypatch.setattr(u, "_cancelled", lambda _:False)
    u.reset_meta()
    history=[{"role":"system","content":"Instructions"},{"role":"user","content":"Past request"},
             {"role":"assistant","content":"Past reply"},{"role":"user","content":"Current request"}]
    assert u._finish(P(),history,[],"Budget reached",time.monotonic()+2,512,None)=="Latest summary."
    assert latest==["Current request"]


def test_workspace_shell_stops_when_the_turn_is_interrupted(monkeypatch, tmp_path):
    from pathlib import Path
    if not Path("/usr/bin/bwrap").is_file():
        pytest.skip("Bubblewrap not installed")
    w = u.workspace
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    started = time.monotonic()
    with w.interruptible(lambda: time.monotonic() - started > 0.25):
        result = w.shell("printf 'started'; sleep 5; touch finished", timeout=8)
    assert "started" in result["output"]
    assert result["cancelled"] and result["returncode"] != 0
    assert not (w.root() / "finished").exists()
    assert time.monotonic() - started < 3
    resumed = w.shell("pwd; printf 'ready'", timeout=2)
    assert resumed["returncode"] == 0 and not resumed["cancelled"]
    assert resumed["cwd"] == "/workspace" and "ready" in resumed["output"]


def test_workspace_shell_does_not_start_after_interrupt(monkeypatch, tmp_path):
    w = u.workspace
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    with w.interruptible(lambda: True):
        result = w.shell("touch should_not_exist")
    assert result["cancelled"]
    assert not (w.root() / "should_not_exist").exists()
