"""Priority leases, independent lifecycle, privacy and no tool execution."""
import json
import threading
import time
from types import SimpleNamespace
import pytest
from brain import background_reasoning as B,inference_priority as Q,provider as P,task_runtime as T,universal as U,activity,self_control as C
from test_universal_agent import Fake,call,final

REAL_SUPPORTED=B.supported

def analysis(text):return final(text)

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for key in ("XDG_STATE_HOME","XDG_DATA_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(key,str(tmp_path))
    monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_BACKGROUND_REASONING","1")
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PLANS",raising=False)
    monkeypatch.setattr(C,"_MODE_CACHE",None)
    monkeypatch.setattr(Q,"BROKER",Q.Broker(grace=.01,foreground_timeout=.5))
    monkeypatch.setattr(B,"_JOBS",{})
    monkeypatch.setattr(B,"supported",lambda p:p.name=="local")
    yield
    with B._LOCK:jobs=list(B._JOBS.values())
    for j in jobs:j.cancel.set()
    for j in jobs:assert j.done.wait(2)

class Model(Fake):
    context=12288
    def __init__(self,*answers,background=None):
        super().__init__(*answers);self.bg=background or (lambda:analysis("A useful answer."))
        self.bg_requests=[]
        self.bg_parameters=[]
    def request(self,messages,schemas,*args,**kwargs):
        assert not Q.BROKER.in_background(),"Background must use SSE"
        return super().request(messages,schemas,*args)
    def request_stream(self,messages,schemas,*args,**kwargs):
        assert Q.BROKER.in_background()
        assert schemas==[] and len(messages)==2
        assert not kwargs.get("candidate")
        assert P._CANCEL_POLL.get()==B.CANCEL_POLL_SECONDS
        self.bg_requests.append(messages)
        self.bg_parameters.append(tuple(args[:2]))
        return self.bg()

def owner(tmp_path,p,action,ident="a",history="history",text="Analyze this in the background."):
    if action["action"]=="start" and "focus" not in action:action={**action,"focus":text}
    with Q.BROKER.foreground(),T.turn(ident*12,text,"moonlight",tmp_path/history) as turn:
        T.bind(p)
        op=T.begin("background_reasoning",action,read_only=action["action"] in ("list","status"))
        out=B.command(action)
        T.finish(op,"error" if "error" in out else "completed",out)
        T.complete("completed")
        return out

def await_job(ident):
    job=B._JOBS[ident]
    assert job.done.wait(3)
    return job

def test_foreground_preempts_and_background_regenerates(tmp_path):
    entered=threading.Event();released=threading.Event();calls=[]
    def background():
        calls.append(1)
        if len(calls)==1:
            entered.set()
            check=P._CANCEL_CHECK.get()
            deadline=time.monotonic()+2
            while not check() and time.monotonic()<deadline:time.sleep(.005)
            assert check()
            released.set()
            raise P.ProviderCancelled("preempted")
        return analysis("SECOND_COMPLETE")
    p=Model(background=background)
    res=owner(tmp_path,p,{"action":"start"})
    assert res["status"]=="queued"
    assert entered.wait(2)
    with Q.BROKER.foreground():
        assert released.is_set() and Q.BROKER.snapshot()["background_lease"] is False
        assert len(calls)==1
        with Q.BROKER.foreground():assert Q.BROKER.snapshot()["foreground_turns"]==1
    j=await_job(res["job_id"])
    assert (j.status,j.attempts,j.preemptions,j.answer)==("completed",2,1,"SECOND_COMPLETE")
    assert j.request=="" and j.provider is None

def test_start_is_deferred_until_foreground_exits(tmp_path):
    p=Model()
    with Q.BROKER.foreground():
        res=owner(tmp_path,p,{"action":"start"})
        time.sleep(.04)
        assert B._JOBS[res["job_id"]].status=="queued" and not p.bg_requests
    assert await_job(res["job_id"]).status=="completed"

def test_explicit_stop_independent_and_no_duplicate(tmp_path):
    entered=threading.Event()
    def background():
        entered.set();check=P._CANCEL_CHECK.get()
        while not check():time.sleep(.005)
        raise P.ProviderCancelled("cancelled")
    p=Model(background=background)
    res=owner(tmp_path,p,{"action":"start"});ident=res["job_id"]
    assert entered.wait(2)
    # Foreground preemption may yield the active request but does not stop job.
    with Q.BROKER.foreground():
        assert "already active" in owner(tmp_path,p,{"action":"start"},ident="b")["error"]
        stopped=owner(tmp_path,p,{"action":"stop","job_id":ident},ident="c")
        assert stopped["status"] in ("stopping","cancelled")
    j=await_job(ident)
    assert j.status=="cancelled" and not j.answer

def test_scope_privacy_and_ephemeral_result(tmp_path):
    p=Model(background=lambda:analysis("PRIVATE_ANSWER"))
    res=owner(tmp_path,p,{"action":"start"},text="PRIVATE_REQUEST")
    ident=res["job_id"];j=await_job(ident)
    assert j.status=="completed"
    assert owner(tmp_path,p,{"action":"status","job_id":ident},ident="b",history="other")["error"]=="Unknown reasoning job ID"
    out=owner(tmp_path,p,{"action":"status","job_id":ident},ident="c")
    assert out["analysis"]=="PRIVATE_ANSWER"
    assert "PRIVATE" not in json.dumps(B.public_snapshot())
    assert "PRIVATE" not in json.dumps(activity.snapshot())
    with T.Store().connect() as db:
        row=dict(db.execute("SELECT * FROM reasoning_jobs WHERE id=?",(ident,)).fetchone())
        assert row["status"]=="completed" and row["result_sha256"] and row["result_chars"]==14
        assert "PRIVATE" not in json.dumps(row)
    with B._LOCK:B._JOBS.pop(ident)
    saved=owner(tmp_path,p,{"action":"status","job_id":ident},ident="d")
    assert saved["status"]=="completed" and not saved["output_available"] and "analysis" not in saved

@pytest.mark.parametrize("choice",[call("terminal",{"command":"no"}),{"message":{"content":"partial"},"finish_reason":"length"},final(""),
    final('{"analysis":"ok","job_id":"fake"}'),
    analysis("**Job ID:** fake-id"),analysis("")])
def test_invalid_completion_never_dispatches(tmp_path,choice):
    p=Model(background=lambda:choice)
    j=await_job(owner(tmp_path,p,{"action":"start"})["job_id"])
    assert j.status=="error" and not j.answer

def test_durable_dead_worker_recovery_no_replay(tmp_path):
    p=Model()
    ident=owner(tmp_path,p,{"action":"start"})["job_id"]
    j=await_job(ident)
    with T.Store().connect() as db:
        db.execute("UPDATE reasoning_jobs SET status='running',owner='dead:99999999:0' WHERE id=?",(ident,))
    with B._LOCK:B._JOBS.pop(ident)
    T.Store()
    saved=owner(tmp_path,p,{"action":"status","job_id":ident},ident="b")
    assert saved["status"]=="interrupted" and not saved["output_available"]
    assert len(p.bg_requests)==1

def test_universal_selects_control_then_returns_receipt(monkeypatch,tmp_path):
    p=Model(call("background_reasoning",{"action":"start","focus":"Analyze the design"}))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    out="".join(U.generate("Analyze the design in the background.","moonlight",[],tmp_path/"history",mode="local"))
    meta=U.last_meta()
    assert "queued" in out and "not yet verified" in out and len(p.requests)==1
    assert meta["tool_calls"]==1
    ident=meta["background_reasoning"]["job_id"]
    assert await_job(ident).status=="completed"
    assert p.bg_requests[0][1]["content"]=="Analyze the design"
    assert "background_reasoning" in [x["function"]["name"] for x in p.requests[0][1]]

def test_ordinary_chat_does_not_start_job(monkeypatch,tmp_path):
    p=Model(final("Hello."))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    assert "".join(U.generate("Hello","moonlight",[],tmp_path/"history",mode="local"))=="Hello."
    assert not B._JOBS and not p.bg_requests

def test_mixed_batch_rejected_before_dispatch(monkeypatch,tmp_path):
    value=call("background_reasoning",{"action":"start"},"a")
    value["message"]["tool_calls"]+=call("write_file",{"path":"bad","content":"no"},"b")["message"]["tool_calls"]
    p=Model(value);monkeypatch.setattr(P,"configured",lambda mode:p)
    assert "separate request" in "".join(U.generate("Analyze and write","moonlight",[],tmp_path/"history",mode="local"))
    assert not B._JOBS and U.last_meta()["tool_calls"]==0

def test_flag_off_and_nonowner_no_schema(monkeypatch,tmp_path):
    p=Model(final("Hi"),final("Hi"))
    monkeypatch.setattr(P,"configured",lambda mode:p)
    assert "".join(U.generate("Hi","moonlight",[],tmp_path/"history",mode="local",speaker="other"))=="Hi"
    assert not p.requests[0][1]
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_BACKGROUND_REASONING")
    "".join(U.generate("Hi","moonlight",[],tmp_path/"history",mode="local"))
    assert not any(x["function"]["name"]=="background_reasoning" for x in p.requests[1][1])
    assert not B._JOBS

def test_unresponsive_background_fails_closed_without_foreground_dispatch():
    q=Q.Broker(grace=0,foreground_timeout=.03)
    entered=threading.Event();release=threading.Event()
    def background():
        with q.background(lambda:False,time.monotonic()+2):
            entered.set();release.wait(2)
    th=threading.Thread(target=background);th.start()
    try:
        assert entered.wait(1)
        with pytest.raises(Q.PriorityBusy):
            with q.foreground():pytest.fail("Unsafe overlapping admission")
        assert q.snapshot()["foreground_turns"]==0
    finally:release.set();th.join(2)

def test_provider_eligibility_uses_verified_loopback(monkeypatch):
    # The production helper rejects remote and unverified providers.
    good=P.Provider("local","http://127.0.0.1:8081/v1","x",context=4096,llama_cpp=True,context_verified=True)
    assert REAL_SUPPORTED(good)
    assert not REAL_SUPPORTED(P.Provider("local","https://example.com/v1","x",context=4096,llama_cpp=True,context_verified=True))
    assert not REAL_SUPPORTED(P.Provider("local","http://127.0.0.1:8081/v1","x",llama_cpp=True))

def test_invalid_answer_retries_once_without_new_job(tmp_path):
    choices=iter([analysis("Job ID: fake"),analysis("A bounded queue uses backpressure.")])
    p=Model(background=lambda:next(choices))
    ident=owner(tmp_path,p,{"action":"start"})["job_id"]
    job=await_job(ident)
    assert job.status=="completed" and job.attempts==2 and job.preemptions==0
    assert job.answer=="A bounded queue uses backpressure."
    assert len(B._JOBS)==1
    assert "Previous output was invalid" in p.bg_requests[1][0]["content"]

def test_focus_is_literal_current_request_excerpt(tmp_path):
    p=Model()
    res=owner(tmp_path,p,{"action":"start","focus":"A different private task"},text="Analyze a queue in the background.")
    assert "exact excerpt" in res["error"] and not B._JOBS
    res=owner(tmp_path,p,{"action":"start","focus":"Analyze a queue"},ident="b",text="Analyze a queue in the background.")
    assert await_job(res["job_id"]).status=="completed"
    assert p.bg_requests[0][1]["content"]=="Analyze a queue"

def test_token_limit_has_one_adaptive_repair_and_durable_attempts(tmp_path):
    choices=iter([{"message":{"content":"PARTIAL_PRIVATE","reasoning_content":"HIDDEN_PRIVATE"},"finish_reason":"length"},
                  analysis("Complete answer.")])
    p=Model(background=lambda:next(choices))
    ident=owner(tmp_path,p,{"action":"start"})["job_id"]
    j=await_job(ident)
    assert j.status=="completed" and j.answer=="Complete answer."
    assert p.bg_parameters==[(True,B.BASE_TOKENS),(False,B.REPAIR_TOKENS)]
    assert "token limit" in p.bg_requests[1][0]["content"]
    with T.Store().connect() as db:
        rows=[dict(r) for r in db.execute("SELECT * FROM reasoning_attempts WHERE job_id=? ORDER BY ordinal",(ident,))]
        assert [(r["status"],r["issue"],r["finish_reason"]) for r in rows]==[
            ("error","token_limit","length"),("completed",None,"stop")]
        assert rows[0]["content_chars"]==15 and rows[0]["reasoning_chars"]==14
        assert "PRIVATE" not in json.dumps(rows)

def test_preemption_does_not_consume_quality_repair(tmp_path):
    entered=threading.Event();attempts=[]
    def background():
        attempts.append(1)
        if len(attempts) in (1,3):
            entered.set()
            check=P._CANCEL_CHECK.get()
            while not check():time.sleep(.005)
            raise P.ProviderCancelled("preempted")
        if len(attempts)==2:return {"message":{"content":"partial"},"finish_reason":"length"}
        return analysis("Complete repaired answer.")
    p=Model(background=background)
    ident=owner(tmp_path,p,{"action":"start"})["job_id"]
    for target in (1,3):
        deadline=time.monotonic()+2
        while len(attempts)<target and time.monotonic()<deadline:time.sleep(.005)
        assert len(attempts)==target
        with Q.BROKER.foreground():assert not Q.BROKER.snapshot()["background_lease"]
    j=await_job(ident)
    assert (j.status,j.attempts,j.preemptions)==("completed",4,2)
    assert p.bg_parameters==[(True,B.BASE_TOKENS),(True,B.BASE_TOKENS),
                             (False,B.REPAIR_TOKENS),(False,B.REPAIR_TOKENS)]
    with T.Store().connect() as db:
        assert [r[0] for r in db.execute("SELECT status FROM reasoning_attempts WHERE job_id=? ORDER BY ordinal",(ident,))]==["preempted","error","preempted","completed"]

def test_nonretryable_provider_or_tool_error(tmp_path):
    def changed():raise P.ProviderError("Local server changed models during the turn; no new action was accepted")
    p=Model(background=changed)
    j=await_job(owner(tmp_path,p,{"action":"start"})["job_id"])
    assert j.status=="error" and j.issue=="provider_error" and j.attempts==1
    p=Model(background=lambda:call("terminal",{"command":"no"}))
    j=await_job(owner(tmp_path,p,{"action":"start"},ident="b")["job_id"])
    assert j.status=="error" and j.issue=="unexpected_action" and j.attempts==1

def test_timeout_repair_and_repeated_truncation_never_publish(tmp_path):
    choices=iter([P.ProviderError("Provider request failed (TimeoutError)"),
                  {"message":{"content":"Partial text"},"finish_reason":"length"}])
    def background():
        c=next(choices)
        if isinstance(c,Exception):raise c
        return c
    p=Model(background=background)
    j=await_job(owner(tmp_path,p,{"action":"start"})["job_id"])
    assert j.status=="error" and j.issue=="token_limit" and j.attempts==2 and not j.answer
    assert p.bg_parameters==[(True,B.BASE_TOKENS),(False,B.REPAIR_TOKENS)]

def test_context_bound_clamps_budget_or_rejects_before_start(tmp_path):
    p=Model();p.context=len(B.SYSTEM.encode("utf-8"))+max(len(x.encode("utf-8")) for x in B.REPAIR.values())+384+700
    system,thinking,budget=B._profile(p,"Brief question")
    assert thinking and B.MIN_TOKENS<=budget<B.BASE_TOKENS
    with pytest.raises(B.CompletionIssue):B._profile(p,"x"*2400)
    res=owner(tmp_path,p,{"action":"start"},text="x"*2400)
    assert "context budget" in res["error"] and not B._JOBS

def test_dead_attempt_recovery_marks_interrupted(tmp_path):
    p=Model()
    ident=owner(tmp_path,p,{"action":"start"})["job_id"];await_job(ident)
    with T.Store().connect() as db:
        db.execute("UPDATE reasoning_jobs SET status='running',owner='dead:99999999:0' WHERE id=?",(ident,))
        db.execute("UPDATE reasoning_attempts SET status='running' WHERE job_id=?",(ident,))
    with B._LOCK:B._JOBS.pop(ident)
    store=T.Store()
    with store.connect() as db:
        assert tuple(db.execute("SELECT status,issue FROM reasoning_attempts WHERE job_id=?",(ident,)).fetchone())==("interrupted","process_ended")

def test_stream_total_timeout_is_retryable_request_timeout():
    assert B._failure(P.ProviderError("Provider stream total timeout"))=="request_timeout"
    assert B._failure(P.ProviderError("Provider request failed (TimeoutError)"))=="request_timeout"
    assert B._failure(P.ProviderError("Local server changed models during the turn; no new action was accepted"))=="provider_error"

def test_stream_protocol_failure_never_falls_back_to_buffered(tmp_path):
    def bad():raise P.ProviderError("Provider stream closed without completion")
    p=Model(background=bad)
    j=await_job(owner(tmp_path,p,{"action":"start"})["job_id"])
    assert j.status=="error" and j.issue=="provider_error" and j.attempts==1
    assert not j.answer and not p.requests
    with T.Store().connect() as db:
        row=db.execute("SELECT status,issue,finish_reason FROM reasoning_attempts WHERE job_id=?",(j.id,)).fetchone()
        assert tuple(row)==("error","provider_error",None)

def test_background_poll_scope_is_restored(tmp_path):
    p=Model()
    assert P._CANCEL_POLL.get()==.15
    j=await_job(owner(tmp_path,p,{"action":"start"})["job_id"])
    assert j.status=="completed" and P._CANCEL_POLL.get()==.15
