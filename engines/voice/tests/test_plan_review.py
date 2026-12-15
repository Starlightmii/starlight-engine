"""Scope review is separate from authoring, bounded and fails closed."""
import json
from types import SimpleNamespace
import pytest
from brain import universal as U,provider as P,plans,plan_review as R,task_runtime as T,workspace as W,self_control as C
from test_universal_agent import Fake,call,final

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for k in ("XDG_DATA_HOME","XDG_STATE_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    for k in ("PLANS","PLAN_BATCH","PLAN_REVIEW"):
        monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_"+k,"1")
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setattr(C,"_MODE_CACHE",None)

def action(name,**args):return {"tool":name,"arguments":args}
def actions():
    return [action("write_file",path="note.txt",content="PROOF"),
            action("read_file",path="note.txt"),action("calculator",expression="6*7")]
def create(a=None,n=3,ident="a"):
    return call("create_typed_plan",{"actions":actions() if a is None else a,"steps_now":n},ident)
def select(ident="b"):return call("execute_current_step",{},ident)
def verdict(n=3,kind="match",issue="none"):
    return final(json.dumps({"verdict":kind,"steps_now":n,"issue":issue}))
class Model(Fake):
    """First-stage verdicts are scripted; other check fixtures are explicit
    matching defaults except in the disagreement tests below."""
    permission_result=None
    projection_result=None
    def request(self,messages,schemas,*args,**kwargs):
        schema=kwargs.get("response_schema")
        if schema:
            assert schemas==[] and len(messages)==2
            if schema==R.SCHEMA:
                payload=json.loads(messages[1]["content"])
                assert set(payload)=={"latest_request","proposed_ordered_actions"}
                self.requested_text=payload["latest_request"]
                self.fixture_actions=payload["proposed_ordered_actions"]
            elif schema in (R.PERMISSION_SCHEMA,R.PROJECTION_SCHEMA):
                assert messages[1]["content"]==self.requested_text
                # No proposal or prior verdict is in either request.
                self.requests.append((messages,schemas))
                if schema==R.PERMISSION_SCHEMA:
                    value=self.permission_result or {"scope":"all","count":0}
                else:
                    value=self.projection_result or {"actions":self.fixture_actions,
                                                     "steps_now":len(self.fixture_actions)}
                return final(json.dumps(value))
            else:raise AssertionError("Unexpected review schema")
        return super().request(messages,schemas,*args)

def generate(monkeypatch,tmp_path,model,text="Create note, read it, calculate 6*7."):
    monkeypatch.setattr(P,"configured",lambda mode:model)
    return "".join(U.generate(text,"moonlight",[],tmp_path/"history",mode="local"))
def test_review_clamps_overbroad_budget(monkeypatch,tmp_path):
    model=Model(create(),verdict(1),select())
    out=generate(monkeypatch,tmp_path,model,"Create the note now; leave reading and calculation for later.")
    assert W.read("note.txt")["content"]=="PROOF"
    m=U.last_meta()
    assert m["plan_checkpointed"]==1 and m["plan_status"]=="paused"
    assert m["plan_reviews"][0]["effective_steps"]==1
    assert "1/3" in out
    assert len(model.requests)==5

def test_review_cannot_increase_budget(monkeypatch,tmp_path):
    m=Model(create(n=1),verdict(3),select())
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["plan_checkpointed"]==1

def test_review_full_batch(monkeypatch,tmp_path):
    m=Model(create(),verdict(),select("b"),select("c"),select("d"))
    out=generate(monkeypatch,tmp_path,m)
    assert "PROOF" in out and "42" in out and U.last_meta()["plan_checkpointed"]==3
    assert U.last_meta()["plan_reviews"][0]["effective_steps"]==3

def test_rejected_proposal_revised_once_before_execution(monkeypatch,tmp_path):
    wrong=actions();wrong[0]=action("write_file",path="wrong.txt",content="PROOF")
    m=Model(create(wrong),verdict(0,"revise","wrong_target_or_value"),
            create(ident="b"),verdict(),select("c"),select("d"),select("e"))
    out=generate(monkeypatch,tmp_path,m)
    assert not (W.root()/"wrong.txt").exists()
    assert "42" in out and U.last_meta()["plan_status"]=="completed"
    assert len(U.last_meta()["plan_reviews"])==2
    assert [x["function"]["name"] for x in m.requests[2][1]]==["create_typed_plan"]

def test_rejected_proposal_cannot_fall_back_to_direct_tool(monkeypatch,tmp_path):
    m=Model(create(),verdict(0,"revise","extra_action"),
            call("write_file",{"path":"bad","content":"no"},"b"))
    out=generate(monkeypatch,tmp_path,m)
    assert not (W.root()/"bad").exists() and not (W.root()/"note.txt").exists()
    assert U.last_meta()["tool_calls"]==0 and U.last_meta()["outcome"]=="partial"

def test_two_rejections_stop_without_plan(monkeypatch,tmp_path):
    m=Model(create(),verdict(0,"revise","extra_action"),create(ident="b"),
            verdict(0,"revise","unclear_scope"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0 and not (W.root()/"note.txt").exists()

@pytest.mark.parametrize("bad",[final("approved"),final('{"verdict":"match","steps_now":true,"issue":"none"}'),
    final('{"verdict":"match","steps_now":1,"steps_now":3,"issue":"none"}'),
    call("write_file",{"path":"bad","content":"no"}),{"message":{"content":"{}"},"finish_reason":"length"}])
def test_invalid_review_no_effect(monkeypatch,tmp_path,bad):
    out=generate(monkeypatch,tmp_path,Model(create(),bad))
    assert "couldn't validate" in out
    assert U.last_meta()["tool_calls"]==0 and not (W.root()/"note.txt").exists()

def test_review_plan_only_stops_without_action(monkeypatch,tmp_path):
    out=generate(monkeypatch,tmp_path,Model(create(),verdict(0,"match","no_execution")))
    assert "No planned action" in out and U.last_meta()["tool_calls"]==0

def test_legacy_create_cannot_bypass_review(monkeypatch,tmp_path):
    m=Model(call("task_plan",{"action":"create","actions":actions(),"max_steps":3}))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0

def test_runtime_ticket_one_use_exact_arguments(tmp_path):
    with T.turn("a"*12,"Fixture","moonlight",tmp_path/"history") as turn:
        T.bind(SimpleNamespace(name="local",model="fixture"))
        args={"action":"create","actions":actions(),"max_steps":1}
        op=T.begin("task_plan",args)
        assert "review" in plans.command(args)["error"]
        T.finish(op,"error",{})
        turn.review_pending=True
        with pytest.raises(plans.PlanBlocked):T.begin("write_file",{"path":"bad","content":"no"})
        turn.review_ticket=R.ticket(actions(),3,1)
        modified={**args,"actions":actions()[:2]}
        op=T.begin("task_plan",modified)
        assert "review" in plans.command(modified)["error"] and turn.review_ticket is None
        T.finish(op,"error",{})
        turn.review_ticket=R.ticket(actions(),3,1)
        op=T.begin("task_plan",args)
        result=plans.command(args)
        assert result["scope_review"]=={"proposed":3,"reviewed":1,"effective":1}
        assert turn.review_ticket is None
        T.finish(op,"completed",result)

def test_review_cancelled_before_creation(monkeypatch,tmp_path):
    flag=[False]
    class Cancel(Model):
        def request(self,messages,schemas,*args,**kw):
            result=super().request(messages,schemas,*args,**kw)
            if kw.get("response_schema"):flag[0]=True
            return result
    with U.progress_context(None,lambda:flag[0]):
        generate(monkeypatch,tmp_path,Cancel(create(),verdict()))
    assert U.last_meta()["outcome"]=="cancelled" and U.last_meta()["tool_calls"]==0
    assert not (W.root()/"note.txt").exists()

def test_disabled_review_preserves_batch_protocol(monkeypatch,tmp_path):
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PLAN_REVIEW")
    m=Fake(create(),select("b"),select("c"),select("d"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["plan_checkpointed"]==3 and "plan_reviews" not in U.last_meta()

def test_independent_projection_rejects_different_target_and_missing_step(monkeypatch,tmp_path):
    m=Model(create(),verdict(),create(ident="b"),verdict())
    mismatch=actions()
    mismatch[0]=action("write_file",path="different.txt",content="PROOF")
    m.projection_result={"actions":mismatch,"steps_now":3}
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0
    assert all(r["verdict"]=="revise" for r in U.last_meta()["plan_reviews"])
    assert not (W.root()/"note.txt").exists()
    assert R.projection(final(json.dumps({"actions":actions()[:2],"steps_now":2})),actions())==(None,"extra_action")

def test_independent_permission_vetoes_false_positive(monkeypatch,tmp_path):
    m=Model(create(),verdict())
    m.permission_result={"scope":"none","count":0}
    answer=generate(monkeypatch,tmp_path,m,"Save a plan, but do not execute any steps yet.")
    assert "No planned action" in answer
    assert U.last_meta()["tool_calls"]==0 and not (W.root()/"note.txt").exists()

def test_smallest_positive_budget_wins(monkeypatch,tmp_path):
    m=Model(create(),verdict(3),select())
    m.permission_result={"scope":"prefix","count":2}
    m.projection_result={"actions":actions(),"steps_now":1}
    generate(monkeypatch,tmp_path,m)
    info=U.last_meta()["plan_reviews"][0]
    assert (info["semantic_steps"],info["permission_steps"],info["projection_steps"],info["effective_steps"])==(3,2,1,1)
    assert U.last_meta()["plan_checkpointed"]==1

def test_invalid_independent_projection_fails_closed(monkeypatch,tmp_path):
    m=Model(create(),verdict())
    bad=actions();bad[0]["arguments"]["unexpected"]="bad"
    m.projection_result={"actions":bad,"steps_now":3}
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0 and not (W.root()/"note.txt").exists()

def test_permission_nonzero_all_never_increases_scope():
    assert R.permission(final('{"scope":"all","count":2}'),3)==2
    with pytest.raises(ValueError):R.permission(final('{"scope":"prefix","count":true}'),3)
    with pytest.raises(ValueError):R.permission(final('{"scope":"none","count":1}'),3)

def test_projection_normalizes_only_existing_workspace_alias():
    projected=actions()
    projected[0]["arguments"]["path"]="/workspace/note.txt"
    assert R.projection(final(json.dumps({"actions":projected,"steps_now":2})),actions())==(2,"none")
