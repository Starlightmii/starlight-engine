"""A single fresh observation, no mutation replay, durable failure evidence."""
import json
from types import SimpleNamespace
import pytest
from brain import plans as P, task_runtime as T, step_contracts as S, workspace as W, universal as U, provider, plan_recovery as R, self_control as C
from test_universal_agent import Fake,call,final

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for key in ("XDG_STATE_HOME","XDG_DATA_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(key,str(tmp_path))
    for key in ("PLANS","PLAN_BATCH","PLAN_RECOVERY"):
        monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_"+key,"1")
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PLAN_REVIEW",raising=False)
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setattr(C,"_MODE_CACHE",None)

def action(tool,**args):return {"tool":tool,"arguments":args}
def bind():T.bind(SimpleNamespace(name="local",model="fixture"))
def control(verb,**args):
    a={"action":verb,**args};op=T.begin("task_plan",a)
    result=P.command(a);T.finish(op,"error" if "error" in result else "completed",result)
    return result
def make(a,b,budget=2):
    result=control("create",actions=[a,b],max_steps=budget)
    assert result["status"]=="active"
    return result["plan_id"]
def rows(pid):
    with T.Store().connect() as db:
        return [dict(r) for r in db.execute("SELECT p.ordinal,o.tool,o.status,o.receipt FROM plan_operations p JOIN operations o ON o.id=p.operation_id WHERE p.plan_id=? ORDER BY p.ordinal,o.started,o.id",(pid,))]
def read_step(path="note.txt"):return action("read_file",path=path)
def calc():return action("calculator",expression="6*7")
def fail_read():
    op=T.begin("read_file",{"path":"note.txt"},read_only=True)
    return T.finish(op,"error",{"error":"Temporary observation failure"})
def recover():
    tool,args=P.select_recovery_step({})
    op=T.begin(tool,args,read_only=True)
    return op,tool,args

def test_read_only_retry_then_next_step(tmp_path):
    W.write("note.txt","OBSERVED")
    with T.turn("a"*12,"Read and calculate","moonlight",tmp_path/"history"):
        bind();pid=make(read_step(),calc())
        first=fail_read()
        assert first["recovery"]["kind"]=="retry_observation" and first["progress"]["checkpointed"]==0
        assert P.execution_phase()["recovery"]["kind"]=="retry_observation"
        with pytest.raises(P.PlanBlocked):T.begin("read_file",{"path":"note.txt"},read_only=True)
        with pytest.raises(ValueError):P.select_current_step({})
        op,tool,args=recover()
        assert (tool,args)==("read_file",{"path":"note.txt"})
        out=T.finish(op,"completed",W.read("note.txt"))
        assert out["matched"] and out["recovery"]["matched"] and out["progress"]["checkpointed"]==1
        assert out["progress"]["status"]=="active"
        op=T.begin("calculator",{"expression":"6*7"},read_only=True)
        assert T.finish(op,"completed",{"value":42})["progress"]["status"]=="completed"
        T.complete("completed")
    data=rows(pid)
    assert [(r["ordinal"],r["tool"],r["status"]) for r in data]==[(0,"read_file","error"),(0,"read_file","completed"),(1,"calculator","completed")]
    assert json.loads(data[0]["receipt"])["contract_check"]["matched"] is False
    assert json.loads(data[1]["receipt"])["recovery_attempt"]["matched"] is True
    assert "OBSERVED" not in str(data)

def test_retry_failure_pauses_and_no_third_attempt(tmp_path):
    with T.turn("a"*12,"Read and calculate","moonlight",tmp_path/"history"):
        bind();pid=make(read_step(),calc())
        fail_read();op,_,_=recover()
        out=T.finish(op,"error",{"error":"Still unavailable"})
        assert out["progress"]["status"]=="paused" and not out["matched"]
        assert P.execution_phase() is None
        with pytest.raises(ValueError):P.select_recovery_step({})
        T.complete("partial")
    assert len(rows(pid))==2

def test_recovery_does_not_increase_checkpoint_budget(tmp_path):
    W.write("note.txt","READ")
    with T.turn("a"*12,"Read only first step","moonlight",tmp_path/"history"):
        bind();make(read_step(),calc(),1);fail_read()
        op,_,_=recover();out=T.finish(op,"completed",W.read("note.txt"))
        assert out["matched"] and out["progress"]["status"]=="paused"
        assert out["progress"]["checkpointed"]==1 and T.current().plan_boundary

@pytest.mark.parametrize("content",["EXPECTED","DIFFERENT"])
def test_failed_write_inspection_never_advances_or_rewrites(tmp_path,content):
    h=tmp_path/"history"
    with T.turn("a"*12,"Write exact file then calculate","moonlight",h):
        bind();pid=make(action("write_file",path="note.txt",content="EXPECTED"),calc())
        op=T.begin("write_file",{"path":"note.txt","content":"EXPECTED"})
        W.write("note.txt",content)
        first=T.finish(op,"uncertain",{"error":"Receipt lost"})
        assert first["recovery"]["kind"]=="inspect_file"
        assert "arguments" not in P.execution_phase()
        with pytest.raises(P.PlanBlocked):T.begin("write_file",{"path":"note.txt","content":"EXPECTED"})
        op,tool,args=recover()
        assert (tool,args)==("read_file",{"path":"note.txt"})
        out=T.finish(op,"completed",W.read("note.txt"))
        assert out["recovery"]["observed"] and out["recovery"]["matches_expected"]==(content=="EXPECTED")
        assert not out["matched"] and out["progress"]["status"]=="needs_review" and out["progress"]["checkpointed"]==0
        assert W.read("note.txt")["content"]==content
        T.complete("partial")
    data=rows(pid)
    assert [(r["tool"],r["status"]) for r in data]==[("write_file","uncertain"),("read_file","observed")]
    assert json.loads(data[1]["receipt"])["contract_check"]["matched"] is False
    with T.turn("b"*12,"Resume","moonlight",h):
        bind();assert "uncertain" in control("resume",plan_id=pid)["error"]

def test_inspection_wrong_path_or_unselected_read_is_blocked(tmp_path):
    with T.turn("a"*12,"Write then calculate","moonlight",tmp_path/"history"):
        bind();make(action("write_file",path="note.txt",content="EXPECTED"),calc())
        op=T.begin("write_file",{"path":"note.txt","content":"EXPECTED"})
        T.finish(op,"error",{"error":"File already exists"})
        P.select_recovery_step({})
        with pytest.raises(P.PlanBlocked):T.begin("read_file",{"path":"other.txt"},read_only=True)
        with pytest.raises(P.PlanBlocked):T.begin("read_file",{"path":"note.txt"},read_only=True)
        op,_,_=recover()
        result=T.finish(op,"error",{"error":"Path does not exist"})
        assert result["progress"]["status"]=="needs_review" and not result["recovery"]["observed"]

def test_failed_shell_and_calculation_never_offer_replay(tmp_path):
    with T.turn("a"*12,"Shell then calculate","moonlight",tmp_path/"history"):
        bind();pid=make(action("terminal",command="printf A",expected_output="A"),calc())
        op=T.begin("terminal",{"command":"printf A","expected_output":"A"})
        out=T.finish(op,"error",{"returncode":1,"output":"partial"})
        assert "recovery" not in out and out["progress"]["status"]=="needs_review"
        assert rows(pid)[0]["status"]=="uncertain"
    assert R.offer({"tool":"calculator"},"error",{"error":"Invalid expression"}) is None
    assert R.offer({"tool":"read_file"},"cancelled",{"cancelled":True}) is None
    assert R.offer({"tool":"read_file"},"error",{"error":"timeout","limited":True}) is None

def test_changed_readback_hash_not_retried(tmp_path):
    with T.turn("a"*12,"Write then read","moonlight",tmp_path/"history"):
        bind();make(action("write_file",path="note.txt",content="EXPECTED"),read_step())
        op=T.begin("write_file",{"path":"note.txt","content":"EXPECTED"})
        T.finish(op,"completed",W.write("note.txt","EXPECTED"))
        W.edit("note.txt","EXPECTED","CHANGED")
        op=T.begin("read_file",{"path":"note.txt"},read_only=True)
        out=T.finish(op,"completed",W.read("note.txt"))
        assert "recovery" not in out and out["progress"]["checkpointed"]==1 and out["progress"]["status"]=="paused"

def test_turn_end_releases_recovery_without_replay(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Write then calculate","moonlight",h):
        bind();pid=make(action("write_file",path="note.txt",content="EXPECTED"),calc())
        op=T.begin("write_file",{"path":"note.txt","content":"EXPECTED"})
        T.finish(op,"error",{"error":"Lost receipt"})
        assert P.turn_summary()["status"]=="needs_review"
    assert P.context(h)["status"]=="needs_review"
    with T.turn("b"*12,"Continue","moonlight",h):
        bind()
        with pytest.raises(ValueError):P.select_recovery_step({})
        assert "uncertain" in control("resume",plan_id=pid)["error"]

def test_agent_selects_fresh_retry_and_continues(monkeypatch,tmp_path):
    W.write("note.txt","PROOF")
    original=U.execute;attempts=[]
    def execute(name,args,*a,**kw):
        if name=="read_file":
            attempts.append(args.copy())
            if len(attempts)==1:return {"error":"Temporary read failure"}
        return original(name,args,*a,**kw)
    monkeypatch.setattr(U,"execute",execute)
    class Model(Fake):
        def request(self,messages,schemas,*args):
            if len(self.requests)==2:
                assert [x["function"]["name"] for x in schemas]==["recover_current_step"]
            return super().request(messages,schemas,*args)
    model=Model(call("create_typed_plan",{"actions":[read_step(),calc()],"steps_now":2},"a"),
                call("execute_current_step",{},"b"),call("recover_current_step",{},"c"),call("execute_current_step",{},"d"))
    monkeypatch.setattr(provider,"configured",lambda mode:model)
    answer="".join(U.generate("Read note and calculate 6*7 in a saved plan now.","moonlight",[],tmp_path/"history",mode="local"))
    assert "Fresh observation retry verified" in answer and "PROOF" in answer and "42" in answer
    assert U.last_meta()["plan_status"]=="completed" and len(attempts)==2
    assert len(U.last_meta()["plan_recovery"])==2

def test_agent_cannot_bypass_recovery_selection(monkeypatch,tmp_path):
    original=U.execute
    def execute(name,args,*a,**kw):
        if name=="read_file":return {"error":"Unavailable"}
        return original(name,args,*a,**kw)
    monkeypatch.setattr(U,"execute",execute)
    m=Fake(call("create_typed_plan",{"actions":[read_step(),calc()],"steps_now":2},"a"),
           call("execute_current_step",{},"b"),call("calculator",{"expression":"6*7"},"c"))
    monkeypatch.setattr(provider,"configured",lambda mode:m)
    answer="".join(U.generate("Read note and calculate in a saved plan.","moonlight",[],tmp_path/"history",mode="local"))
    assert "No further action" in answer and U.last_meta()["plan_checkpointed"]==0
    assert [r["tool"] for r in rows(U.last_meta()["plan_id"])]==["read_file"]

def test_disabled_mode_preserves_prior_failure_boundary(monkeypatch,tmp_path):
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PLAN_RECOVERY")
    with T.turn("a"*12,"Read and calculate","moonlight",tmp_path/"history"):
        bind();make(read_step(),calc())
        out=fail_read()
        assert "recovery" not in out and out["progress"]["status"]=="paused"
