"""Jarvis runtime: durable evidence, process lifecycle, and cancellable I/O."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from brain import provider as P, task_runtime as T, workspace as W, workspace_jobs as J
from brain import universal as U
from brain import self_control as C

@pytest.fixture(autouse=True)
def isolate(monkeypatch,tmp_path):
    for key in ("XDG_STATE_HOME","XDG_DATA_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(key,str(tmp_path))
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setattr(C,"_MODE_CACHE",None)
    yield
    with J._LOCK:
        jobs=[j for j in J._JOBS.values() if j.scope==T.scope_key(tmp_path/"history")]
    for job in jobs:
        job.cancel.set()
        assert job.done.wait(5)
    with J._LOCK:
        for job in jobs:J._JOBS.pop(job.id,None)

def local():
    return SimpleNamespace(name="local",model="fixture-model")

def read_tasks(path):
    return T.Store().recent(T.scope_key(path))

def test_private_receipts_and_cross_persona_context(tmp_path):
    history=tmp_path/"history"
    with T.turn("a"*12,"Create the requested note","moonlight",history):
        T.bind(local())
        op=T.begin("write_file",{"path":"note.txt","content":"SECRET_TOOL_ARGUMENT"})
        result=W.write("note.txt","hello")
        T.finish(op,"completed",{**result,"output":"SECRET_STDOUT","reasoning":"SECRET_REASONING"})
        T.complete("completed")
    task=read_tasks(history)[0]
    assert task["status"]=="completed"
    assert task["operations"][0]["receipt"]["sha256"]==hashlib.sha256(b"hello").hexdigest()
    assert task["operations"][0]["receipt"]["verified"] is True
    assert "SECRET_" not in json.dumps(task)
    assert T.state_path().stat().st_mode&0o777==0o600
    assert T.state_path().parent.stat().st_mode&0o777==0o700
    with T.turn("b"*12,"what happened?","zero_two",history):
        T.bind(local())
        assert T.inspect(history)["tasks"][0]["id"]=="a"*12
        assert not T.inspect(tmp_path/"other")["tasks"]

def test_crashed_process_is_not_replayed(tmp_path):
    history=tmp_path/"history"
    code="""import os,sys
from types import SimpleNamespace
from brain import task_runtime as T
with T.turn('a'*12,'Crash fixture','moonlight',sys.argv[1]):
    T.bind(SimpleNamespace(name='local',model='test'))
    T.begin('terminal',{'command':'DO_NOT_REPLAY'})
    os._exit(23)
"""
    child=subprocess.run([sys.executable,"-c",code,str(history)],timeout=8)
    assert child.returncode==23
    task=read_tasks(history)[0]
    assert task["status"]=="interrupted"
    assert task["operations"][0]["status"]=="uncertain"
    assert "DO_NOT_REPLAY" not in json.dumps(task)
    assert not W.root().joinpath("unexpected").exists()

def test_live_owner_is_not_recovered_as_crash(tmp_path):
    history=tmp_path/"history"
    with T.turn("a"*12,"Live operation","moonlight",history):
        T.bind(local())
        op=T.begin("terminal",{"command":"fixture"})
        task=read_tasks(history)[0]
        assert task["status"]=="running"
        assert task["operations"][0]["status"]=="running"
        T.finish(op,"completed",{"returncode":0})
        T.complete("completed")

def test_guest_and_cloud_do_not_write_local_task_history(tmp_path):
    history=tmp_path/"history"
    with T.turn("a"*12,"guest input","moonlight",history,False):
        T.bind(local());assert T.begin("terminal",{}) is None
    with T.turn("b"*12,"cloud input","moonlight",history):
        T.bind(SimpleNamespace(name="cloud",model="cloud"))
        assert T.begin("terminal",{}) is None
    assert not T.state_path().exists()

def test_task_ledger_rejects_symlink(tmp_path):
    target=tmp_path/"other.sqlite"
    target.write_text("untouched");target.chmod(0o600)
    T.state_path().symlink_to(target)
    with pytest.raises(RuntimeError,match="Unsafe task ledger"):
        T.Store()
    assert target.read_text()=="untouched"

@pytest.mark.skipif(not Path("/usr/bin/bwrap").is_file(),reason="Bubblewrap required")
def test_real_background_job_survives_turn_and_has_durable_receipt(tmp_path):
    history=tmp_path/"history"
    with T.turn("a"*12,"Run the fixture job","moonlight",history):
        T.bind(local());op=T.begin("workspace_process",{"action":"start"})
        result=J.start("printf 'begin'; sleep .5; printf 'end'; touch verified",timeout=5)
        ident=result["job_id"]
        assert result["running"]
        T.finish(op,"observed",result);T.complete("partial")
    with T.turn("b"*12,"Check the fixture","zero_two",history):
        T.bind(local())
        deadline=time.monotonic()+8
        while True:
            result=J.control("status",ident,1000)
            if not result["running"] or time.monotonic()>=deadline:break
        assert result["status"]=="completed" and result["returncode"]==0,result
        assert result["output"]=="beginend"
        assert W.root().joinpath("verified").is_file()
        assert T.Store().job(T.scope_key(history),ident)["status"]=="completed"
        # Both a typed ID lookup and recent task projection return actual
        # process status, not an unrelated history record.
        assert T.inspect(history,"inspect",ident)["job"]["output"]=="beginend"
        assert T.inspect(history)["jobs"][0]["output"]=="beginend"
        with J._LOCK:J._JOBS.pop(ident)
        restored=J.control("status",ident)
        assert restored["status"]=="completed" and restored["returncode"]==0
        assert "output" not in restored and restored["output_available"] is False
        assert J.control("list")["jobs"][-1]["job_id"]==ident

@pytest.mark.skipif(not Path("/usr/bin/bwrap").is_file(),reason="Bubblewrap required")
def test_real_job_stop_prevents_later_side_effect(tmp_path):
    history=tmp_path/"history"
    with T.turn("a"*12,"Run and stop a fixture","moonlight",history):
        T.bind(local());op=T.begin("workspace_process",{"action":"start"})
        result=J.start("printf ready; sleep 10; touch should_not_exist",timeout=15)
        ident=result["job_id"]
        T.finish(op,"observed",result);T.complete("partial")
    with T.turn("b"*12,"Stop it","moonlight",history):
        T.bind(local())
        started=time.monotonic()
        result=J.control("stop",ident,2000)
        assert result["status"]=="cancelled" and not result["running"]
        assert time.monotonic()-started<3
        assert not W.root().joinpath("should_not_exist").exists()

def test_actual_http_generation_cancellation(tmp_path):
    entered=threading.Event();release=threading.Event()
    arrivals=[]
    # Cold import time belongs to startup, not interruption latency.
    import realtime_voice  # noqa: F401
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            arrivals.append(time.monotonic());entered.set();release.wait(4)
            try:
                data=json.dumps({"choices":[{"message":{"content":"late"}}]}).encode()
                self.send_response(200);self.send_header("Content-Length",str(len(data)))
                self.end_headers();self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError):pass
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
    p=P.Provider("local",f"http://127.0.0.1:{server.server_port}/v1","test")
    start=time.monotonic()
    try:
        with P.interruptible(lambda:entered.is_set() and time.monotonic()-arrivals[0]>.3):
            with pytest.raises(P.ProviderCancelled):
                p.request([{"role":"user","content":"test"}],[],False,timeout=5)
        assert entered.is_set()
        assert time.monotonic()-arrivals[0]<1.5
    finally:
        release.set();server.shutdown();server.server_close();worker.join()

def test_pending_job_receipt_cannot_be_claimed_done():
    ledger=[{"tool":"workspace_process","job_id":"a"*12,"status":"observed","tool_status":"running"}]
    assert U._pending_job(ledger)
    assert "not been verified complete" in U._job_message(ledger[0])
    ledger.append({"tool":"workspace_process","job_id":"a"*12,"status":"completed","tool_status":"completed"})
    assert U._pending_job(ledger) is None

def test_default_model_driven_path_does_not_use_phrase_bypass(monkeypatch,tmp_path):
    from test_universal_agent import Fake,call,final
    path=tmp_path/"history"
    calls=[]
    p=Fake(call("network_speed",{}),final("Measured."))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    monkeypatch.setattr(U,"execute",lambda name,args,*a,**k:(calls.append(name) or {"status":"measured","message":"Measured 80 Mbps."}))
    result="".join(U.generate("Calculate my current internet speed.","moonlight",[],path,mode="local"))
    assert p.requests and calls==["network_speed"]
    assert "80 Mbps" in result
    assert read_tasks(path)[0]["operations"][0]["tool"]=="network_speed"

def test_uncertain_tool_exception_stops_before_replay(monkeypatch,tmp_path):
    from test_universal_agent import Fake,call,final
    path=tmp_path/"history";calls=[]
    p=Fake(call("launch_app",{"application":"fixture"}),final("Done"))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    def fail(*args,**kwargs):
        calls.append(1)
        raise OSError("fixture transport lost")
    monkeypatch.setattr(U,"execute",fail)
    answer="".join(U.generate("Open fixture.","moonlight",[],path,mode="local"))
    assert len(calls)==1 and "uncertain" in answer
    task=read_tasks(path)[0]
    assert task["status"]=="interrupted"
    assert task["operations"][0]["status"]=="uncertain"

def test_generic_false_completion_claim_has_bounded_repair(monkeypatch,tmp_path):
    from test_universal_agent import Fake,final
    path=tmp_path/"history"
    p=Fake(final("I opened it."),final("I've opened it."))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    answer="".join(U.generate("Open a new app.","moonlight",[],path,mode="local"))
    assert "haven't verified" in answer
    assert len(p.requests)==2 and U.last_meta()["outcome"]=="partial"
    assert not T.state_path().exists()


@pytest.mark.parametrize("code,kind,stage,started,status", [
    ("file_not_found", "FileNotFoundError", "preflight", False, "error"),
    ("file_outcome_uncertain", "FileOutcomeUncertain", "post_commit", True, "uncertain"),
])
def test_error_classification_round_trips_without_raw_arguments(tmp_path, code, kind, stage, started, status):
    history = tmp_path / "history"
    with T.turn("d" * 12, "Inspect a file operation", "moonlight", history):
        T.bind(local())
        op = T.begin("write_file", {"path": "source.html", "content": "SECRET_TOOL_ARGUMENT"})
        T.finish(op, status, {"error": "SECRET_ERROR_TEXT", "error_code": code,
                             "error_type": kind, "stage": stage, "execution_started": started,
                             "output": "SECRET_STDOUT", "content": "SECRET_SOURCE"})
        T.complete("error" if status == "error" else "interrupted")
    receipt = read_tasks(history)[0]["operations"][0]["receipt"]
    assert receipt["error_code"] == code and receipt["error_type"] == kind
    assert receipt["stage"] == stage and receipt["execution_started"] is started
    assert receipt["error_present"] is True
    assert "SECRET_" not in json.dumps(receipt)
    assert not T.Store().recent(T.scope_key(tmp_path / "different-scope"))


def test_error_classification_is_bounded_and_typed_in_durable_receipt(tmp_path):
    history = tmp_path / "history"
    with T.turn("e" * 12, "Bound diagnostic fields", "moonlight", history):
        T.bind(local())
        op = T.begin("open_web", {"value": "SECRET_TOOL_ARGUMENT"})
        T.finish(op, "error", {"error_code": "x" * 400, "error_type": "x" * 400,
                              "stage": "x" * 400, "execution_started": "false",
                              "output": "SECRET_STDOUT"})
        T.complete("error")
    receipt = read_tasks(history)[0]["operations"][0]["receipt"]
    assert all(receipt[key] == "x" * 80 for key in ("error_code", "error_type", "stage"))
    assert "execution_started" not in receipt
    assert "SECRET_" not in json.dumps(receipt)


def test_read_only_history_does_not_take_writer_lock_or_run_recovery(tmp_path):
    history=tmp_path/"history"
    with T.turn("a"*12,"Persisted task","moonlight",history):
        T.bind(local())
        op=T.begin("terminal",{"command":"fixture"})
        T.finish(op,"error",{"error":"test"})
        T.complete("partial")
    store=T.Store()
    with store.connect() as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE tasks SET status='completed' WHERE id=?",("a"*12,))
        start=time.monotonic()
        rows=T.Store(store.path,read_only=True).recent(T.scope_key(history))
        assert rows[0]["status"]=="partial"
        assert T.recent_context(history)["status"]=="partial"
        assert time.monotonic()-start<.5
        with pytest.raises(T.sqlite3.OperationalError):
            with T.Store(store.path,read_only=True).connect() as reader:
                reader.execute("UPDATE tasks SET status='completed'")
    assert T.Store(store.path,read_only=True).recent(T.scope_key(history))[0]["status"]=="completed"


def test_read_only_store_does_not_create_missing_database(tmp_path):
    p=tmp_path/"missing.sqlite"
    with pytest.raises(FileNotFoundError):
        T.Store(p,read_only=True)
    assert not p.exists()


def test_read_only_projects_dead_task_without_mutating_evidence(tmp_path):
    store=T.Store()
    scope=T.scope_key(tmp_path/"history")
    now=time.time()
    with store.connect() as db:
        db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)",
                   ("c"*12,scope,"moonlight","dead task","local","test","dead-owner","running",now,now))
        db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,?)",
                   ("op","c"*12,"terminal","digest","running","{}",now,now))
    result=T.Store(store.path,read_only=True).recent(scope)[0]
    assert result["status"]=="interrupted" and result["operations"][0]["status"]=="uncertain"
    with store.connect() as db:
        assert db.execute("SELECT status FROM tasks WHERE id=?",("c"*12,)).fetchone()[0]=="running"
        assert db.execute("SELECT status FROM operations WHERE id='op'").fetchone()[0]=="running"


def test_writer_waits_out_held_lock_instead_of_failing_turn(tmp_path):
    # Concurrent UI turns serialize on the WAL writer lock (Store recover
    # + begin). The old 2 s busy timeout failed whole turns with
    # "database is locked"; writers must wait instead.
    import sqlite3
    store=T.Store()
    locked=threading.Event()
    def hold():
        con=sqlite3.connect(store.path,timeout=15)
        try:
            con.execute("BEGIN IMMEDIATE")
            locked.set()
            time.sleep(2.5)
            con.rollback()
        finally:
            con.close()
    t=threading.Thread(target=hold); t.start()
    assert locked.wait(5)
    started=time.monotonic()
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE tasks SET updated=updated WHERE id=?",("none",))
    elapsed=time.monotonic()-started
    t.join(10)
    assert elapsed>=2.4
