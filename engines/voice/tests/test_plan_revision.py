"""A failed-plan alternative is durable advice, never executable authority."""
import json
from types import SimpleNamespace
import pytest
from brain import plans as P,task_runtime as T,step_contracts as S,workspace as W,universal as U,provider,plan_revision as R,self_control as C
from test_universal_agent import Fake,call,final

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for k in ("XDG_STATE_HOME","XDG_DATA_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    for k in ("PLANS","PLAN_BATCH","PLAN_RECOVERY","PLAN_REPLAN"):
        monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_"+k,"1")
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PLAN_REVIEW",raising=False)
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setattr(C,"_MODE_CACHE",None)

def action(tool,**args):return {"tool":tool,"arguments":args}
def control(verb,**args):
    a={"action":verb,**args};op=T.begin("task_plan",a)
    result=P.command(a);T.finish(op,"error" if "error" in result else "completed",result)
    return result
def bind():T.bind(SimpleNamespace(name="local",model="fixture"))
def calc():return action("calculator",expression="6*7")
def missing():return action("read_file",path="missing.txt")
def diagnose():return {"strategy":"diagnose","actions":[action("list_files",path=".")]}
def terminal_fail():
    args={"command":"printf x; exit 1","expected_output":"x"}
    pid=control("create",actions=[action("terminal",**args),calc()],max_steps=2)["plan_id"]
    op=T.begin("terminal",args)
    out=T.finish(op,"error",{"returncode":1,"output":"x"})
    assert out["progress"]["status"]=="needs_review"
    return pid,op
def read_fail():
    pid=control("create",actions=[missing(),calc()],max_steps=2)["plan_id"]
    op=T.begin("read_file",{"path":"missing.txt"},read_only=True)
    T.finish(op,"error",{"error":"Path does not exist"})
    tool,args=P.select_recovery_step({})
    op=T.begin(tool,args,read_only=True)
    T.finish(op,"error",{"error":"Path does not exist"})
    return pid,op

def test_advisory_saved_without_new_lease_or_operation(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Run a failing shell then calculate","moonlight",h) as turn:
        bind();pid,op=terminal_fail();snap=R.capture(turn,op)
        assert snap.uncertain and snap.data["failure_receipts"][0]["receipt"]["returncode"]==1
        with T.Store().connect() as db:
            before=[tuple(x) for x in db.execute("SELECT * FROM plan_steps ORDER BY ordinal")]
            count=db.execute("SELECT COUNT(*) FROM operations").fetchone()[0]
        proposal=R.save(turn,snap,diagnose())
        assert proposal["advisory_only"] and proposal["suggested_steps"]==["list files: ."]
        assert R.capture(turn,op) is None
        with pytest.raises(ValueError):R.save(turn,snap,diagnose())
        with T.Store().connect() as db:
            assert before==[tuple(x) for x in db.execute("SELECT * FROM plan_steps ORDER BY ordinal")]
            assert count==db.execute("SELECT COUNT(*) FROM operations").fetchone()[0]
            assert tuple(db.execute("SELECT cursor,status,lease_task FROM plans WHERE id=?",(pid,)).fetchone())==(0,"needs_review",None)
            assert db.execute("PRAGMA foreign_key_check").fetchall()==[]
        T.complete("partial")
    summary=P.context(h)
    assert summary["advisory_revision"]==proposal
    with T.turn("b"*12,"Continue","zero_two",h):
        bind()
        assert "uncertain" in control("resume",plan_id=pid)["error"]
        assert control("inspect",plan_id=pid)["advisory_revision"]==proposal

def test_revision_blocks_exact_retry_and_uncertain_mutation(tmp_path):
    with T.turn("a"*12,"Shell failure","moonlight",tmp_path/"history") as turn:
        bind();_,op=terminal_fail();snap=R.capture(turn,op)
        for proposal in (
            {"strategy":"alternative","actions":[action("terminal",command="true",expected_output="")]},
            {"strategy":"alternative","actions":[action("write_file",path="new.txt",content="new")]},
            {"strategy":"stop","actions":[action("list_files",path=".")]},
        ):
            with pytest.raises(ValueError):R.save(turn,snap,proposal)
        assert R.save(turn,snap,{"strategy":"ask_user","actions":[]})["suggested_steps"]==[]

def test_read_failure_requires_new_approach_and_validates_paths(tmp_path):
    with T.turn("a"*12,"Read missing file","moonlight",tmp_path/"history") as turn:
        bind();_,op=read_fail();snap=R.capture(turn,op)
        assert not snap.uncertain
        for a in (missing(),action("read_file",path="../outside"),action("read_file",path="/etc/passwd")):
            with pytest.raises(ValueError):R.save(turn,snap,{"strategy":"diagnose","actions":[a]})
        assert R.save(turn,snap,diagnose())["strategy"]=="diagnose"

def test_previous_mutation_blocked_and_payload_not_persisted(tmp_path):
    with T.turn("a"*12,"Create then read missing file","moonlight",tmp_path/"history") as turn:
        bind();args={"path":"first","content":"ORIGINAL_PRIVATE"}
        pid=control("create",actions=[action("write_file",**args),missing()],max_steps=2)["plan_id"]
        op=T.begin("write_file",args);T.finish(op,"completed",W.write("first",args["content"]))
        op=T.begin("read_file",{"path":"missing.txt"},read_only=True)
        T.finish(op,"error",{"error":"missing"})
        tool,a=P.select_recovery_step({});op=T.begin(tool,a,read_only=True)
        T.finish(op,"error",{"error":"missing"})
        snap=R.capture(turn,op)
        assert len(snap.data["verified_checkpoints"])==1
        with pytest.raises(ValueError):R.save(turn,snap,{"strategy":"alternative","actions":[action("write_file",**args)]})
        assert R.save(turn,snap,{"strategy":"alternative","actions":[action("write_file",path="other",content="PROPOSED_SECRET") ]})["suggested_steps"]==["write file: other"]
        with T.Store().connect() as db:
            stored=db.execute("SELECT specification FROM plan_revisions").fetchone()[0]
            assert "PROPOSED_SECRET" not in stored and "ORIGINAL_PRIVATE" not in stored
            assert db.execute("SELECT cursor FROM plans WHERE id=?",(pid,)).fetchone()[0]==1
        assert not (W.root()/"other").exists()

def test_stale_evidence_cannot_commit_or_be_reused(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Read missing","moonlight",h) as turn:
        bind();pid,op=read_fail();snap=R.capture(turn,op)
        with T.Store().connect() as db:
            db.execute("UPDATE operations SET receipt=? WHERE id=?",(json.dumps({"contract_check":{"matched":False},"error_present":True,"limited":True}),op))
        with pytest.raises(ValueError):R.save(turn,snap,diagnose())
        assert R.capture(turn,op) is None
    with T.turn("b"*12,"Other owner","moonlight",tmp_path/"other-history") as turn:
        bind();turn.plan_id=pid;turn.plan_boundary=True;turn.store=T.Store();turn.opened=True
        assert R.capture(turn,op) is None

def test_saved_revision_becomes_stale_on_resume(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Read missing","moonlight",h) as turn:
        bind();pid,op=read_fail();R.save(turn,R.capture(turn,op),diagnose())
        T.complete("partial")
    with T.turn("b"*12,"Resume read","moonlight",h):
        bind();res=control("resume",plan_id=pid)
        assert res["advisory_revision"]["stale"] is True
        assert P.execution_phase()["tool"]=="read_file"

class Model(Fake):
    def request(self,messages,schemas,*args,**kw):
        if kw.get("response_schema"):
            assert schemas==[] and len(messages)==2
            payload=json.loads(messages[1]["content"])
            assert payload["actual_plan_evidence"]["failure_receipts"]
            assert "No proposed action" not in messages[0]["content"]
        return super().request(messages,schemas,*args)

def agent(monkeypatch,tmp_path,model):
    monkeypatch.setattr(provider,"configured",lambda mode:model)
    return "".join(U.generate("Save a plan to read missing.txt then calculate 6*7.","moonlight",[],tmp_path/"history",mode="local"))

def script():
    return [call("create_typed_plan",{"actions":[missing(),calc()],"steps_now":2},"a"),
            call("execute_current_step",{},"b"),call("recover_current_step",{},"c")]

def test_live_loop_advisory_after_exhausted_retry(monkeypatch,tmp_path):
    m=Model(*script(),final(json.dumps(diagnose())))
    out=agent(monkeypatch,tmp_path,m);meta=U.last_meta()
    assert "Suggested revised approach: list files: ." in out and "No proposed action was executed" in out
    assert meta["plan_checkpointed"]==0 and meta["plan_status"]=="paused" and meta["tool_calls"]==3
    assert meta["plan_revision"]["advisory_only"] and len(m.requests)==4
    assert not (W.root()/"missing.txt").exists()

def test_invalid_revision_never_dispatches(monkeypatch,tmp_path):
    bad=final(json.dumps({"strategy":"diagnose","actions":[action("write_file",path="bad",content="no")]}))
    m=Model(*script(),bad,bad)
    out=agent(monkeypatch,tmp_path,m)
    assert "No valid revised approach was saved" in out and U.last_meta()["tool_calls"]==3
    assert not (W.root()/"bad").exists()
    with T.Store().connect() as db:assert db.execute("SELECT COUNT(*) FROM plan_revisions").fetchone()[0]==0

def test_no_revision_after_success_or_disabled(monkeypatch,tmp_path):
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PLAN_REPLAN")
    m=Fake(*script())
    agent(monkeypatch,tmp_path,m)
    assert "plan_revision" not in U.last_meta() and len(m.requests)==3

def test_cancelled_revision_never_persists(monkeypatch,tmp_path):
    flag=[False]
    class Cancel(Model):
        def request(self,messages,schemas,*args,**kw):
            out=super().request(messages,schemas,*args,**kw)
            if kw.get("response_schema"):flag[0]=True
            return out
    with U.progress_context(None,lambda:flag[0]):
        out=agent(monkeypatch,tmp_path,Cancel(*script(),final(json.dumps(diagnose()))))
    assert not out and U.last_meta()["outcome"]=="cancelled"
    with T.Store().connect() as db:assert db.execute("SELECT COUNT(*) FROM plan_revisions").fetchone()[0]==0

def test_diagnostic_schema_and_validator_reject_invented_path(tmp_path):
    with T.turn("a"*12,"Read missing","moonlight",tmp_path/"history") as turn:
        bind();_,op=read_fail();snap=R.capture(turn,op)
        branches=R.schema(snap)["anyOf"][0]["properties"]["actions"]["items"]["anyOf"]
        by={b["properties"]["tool"]["enum"][0]:b["properties"]["arguments"] for b in branches}
        assert "read_file" not in by
        assert by["list_files"]["properties"]["path"]["enum"]==["."]
        for target in ("*","unknown.txt"):
            with pytest.raises(ValueError):
                R.validate(snap,{"strategy":"diagnose","actions":[action("read_file",path=target)]})
        with pytest.raises(ValueError):
            R.validate(snap,{"strategy":"diagnose","actions":[action("list_files",path="invented")]})

def test_reproposal_after_invalid_diagnostic(monkeypatch,tmp_path):
    bad=final(json.dumps({"strategy":"diagnose","actions":[action("read_file",path="*")]}))
    m=Model(*script(),bad,final(json.dumps(diagnose())))
    out=agent(monkeypatch,tmp_path,m)
    assert "Suggested revised approach" in out
    assert "previous proposal was invalid" in m.requests[-1][0][0]["content"]
    assert U.last_meta()["tool_calls"]==3 and len(m.requests)==5

def test_success_does_not_request_revision(monkeypatch,tmp_path):
    W.write("missing.txt","ACTUAL")
    m=Model(call("create_typed_plan",{"actions":[missing(),calc()],"steps_now":2},"a"),
            call("execute_current_step",{},"b"),call("execute_current_step",{},"c"))
    out=agent(monkeypatch,tmp_path,m)
    assert "42" in out and U.last_meta()["plan_status"]=="completed"
    assert "plan_revision" not in U.last_meta() and len(m.requests)==3

def test_single_diagnostic_or_uncertain_alternative_enforced(tmp_path):
    with T.turn("a"*12,"Shell failure","moonlight",tmp_path/"history") as turn:
        bind();_,op=terminal_fail();snap=R.capture(turn,op)
        schema=R.schema(snap)["anyOf"]
        assert schema[0]["properties"]["actions"]["maxItems"]==1
        assert schema[1]["properties"]["actions"]["maxItems"]==1
        assert schema[2]["properties"]["actions"]["maxItems"]==0
        for strategy in ("diagnose","alternative"):
            with pytest.raises(ValueError):
                R.validate(snap,{"strategy":strategy,"actions":[action("list_files",path="."),calc()]})

def test_diagnostic_excludes_completed_unrelated_file(tmp_path):
    with T.turn("a"*12,"Write summary then read missing file","moonlight",tmp_path/"history") as turn:
        bind();args={"path":"summary.txt","content":"COMPLETE"}
        control("create",actions=[action("write_file",**args),action("read_file",path="docs/missing.txt")],max_steps=2)
        op=T.begin("write_file",args);T.finish(op,"completed",W.write("summary.txt","COMPLETE"))
        op=T.begin("read_file",{"path":"docs/missing.txt"},read_only=True)
        T.finish(op,"error",{"error":"Path does not exist"})
        tool,a=P.select_recovery_step({});op=T.begin(tool,a,read_only=True)
        T.finish(op,"error",{"error":"Path does not exist"})
        snap=R.capture(turn,op)
        assert snap.data["known_workspace_targets"]=={"files":["docs/missing.txt"],"directories":[".","docs"]}
        with pytest.raises(ValueError):
            R.validate(snap,{"strategy":"diagnose","actions":[action("read_file",path="summary.txt")]})
        assert R.save(turn,snap,{"strategy":"diagnose","actions":[action("list_files",path="docs")]})["suggested_steps"]==["list files: docs"]
