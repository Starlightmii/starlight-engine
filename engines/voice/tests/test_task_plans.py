"""Durable plan state and receipt linkage across independent voice turns."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from brain import plans as P, task_runtime as T, workspace as W, workspace_jobs as J
from brain import universal as U, self_control as C, provider

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for key in ("XDG_STATE_HOME","XDG_DATA_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(key,str(tmp_path))
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_PLANS","1")
    monkeypatch.setattr(C,"_MODE_CACHE",None)
    yield
    with J._LOCK:jobs=[j for j in J._JOBS.values() if j.scope==T.scope_key(tmp_path/"history")]
    for j in jobs:
        j.cancel.set();assert j.done.wait(5)
    with J._LOCK:
        for j in jobs:J._JOBS.pop(j.id,None)

def bind():T.bind(SimpleNamespace(name="local",model="fixture"))

def control(action,**kwargs):
    args={"action":action,**kwargs}
    op=T.begin("task_plan",args,read_only=action in ("inspect","list"))
    result=P.command(args)
    T.finish(op,"error" if "error" in result else "completed",result)
    return result

def observed(tool,args,result,*,status="completed",read_only=False):
    ident=T.begin(tool,args,read_only=read_only)
    assert T.current().evidence_id==ident
    T.finish(ident,status,result)
    return ident

def create():
    result=control("create",steps=["Write a note","Read back the note"],max_steps=2)
    assert result["status"]=="active"
    return result["plan_id"]

def checkpoint(pid,step,ident):
    return control("checkpoint",plan_id=pid,step=step,evidence_id=ident)

def test_real_file_plan_across_turns(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Create and verify note","moonlight",h):
        bind();pid=create()
        op=T.begin("write_file",{"path":"note.txt","content":"JARVIS"})
        receipt=W.write("note.txt","JARVIS")
        T.finish(op,"completed",receipt)
        result=checkpoint(pid,1,op)
        assert result["checkpointed"]==1 and result["current_step"]["step"]==2
        T.complete("partial")
    assert P.context(h)["status"]=="paused"
    with T.turn("b"*12,"Continue the plan","zero_two",h):
        bind();r=control("resume",plan_id=pid)
        assert r["checkpointed"]==1
        op=T.begin("read_file",{"path":"note.txt"},read_only=True)
        result=W.read("note.txt")
        assert result["content"]=="JARVIS" and result["sha256"]==receipt["sha256"]
        T.finish(op,"completed",result)
        r=checkpoint(pid,2,op)
        assert r["status"]=="completed" and r["checkpointed"]==2
        T.complete("completed")
    assert P.context(h) is None
    with T.Store().connect() as db:
        rows=db.execute("SELECT evidence_id,evidence FROM plan_steps WHERE plan_id=? ORDER BY ordinal",(pid,)).fetchall()
        assert len(rows)==2 and all(r["evidence_id"] for r in rows)
        assert [json.loads(r["evidence"])["tool"] for r in rows]==["write_file","read_file"]
        assert "JARVIS" not in json.dumps([r["evidence"] for r in rows])

def test_checkpoint_requires_actual_current_step_receipt(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Two steps","moonlight",h):
        bind();pid=create()
        assert "error" in checkpoint(pid,1,"0"*24)
        op=observed("write_file",{"path":"x"},{"path":"x","verified":True,"sha256":"abc"})
        assert "error" in checkpoint(pid,2,op)
        assert checkpoint(pid,1,op)["checkpointed"]==1
        assert "error" in checkpoint(pid,2,op)
        assert "error" in checkpoint(pid,1,op)
        bad=observed("terminal",{"command":"false"},{"returncode":1},status="error")
        assert "error" in checkpoint(pid,2,bad)
        T.complete("partial")

def test_incomplete_write_cannot_be_repeated_across_turns(tmp_path):
    h=tmp_path/"history";args={"path":"x","content":"once"}
    with T.turn("a"*12,"Plan","moonlight",h):
        bind();pid=create()
        ident=T.begin("write_file",args);T.finish(ident,"completed",W.write("x","once"))
        T.complete("partial")
    with T.turn("b"*12,"Unattached accidental repeat","moonlight",h):
        bind()
        with pytest.raises(P.PlanReplay) as existing:
            T.begin("write_file",args)
        assert existing.value.result["plan_id"]==pid and existing.value.result["evidence_id"]==ident
    with T.turn("c"*12,"Resume","zero_two",h):
        bind();assert control("resume",plan_id=pid)["status"]=="active"
        with pytest.raises(P.PlanReplay) as existing:
            T.begin("write_file",args)
        assert existing.value.result["evidence_id"]==ident
        assert checkpoint(pid,1,ident)["checkpointed"]==1
        T.complete("partial")
    assert W.read("x")["content"]=="once"

def test_crash_blocks_uncertain_mutation_and_never_replays(tmp_path):
    h=tmp_path/"history"
    code="""import os,sys
from types import SimpleNamespace
from brain import plans as P,task_runtime as T
with T.turn('a'*12,'crash fixture','moonlight',sys.argv[1]):
    T.bind(SimpleNamespace(name='local',model='fixture'))
    op=T.begin('task_plan',{'action':'create'})
    r=P.command({'action':'create','steps':['Run a command','Read result']})
    T.finish(op,'completed',r)
    T.begin('terminal',{'command':'touch should_never_run'})
    print(r['plan_id'],flush=True)
    os._exit(23)
"""
    result=subprocess.run([sys.executable,"-c",code,str(h)],capture_output=True,text=True,timeout=8)
    assert result.returncode==23
    pid=result.stdout.strip()
    assert P.context(h)["status"]=="needs_review"
    with T.turn("b"*12,"Continue","zero_two",h):
        bind()
        assert "uncertain" in control("resume",plan_id=pid)["error"]
        state=control("inspect",plan_id=pid)
        assert state["evidence"][0]["status"]=="uncertain"
        with pytest.raises(P.PlanBlocked):
            T.begin("terminal",{"command":"touch should_never_run"})
        assert control("cancel",plan_id=pid)["status"]=="cancelled"
        T.complete("partial")
    assert not W.root().joinpath("should_never_run").exists()

def test_active_lease_rejects_competing_mutation_and_cross_scope(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Plan","moonlight",h):
        bind();pid=create()
        with T.turn("b"*12,"Competing request","zero_two",h):
            bind()
            assert "another" in control("resume",plan_id=pid)["error"].lower()
            with pytest.raises(P.PlanBlocked):
                T.begin("terminal",{"command":"true"})
            op=T.begin("read_file",{"path":"x"},read_only=True)
            assert T.current().evidence_id is None
            T.finish(op,"error",{"error":"missing"})
            T.complete("partial")
        with T.turn("c"*12,"Other owner","moonlight",tmp_path/"other"):
            bind();assert "error" in control("inspect",plan_id=pid)
            T.complete("error")
        assert control("inspect",plan_id=pid)["status"]=="active"
        T.complete("partial")
    assert P.context(h)["status"]=="paused"

def test_pending_approval_requires_matching_real_receipt(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Host script and verification","moonlight",h):
        bind();pid=create()
        observed("host_command",{"command":"fixture"},{"id":"a"*12,"kind":"approval"},status="approval")
        op=observed("calculator",{"expression":"2+2"},{"value":4},read_only=True)
        assert "pending" in checkpoint(pid,1,op)["error"]
        T.complete("approval")
    with T.turn("b"*12,"Inspect approval receipt","moonlight",h):
        bind();control("resume",plan_id=pid)
        op=observed("host_command",{"approval_id":"b"*12},{"id":"b"*12,"status":"completed","returncode":0},read_only=True)
        assert "error" in checkpoint(pid,1,op)
        op=observed("host_command",{"approval_id":"a"*12},{"id":"a"*12,"status":"completed","returncode":0},read_only=True)
        assert checkpoint(pid,1,op)["checkpointed"]==1
        T.complete("partial")

@pytest.mark.skipif(not Path("/usr/bin/bwrap").is_file(),reason="Bubblewrap required")
def test_job_start_is_not_completion_and_poll_is_evidence(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Run background job then inspect","moonlight",h):
        bind();pid=create()
        op=T.begin("workspace_process",{"action":"start","command":"sleep .5; printf done"})
        result=J.start("sleep .5; printf done",timeout=5);job=result["job_id"]
        T.finish(op,"observed",result)
        assert "error" in checkpoint(pid,1,op)
        T.complete("partial")
    with T.turn("b"*12,"Resume job plan","zero_two",h):
        bind();control("resume",plan_id=pid)
        deadline=time.monotonic()+8
        while True:
            result=J.control("status",job,1000)
            if not result["running"] or time.monotonic()>deadline:break
        assert result["status"]=="completed",result
        op=observed("workspace_process",{"action":"status","job_id":job},result,read_only=True)
        assert checkpoint(pid,1,op)["checkpointed"]==1
        T.complete("partial")

def test_cancelled_shell_requires_review(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Plan","moonlight",h):
        bind();pid=create()
        observed("terminal",{"command":"fixture"},{"returncode":-9,"cancelled":True},status="cancelled")
        T.complete("cancelled")
    assert P.context(h)["status"]=="needs_review"

def test_retention_keeps_plan_operation_evidence(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Plan","moonlight",h):
        bind();pid=create()
        op=observed("terminal",{"command":"true"},{"returncode":0})
        T.complete("partial")
    store=T.Store()
    with store.connect() as db:db.execute("UPDATE tasks SET updated=? WHERE id=?",(time.time()-40*86400,"a"*12))
    store.recover()
    with store.connect() as db:
        assert db.execute("SELECT id FROM operations WHERE id=?",(op,)).fetchone()
    with T.turn("b"*12,"Resume","zero_two",h):
        bind();assert control("resume",plan_id=pid)["status"]=="active"
        assert checkpoint(pid,1,op)["checkpointed"]==1
        T.complete("partial")

def test_schema_validation_and_local_owner_only(tmp_path):
    with pytest.raises(ValueError):U.validate("task_plan",{"action":"create","steps":["one"]})
    with pytest.raises(ValueError):U.validate("task_plan",{"action":"create","steps":[1,2]})
    h=tmp_path/"history"
    with T.turn("a"*12,"Guest","moonlight",h,False):
        bind();assert "error" in P.command({"action":"list"})
    with T.turn("b"*12,"Cloud","moonlight",h):
        T.bind(SimpleNamespace(name="cloud",model="fixture"))
        assert "error" in P.command({"action":"list"})
    assert not T.state_path().exists()

def test_unrelated_conversation_does_not_attach_or_execute_plan(monkeypatch,tmp_path):
    from test_universal_agent import Fake,final
    h=tmp_path/"history"
    with T.turn("a"*12,"Saved plan","moonlight",h):
        bind();pid=create();T.complete("partial")
    p=Fake(final("Hello!"))
    monkeypatch.setattr(provider,"configured",lambda mode:p)
    text="".join(U.generate("Hello!","zero_two",[],h,mode="local"))
    assert text=="Hello!"
    assert pid in p.requests[0][0][0]["content"]
    assert U.last_meta()["tool_calls"]==0 and P.context(h)["status"]=="paused"

def test_model_loop_commits_real_evidence_ids(monkeypatch,tmp_path):
    from test_universal_agent import call,final
    h=tmp_path/"history"
    class Fixture:
        name="local";model="fixture";context=32768;bundled=False
        def __init__(self):self.stage=0;self.pid=None
        def request(self,messages,schemas,*a):
            self.stage+=1
            latest=json.loads(messages[-1]["content"]) if messages[-1]["role"]=="tool" else {}
            if self.stage==1:return call("task_plan",{"action":"create","steps":["Write note","Read note"]},"a")
            if self.stage==2:
                self.pid=latest["plan_id"]
                return call("write_file",{"path":"note.txt","content":"OK"},"b")
            if self.stage==3:
                assert latest["verified"] and len(latest["evidence_id"])==24
                return call("task_plan",{"action":"checkpoint","plan_id":self.pid,"step":1,"evidence_id":latest["evidence_id"]},"c")
            if self.stage==4:
                assert latest["checkpointed"]==1
                return call("task_plan",{"action":"pause","plan_id":self.pid},"d")
            return final("Saved the first step.")
    p=Fixture();monkeypatch.setattr(provider,"configured",lambda mode:p)
    reply="".join(U.generate("Start the note plan, complete only the first step.","moonlight",[],h,mode="local"))
    assert U.last_meta()["plan_status"]=="paused" and U.last_meta()["outcome"]=="partial"
    assert "1/2 steps checkpointed" in reply and W.read("note.txt")["content"]=="OK"

def test_preplan_write_adopted_and_implicit_checkpoint_is_verified(tmp_path):
    h=tmp_path/"history";args={"path":"x","content":"once"}
    with T.turn("a"*12,"Write then plan","moonlight",h):
        bind();op=T.begin("write_file",args)
        T.finish(op,"completed",W.write("x","once"))
        result=control("create",steps=["Write x","Read x"]);pid=result["plan_id"]
        assert result["preplan_operations"]==1 and result["checkpointed"]==0
        assert result["evidence"][0]["evidence_id"]==op
        with pytest.raises(P.PlanReplay) as existing:T.begin("write_file",args)
        assert existing.value.result["evidence_id"]==op
        result=control("checkpoint")
        assert result["checkpointed"]==1
        assert "error" in control("checkpoint")  # no evidence for the next step
        T.complete("partial")
    with T.turn("b"*12,"Continue","zero_two",h):
        bind();assert control("resume")["plan_id"]==pid
        assert T.inspect(h,"inspect",pid)["plan"]["checkpointed"]==1
        op=T.begin("read_file",{"path":"x"},read_only=True)
        T.finish(op,"completed",W.read("x"))
        assert control("checkpoint")["status"]=="completed"
        T.complete("completed")

def test_implicit_checkpoint_rejects_ambiguous_evidence(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Plan","moonlight",h):
        bind();pid=create()
        observed("calculator",{"expression":"1+1"},{"value":2},read_only=True)
        ident=observed("calculator",{"expression":"2+2"},{"value":4},read_only=True)
        assert "unique" in control("checkpoint")["error"]
        assert checkpoint(pid,1,ident)["checkpointed"]==1
        T.complete("partial")

def test_repeated_create_returns_same_active_plan(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Plan","moonlight",h):
        bind();pid=create()
        result=control("create",steps=["Write a note","Read back the note"])
        assert result["plan_id"]==pid and result["status"]=="active"
        T.complete("partial")

def test_default_checkpoint_stops_even_if_model_would_issue_more_tools(monkeypatch,tmp_path):
    from test_universal_agent import call,final
    h=tmp_path/"history"
    class Fixture:
        name="local";model="fixture";context=32768;bundled=False
        def __init__(self):self.round=0
        def request(self,messages,schemas,*a):
            self.round+=1
            if self.round==1:return call("task_plan",{"action":"create","steps":["Write x","Read x"]},"a")
            if self.round==2:return call("write_file",{"path":"x","content":"one"},"b")
            if self.round==3:
                # The model may put a second action in the same batch.
                choice=call("task_plan",{"action":"checkpoint"},"c")
                choice["message"]["tool_calls"].append(call("write_file",{"path":"forbidden","content":"two"},"d")["message"]["tool_calls"][0])
                return choice
            raise AssertionError("Inference must stop at checkpoint boundary")
    p=Fixture();monkeypatch.setattr(provider,"configured",lambda mode:p)
    answer="".join(U.generate("Do only step one now.","moonlight",[],h,mode="local"))
    assert p.round==3 and "1/2 steps checkpointed" in answer
    assert P.context(h)["status"]=="paused"
    assert not W.root().joinpath("forbidden").exists()

def test_default_voice_catalog_excludes_experimental_plan(monkeypatch,tmp_path):
    from test_universal_agent import Fake,final
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PLANS",raising=False)
    p=Fake(final("Ready."))
    monkeypatch.setattr(provider,"configured",lambda mode:p)
    reply="".join(U.generate("Hello","moonlight",[],tmp_path/"history",mode="local"))
    assert reply=="Ready."
    assert "task_plan" not in {x["function"]["name"] for x in p.requests[0][1]}
