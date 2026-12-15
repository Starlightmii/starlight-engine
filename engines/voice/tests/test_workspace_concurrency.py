"""Independent job admission, lifecycle context and conversation tests."""
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from brain import workspace as W, workspace_jobs as J, task_runtime as T
from brain import universal as U, provider as P, self_control as C, activity

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for k in ("XDG_DATA_HOME","XDG_STATE_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    monkeypatch.setattr(C,"_MODE_CACHE",None)
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_PLANS","0")
    yield
    scope=T.scope_key(tmp_path/"history")
    with J._LOCK:jobs=[job for job in J._JOBS.values() if job.scope==scope]
    for job in jobs:
        job.cancel.set()
        assert job.done.wait(5)
    with J._LOCK:
        for job in jobs:J._JOBS.pop(job.id,None)

def local():
    return SimpleNamespace(name="local",model="fixture")

def begin_job(history,command="sleep 10",cwd="."):
    with T.turn("a"*12,"Fixture background job","moonlight",history):
        T.bind(local())
        op=T.begin("workspace_process",{"action":"start"})
        result=J.start(command,cwd=cwd,timeout=15)
        T.finish(op,"observed" if result.get("running") else "error",result)
        T.complete("partial" if result.get("running") else "error")
        return result

def test_workspace_admission_is_bounded_and_releases():
    reservation=W.reserve()
    try:
        for fn in (lambda:W.read("missing"),lambda:W.write("blocked","x"),
                   lambda:W.edit("missing","x","y"),lambda:W.ls(".")):
            start=time.monotonic()
            with pytest.raises(W.WorkspaceBusy):fn()
            assert time.monotonic()-start<.8
    finally:reservation.release()
    reservation.release() # idempotent; cannot unlock a later owner's lock
    assert W.write("allowed","ok")["verified"]

def test_cancelled_reservation_does_not_write():
    with W.interruptible(lambda:True),pytest.raises(W.WorkspaceBusy,match="cancelled"):
        W.write("never","x")
    assert not (W.root()/"never").exists()
    assert W.write("yes","x")["verified"]

def test_job_refused_while_foreground_owns_workspace(tmp_path):
    r=W.reserve()
    try:
        result=begin_job(tmp_path/"history")
        assert "busy" in result["error"].lower() and "job_id" not in result
        assert T.Store().jobs(T.scope_key(tmp_path/"history"))==[]
    finally:r.release()

def test_invalid_job_directory_releases_admission(tmp_path):
    W.write("not_directory","x")
    result=begin_job(tmp_path/"history",cwd="not_directory")
    assert "error" in result and not result.get("job_id")
    assert W.write("after","ok")["verified"]

def test_failed_worker_launch_releases_admission(monkeypatch,tmp_path):
    def fail(*a,**kw):raise RuntimeError("fixture thread failure")
    monkeypatch.setattr(J.threading,"Thread",fail)
    with pytest.raises(RuntimeError,match="fixture"):
        begin_job(tmp_path/"history")
    assert W.write("after","ok")["verified"]
    assert T.Store().jobs(T.scope_key(tmp_path/"history"))[0]["status"]=="error"

@pytest.mark.skipif(not Path("/usr/bin/bwrap").is_file(),reason="Bubblewrap required")
def test_independent_conversation_and_job_context(monkeypatch,tmp_path):
    path=tmp_path/"history"
    result=begin_job(path,"printf ready; sleep 10; touch should_not_exist")
    assert result.get("running"),result
    ident=result["job_id"]
    # A different real task after the job may hide the job from the old
    # latest-task projection, but never from the independent job context.
    with T.turn("b"*12,"Unrelated calculation","zero_two",path):
        T.bind(local())
        op=T.begin("calculator",{"expression":"2+2"},read_only=True)
        T.finish(op,"completed",{"value":4});T.complete("completed")
    class Model:
        name="local";model="fixture";context=32768;bundled=False
        def request(self,messages,schemas,*args):
            assert ident in messages[0]["content"]
            assert "Independent workspace job evidence" in messages[0]["content"]
            assert "printf ready" not in messages[0]["content"]
            return {"message":{"content":"Hello from Zero Two."},"finish_reason":"stop"}
    monkeypatch.setattr(P,"configured",lambda mode:Model())
    start=time.monotonic()
    answer="".join(U.generate("Hello","zero_two",[],path,mode="local"))
    assert answer=="Hello from Zero Two." and U.last_meta()["tool_calls"]==0
    assert time.monotonic()-start<2
    with pytest.raises(W.WorkspaceBusy):W.write("blocked","no")
    assert any(x["job_id"]==ident and x["running"] for x in activity.snapshot()["background_jobs"])
    with T.turn("c"*12,"Inspect the job","zero_two",path):
        T.bind(local())
        assert J.context(path)[0]["job_id"]==ident
        assert J.control("status",ident)["running"]
        assert not J.context(tmp_path/"another")
        stopped=J.control("stop",ident,2000)
        assert stopped["status"]=="cancelled" and not stopped["running"]
        assert J.context(path)[0]["status"]=="cancelled"
    assert not (W.root()/"should_not_exist").exists()
    assert W.write("available","yes")["verified"]
    with T.turn("d"*12,"Guest","moonlight",path,False):
        assert J.context(path)==[]
    with T.turn("e"*12,"Cloud","moonlight",path):
        T.bind(SimpleNamespace(name="cloud",model="cloud"))
        assert J.context(path)==[]

@pytest.mark.skipif(not Path("/usr/bin/bwrap").is_file(),reason="Bubblewrap required")
def test_completed_job_reappears_after_live_buffer_is_removed(tmp_path):
    path=tmp_path/"history"
    result=begin_job(path,"printf completed")
    ident=result["job_id"]
    with T.turn("b"*12,"Observe","zero_two",path):
        T.bind(local())
        result=J.control("status",ident,2000)
        assert result["status"]=="completed"
        with J._LOCK:J._JOBS.pop(ident)
        row=J.context(path)[0]
        assert row["job_id"]==ident and row["status"]=="completed"
        assert row["returncode"]==0 and not row["running"]
        assert "output" not in row
