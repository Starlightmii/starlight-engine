"""Opt-in current-turn typed batches. No stored mutation replay."""
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from brain import universal as U,provider as P,plans,task_runtime as T,workspace as W,self_control as C
from test_universal_agent import Fake,call,final

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for k in ("XDG_DATA_HOME","XDG_STATE_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_PLANS","1")
    monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_PLAN_BATCH","1")
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setattr(C,"_MODE_CACHE",None)

def action(name,**args):return {"tool":name,"arguments":args}
def create(actions,steps=3,ident="a"):
    return call("task_plan",{"action":"create","actions":actions,"max_steps":steps},ident)
def select(ident="b",args=None):
    return call("execute_current_step",{} if args is None else args,ident)
def generate(monkeypatch,tmp_path,model,prompt="Complete the requested steps now."):
    monkeypatch.setattr(P,"configured",lambda mode:model)
    return "".join(U.generate(prompt,"moonlight",[],tmp_path/"history",mode="local"))
def steps():
    return [action("write_file",path="note.txt",content="PROOF"),
            action("read_file",path="note.txt"),
            action("calculator",expression="6*7")]

def test_create_never_executes_without_selection(monkeypatch,tmp_path):
    model=Fake(create(steps()),final("All steps already finished."))
    answer=generate(monkeypatch,tmp_path,model)
    assert not (W.root()/"note.txt").exists()
    assert U.last_meta()["plan_checkpointed"]==0 and U.last_meta()["plan_status"]=="paused"
    assert "0/3" in answer and "All steps already finished" not in answer

def test_three_exact_steps_one_turn_receipts_and_no_reauthoring(monkeypatch,tmp_path):
    model=Fake(create(steps()),select("b"),select("c"),select("d"))
    answer=generate(monkeypatch,tmp_path,model)
    assert "Verified creation" in answer and "PROOF" in answer and "42" in answer
    assert U.last_meta()["plan_checkpointed"]==3 and U.last_meta()["plan_status"]=="completed"
    assert U.last_meta()["tool_calls"]==4
    assert W.read("note.txt")["content"]=="PROOF"
    assert len(model.requests)==4
    for messages,schemas in model.requests[1:]:
        assert [s["function"]["name"] for s in schemas]==["execute_current_step"]
        assert schemas[0]["function"]["parameters"]["properties"]=={}
    pid=U.last_meta()["plan_id"]
    with T.Store().connect() as db:
        rows=db.execute("SELECT o.tool,o.receipt FROM plan_operations p JOIN operations o ON o.id=p.operation_id WHERE plan_id=? ORDER BY ordinal",(pid,)).fetchall()
        assert [r["tool"] for r in rows]==["write_file","read_file","calculator"]
        assert all(json.loads(r["receipt"])["contract_check"]["matched"] for r in rows)
        specs=db.execute("SELECT specification FROM plan_contracts WHERE plan_id=?",(pid,)).fetchall()
        assert "PROOF" not in json.dumps([r[0] for r in specs])
        assert db.execute("PRAGMA foreign_key_check").fetchall()==[]

def test_budget_one_and_resume_has_no_mutation_payload(monkeypatch,tmp_path):
    actions=[action("write_file",path="one",content="1"),action("write_file",path="two",content="2")]
    model=Fake(create(actions,1),select("b"))
    generate(monkeypatch,tmp_path,model)
    assert U.last_meta()["plan_checkpointed"]==1 and U.last_meta()["plan_status"]=="paused"
    pid=U.last_meta()["plan_id"]
    assert not (W.root()/"two").exists()
    class Resume(Fake):
        def request(self,messages,schemas,*args):
            if self.requests:
                assert [s["function"]["name"] for s in schemas]==["write_file"]
            return super().request(messages,schemas,*args)
    model=Resume(call("task_plan",{"action":"resume","plan_id":pid},"c"),
                 call("write_file",{"path":"two","content":"2"},"d"))
    generate(monkeypatch,tmp_path,model,"Resume the exact saved write of 2 to two.")
    assert W.read("two")["content"]=="2" and U.last_meta()["plan_status"]=="completed"

def test_multi_select_batch_rejected_before_any_effect(monkeypatch,tmp_path):
    batch=select("b");batch["message"]["tool_calls"]+=select("c")["message"]["tool_calls"]
    model=Fake(create(steps()),batch,final("Stopped."))
    generate(monkeypatch,tmp_path,model)
    assert not (W.root()/"note.txt").exists()
    assert U.last_meta()["plan_checkpointed"]==0

def test_mixed_create_and_action_rejected(monkeypatch,tmp_path):
    batch=create(steps());batch["message"]["tool_calls"]+=call("write_file",{"path":"bad","content":"no"},"b")["message"]["tool_calls"]
    model=Fake(batch,final("Stopped."))
    generate(monkeypatch,tmp_path,model)
    assert not (W.root()/"bad").exists() and U.last_meta()["tool_calls"]==0

def test_wrong_selector_arguments_rejected(monkeypatch,tmp_path):
    model=Fake(create(steps()),select("b",{"path":"bad"}),final("Paused."))
    generate(monkeypatch,tmp_path,model)
    assert not (W.root()/"note.txt").exists()
    assert U.last_meta()["plan_checkpointed"]==0

def test_failure_stops_batch_without_next_action(monkeypatch,tmp_path):
    actions=[action("read_file",path="absent"),action("write_file",path="bad",content="no")]
    model=Fake(create(actions,2),select("b"))
    answer=generate(monkeypatch,tmp_path,model)
    assert "did not pass" in answer and U.last_meta()["plan_checkpointed"]==0
    assert U.last_meta()["plan_status"]=="paused" and not (W.root()/"bad").exists()

def test_early_model_stop_returns_only_observed_result(monkeypatch,tmp_path):
    model=Fake(create(steps()),select("b"),final("Everything including calculation is done."))
    answer=generate(monkeypatch,tmp_path,model)
    assert "Verified creation" in answer and "1/3" in answer
    assert "Everything" not in answer and U.last_meta()["outcome"]=="partial"

def test_cancel_during_batch_blocks_later_steps(monkeypatch,tmp_path):
    cancelled=False
    class Model(Fake):
        def request(self,messages,schemas,*args):
            nonlocal cancelled
            r=super().request(messages,schemas,*args)
            if len(self.requests)==3:cancelled=True
            return r
    with U.progress_context(None,lambda:cancelled):
        generate(monkeypatch,tmp_path,Model(create(steps()),select("b"),select("c")))
    assert W.read("note.txt")["content"]=="PROOF"
    assert U.last_meta()["outcome"]=="cancelled" and U.last_meta()["plan_checkpointed"]==1
    assert U.last_meta()["plan_status"]=="paused"

def test_duplicate_mutation_rejected_before_execution(tmp_path):
    with T.turn("a"*12,"Fixture","moonlight",tmp_path/"history"):
        T.bind(SimpleNamespace(name="local",model="fixture"))
        a={"action":"create","actions":[action("terminal",command="printf a",expected_output="a"),
                                      action("terminal",command="printf a",expected_output="b")],"max_steps":2}
        op=T.begin("task_plan",a)
        result=plans.command(a)
        assert "Repeated mutating effects" in result["error"]
        T.finish(op,"error",result)
        T.complete("partial")

def test_disabled_batch_preserves_single_step_contract(monkeypatch,tmp_path):
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PLAN_BATCH")
    with T.turn("a"*12,"Fixture","moonlight",tmp_path/"history"):
        T.bind(SimpleNamespace(name="local",model="fixture"))
        a={"action":"create","actions":steps(),"max_steps":3}
        op=T.begin("task_plan",a)
        result=plans.command(a)
        assert "one step per turn" in result["error"]
        T.finish(op,"error",result)
        T.complete("partial")


def test_distinct_authoring_schema_and_wire_receipt(monkeypatch,tmp_path):
    class Model(Fake):
        def request(self,messages,schemas,*args):
            if not self.requests:
                author=next(x for x in schemas if x["function"]["name"]=="create_typed_plan")
                assert set(author["function"]["parameters"]["required"])=={"actions","steps_now"}
                assert "plan_id" not in author["function"]["parameters"]["properties"]
            else:
                assert messages[-2]["tool_calls"][0]["function"]["name"]==messages[-1]["name"]
            return super().request(messages,schemas,*args)
    model=Model(call("create_typed_plan",{"actions":steps(),"steps_now":3},"a"),
                select("b"),select("c"),select("d"))
    answer=generate(monkeypatch,tmp_path,model)
    assert "PROOF" in answer and "42" in answer and U.last_meta()["plan_status"]=="completed"

def test_missing_required_budget_does_not_create_or_run(monkeypatch,tmp_path):
    model=Fake(call("create_typed_plan",{"actions":steps()},"a"),final("Stopped."))
    generate(monkeypatch,tmp_path,model)
    assert U.last_meta()["tool_calls"]==0 and not (W.root()/"note.txt").exists()
