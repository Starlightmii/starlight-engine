import threading,time
from brain.conversation_feedback import (ConversationFeedback,active_status,
    milestone,public_plan,strict_output,status_request)
from speech_scheduler import SpeechTurn
from test_permissions_http import api
from brain import universal as U
from test_universal_agent import Fake,call,final,generate,isolated

def await_count(events,n,timeout=1):
    until=time.monotonic()+timeout
    while len(events)<n and time.monotonic()<until:time.sleep(.01)
    assert len(events)>=n,events

def feedback(events,**kw):
    return ConversationFeedback(events.append,lambda:False,
        first_ack=.03,min_gap=.05,grace=.01,stall_after=.18,**kw)

def test_quick_response_is_not_prefaced():
    seen=[]
    with feedback(seen):pass
    time.sleep(.1)
    assert seen==[]

def test_only_real_milestones_during_work():
    seen=[]
    with feedback(seen) as f:
        time.sleep(.08)
        assert seen==[]
        f.action("write_file",{"path":"/private/SECRET.py"},"I'll make a little clock.")
        await_count(seen,1)
        f.observe("write_file",{"path":"/private/SECRET.py"},{"path":"/private/SECRET.py"},{"status":"completed"})
        await_count(seen,2)
        f.action("terminal",{"command":"SECRET_COMMAND"})
        await_count(seen,3)
        f.observe("terminal",{},{"returncode":0,"stdout":"SECRET_OUTPUT"},{"status":"completed"})
        await_count(seen,4)
        assert f.snapshot()["observed_operations"]==2
        assert f.snapshot()["updates"]==4
        assert active_status("moonlight","How's the work going?")["observed_operations"]==2
    assert seen[0]=="I'll make a little clock."
    assert "Python script" in seen[1]
    assert "successfully" in seen[3]
    assert "SECRET" not in " ".join(seen)
    assert active_status("moonlight","what are you doing") is None

def test_cancel_and_no_duplicate_stalled_updates():
    seen=[];cancel=threading.Event()
    f=ConversationFeedback(seen.append,cancel.is_set,first_ack=.02,min_gap=.03,grace=.01,stall_after=.12)
    with f:
        time.sleep(.18)
        assert seen==[]
        f.action("terminal",{"command":"fixture"})
        await_count(seen,2)
        time.sleep(.24)
        assert len(seen)==2
        cancel.set()
        f.action("write_file",{"path":"demo.py"})
        time.sleep(.15)
    assert len(seen)==2

def test_result_claims_and_public_plan_are_guarded():
    assert public_plan("write_file","I'll make a glowing clock.")=="I'll make a glowing clock."
    for bad in ("I wrote the file.","I'll write /home/me/key.py","I'll write SECRET token","<think>write file</think>","I'll write code because I think it should work"):
        assert public_plan("write_file",bad) is None
    assert milestone("open_terminal",{},{"window_verified":True,"child_state":"started"},{"status":"completed"}) is None
    assert milestone("terminal",{},{"returncode":0,"output_check":{"matched":False}},{"status":"completed"}) is None
    assert milestone("write_file",{},{"path":"/tmp/file","artifact_check":{"matched":False}},{"status":"completed"})[2]==3
    assert strict_output("Reply with this exact sentence.")
    assert not status_request("How is the work going? And delete this file")
    assert status_request("How's the work going?")

def test_actual_agent_feedback_runs_while_provider_is_blocked(monkeypatch,tmp_path):
    from desktop import access
    from brain import workspace
    access.set_mode("full")
    assert tmp_path in workspace.root().parents
    seen=[]
    p=Fake(call("write_file",{"path":"demo.py","content":"print(42)"},"a"),
           call("terminal",{"command":"python3 demo.py"},"b"),final("Done."))
    original=p.request
    def request(*args):
        if len(p.requests)==0:
            time.sleep(.23)
            assert seen==[]
        elif len(p.requests)==1:
            until=time.monotonic()+2
            while not any("saved the Python script" in x for x in seen) and time.monotonic()<until:time.sleep(.01)
            assert any("saved the Python script" in x for x in seen),seen
        elif len(p.requests)==2:
            until=time.monotonic()+2
            while not any("command finished successfully" in x for x in seen) and time.monotonic()<until:time.sleep(.01)
            assert any("command finished successfully" in x for x in seen),seen
        return original(*args)
    monkeypatch.setattr(p,"request",request)
    with feedback(seen) as f,U.progress_context(seen.append,lambda:False,None,f):
        assert generate(monkeypatch,tmp_path,p,"Write and run a Python file.")=="Done."
    assert U.last_meta()["tool_calls"]==2 and len(p.requests)==3
    assert any("Python script" in x for x in seen)
    assert any("command finished" in x for x in seen)

def test_progress_idle_guard_drops_stale_audio_without_sequence_gap():
    sent=[];entered=threading.Event()
    def send(text,seq):
        sent.append((text,seq));entered.set();return {"played":True}
    q=SpeechTurn(send,lambda:False,progress_idle=lambda:False)
    assert q.submit("First acknowledgement.",progress=True)
    assert entered.wait(1)
    assert q.submit("Another update.",progress=True)
    until=time.monotonic()+1
    while not q.snapshot()["dropped_progress"] and time.monotonic()<until:time.sleep(.01)
    assert q.snapshot()["dropped_progress"]==1
    q.submit("Final answer.");q.finish()
    assert q.wait(1)
    assert sent==[("First acknowledgement.",0),("Final answer.",1)]
    assert q.snapshot()["progress_queued"]==1

def test_status_only_request_preserves_original_turn(api,monkeypatch):
    import voice_loop
    def forbidden(*args,**kwargs):raise AssertionError("status must not start a new voice turn")
    monkeypatch.setattr(voice_loop,"VoiceLoop",forbidden)
    seen=[]
    with feedback(seen) as f:
        f.observe("write_file",{"path":"private.py"},{"path":"private.py"},{"status":"completed"})
        f.action("terminal",{"command":"private command"})
        ident="a"*32
        status,_,reply=api.request("POST","/chat",body={"text":"How's the work going?",
            "persona":"moonlight","wait":False,"speak":False},headers={"X-Starlight-Request-ID":ident})
        assert status==200 and reply["agent"]["status_only"]
        assert reply["request_id"]==ident
        assert "Python script" in reply["response"] and "command to return" in reply["response"]
        assert "private" not in reply["response"]
        assert not f.closed
