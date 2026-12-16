import json
from pathlib import Path
import pytest
from brain import memory,prompt,tools,tool_dialog
import local_inference as L

@pytest.fixture(autouse=True)
def isolated_assistant_state(tmp_path, monkeypatch):
    # Real sleep/mute choices must never change these synthetic requests.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def write(path,rows):
    path.write_text("\n".join(json.dumps(x) for x in rows)+"\n")
def test_cross_persona_recall_and_latest_fact(tmp_path,monkeypatch):
    p=tmp_path/"history"
    write(p,[{"persona":"moonlight","user":"My project codename is Blue River.","assistant":"Okay."},
             {"persona":"zero_two","user":"My project codename is Green River.","assistant":"Okay."},
             {"persona":"moonlight","user":"What is my project codename?","assistant":"Red River","meta":{"error":True}},
             {"persona":"moonlight","user":"My project codename is Private.","assistant":"Okay.","meta":{"speaker":"other"}}])
    monkeypatch.setattr(memory,"vault_hits",lambda *a:[])
    found=memory.recall("What is my project codename?",p)
    assert "Green River" in found and found.index("Green River")<found.index("Blue River")
    assert "Red River" not in found and "Private" not in found
    assert "Green River" in prompt.build("What is my project codename?","moonlight",[],p)[0]["content"]

def test_vault_passage_not_title(tmp_path,monkeypatch):
    import vault_index
    path=tmp_path/"Wiki"/"project.md"
    path.parent.mkdir()
    path.write_text("# Project\nThe speech engine uses Parakeet.\nThe configured model is a local GPU model.")
    monkeypatch.setattr(vault_index,"VAULT",tmp_path)
    monkeypatch.setattr(vault_index,"recall",lambda *a,**k:[{"path":"Wiki/project.md","title":"Project"}])
    assert "uses Parakeet" in memory.vault_hits("speech engine")[0]
    monkeypatch.setattr(vault_index,"recall",lambda *a,**k:[{"path":"../outside.md","title":"Outside"}])
    assert memory.vault_hits("outside")==[]

def test_private_memory_not_in_other_speaker(tmp_path,monkeypatch):
    monkeypatch.setattr(memory,"recall",lambda *a,**k:"PRIVATE")
    assert "PRIVATE" not in str(prompt.build("remember my project","moonlight",[],tmp_path/"x","other"))

def test_adaptive_thinking():
    assert not prompt.reasoning_for("hello",True)
    assert prompt.reasoning_for("Explain how to debug the engine",True)
    assert not prompt.reasoning_for("Explain how to debug the engine",False)

def test_prompt_static_prefix_is_identical_and_dynamic_notes_stay_at_end(tmp_path,monkeypatch):
    from brain import local_docs
    monkeypatch.setattr(memory,"recall",lambda *a,**k:"PRIVATE_NOTE")
    monkeypatch.setattr(local_docs,"lookup",lambda text:"MANUAL_DOC" if "linux command" in text else "")
    turns=["hello","remember my project","Which linux command prints cwd? remember my project"]
    prompts=[prompt.build(t,"moonlight",[],tmp_path/"empty")[0]["content"] for t in turns]
    prefix=prompt._static_system("moonlight")
    assert all(p.startswith(prefix) for p in prompts)
    assert prompts[1].index("PRIVATE_NOTE")>len(prefix)
    assert prompts[2].index("MANUAL_DOC")>len(prefix)
    assert prompts[2].index("PRIVATE_NOTE")>len(prefix)
    assert prompts[2].startswith(prefix)

def test_prompt_history_window_is_bounded(tmp_path):
    history=[]
    for i in range(20):
        history.extend([{"role":"user","content":f"user-{i} "+"x"*500},
                        {"role":"assistant","content":f"assistant-{i} "+"y"*500}])
    messages=prompt.build("follow up","moonlight",history,tmp_path/"empty")
    assert messages[-1]=={"role":"user","content":"follow up"}
    retained=messages[1:-1]
    assert len(retained)<=12 and len(retained)%2==0
    assert sum(len(m["content"]) for m in retained)<=4200
    assert retained[-2]["content"].startswith("user-19")
    assert messages[0]["content"].startswith(prompt._static_system("moonlight"))

def test_calculator_safe():
    assert tools.calculate("123*47")==5781
    for expr in ("[1,2]","2**10000","1/0","abs(7)"):
        with pytest.raises((ValueError,ZeroDivisionError)):
            tools.calculate(expr)
    assert "error" in tools.execute("not_a_tool",{},set(),Path("/unused"))

def test_clock_does_not_invent_ampm(monkeypatch):
    monkeypatch.setattr(L,"prepare",lambda *a,**k:{"messages":[]})
    monkeypatch.setattr(L,"_json",lambda *a,**k:{"choices":[{"message":{"tool_calls":[{"id":"a","function":{"name":"get_time","arguments":"{}"}}]}}]})
    monkeypatch.setattr(tools,"execute",lambda *a:{"local_time":"2026-12-11T23:33:00+05:30"})
    assert "11:33 PM" in tool_dialog.answer("url",[],[tools.SCHEMAS["get_time"]],Path("/unused"))

def test_reasoning_never_spoken():
    v=L.VisibleText()
    assert "".join(v.feed(x) for x in ("<thi","nk>hidden ","thought</th","ink>Actual"," answer"))=="Actual answer"
    assert L.final_text("<think>hidden</think>Final")=="Final"

def test_unmatched_closing_reasoning_tag():
    assert L.final_text("internal reasoning here. </think>\n\nFinal answer.")=="Final answer."

def test_legacy_reasoned_turn_is_buffered_before_speech(monkeypatch,tmp_path):
    # This test mocks local_inference.complete, the legacy provider boundary.
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "legacy")
    from brain import agent
    monkeypatch.setattr(memory,"recall",lambda *a:"")
    monkeypatch.setattr(L,"complete",lambda *a:"Final result.")
    def no_stream(*args): raise AssertionError("unsafe reasoning stream")
    monkeypatch.setattr(L,"stream",no_stream)
    assert list(agent.generate("url","Explain the difference between two algorithms.","moonlight",[],tmp_path/"x"))==["Final result."]

def test_generic_technical_query_has_no_unrelated_recall(monkeypatch,tmp_path):
    monkeypatch.setattr(memory,"recall",lambda *a:"UNRELATED")
    assert "UNRELATED" not in str(prompt.build("Explain how binary search works.","zero_two",[],tmp_path/"x"))

def test_reasoning_quality_retry(monkeypatch):
    monkeypatch.setattr(L,"prepare",lambda *a,**k:{"messages":[],"temperature":.4})
    seen=[]
    responses=iter([{"choices":[{"finish_reason":"length","message":{"content":"Wait, wait, wait, wait."}}]},
                    {"choices":[{"finish_reason":"stop","message":{"content":"Three minutes."}}]}])
    def fake(url,payload,timeout):
        seen.append(payload["temperature"])
        return next(responses)
    monkeypatch.setattr(L,"_json",fake)
    assert L.complete("url",[],768,True)=="Three minutes."
    assert seen==[.4,.2]

def test_incomplete_answer_rejected():
    assert not L.answer_quality("Partial answer","length")
    assert not L.answer_quality("Wait. Wait. Wait. Wait.","stop")
    assert L.answer_quality("Three minutes.","stop")
