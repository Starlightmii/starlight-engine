"""Opt-in grammar-constrained authoring with unchanged verified execution."""
import json
from types import SimpleNamespace
import pytest
from brain import universal as U,provider as P,plans,plan_review as R,task_runtime as T,workspace as W,step_contracts as C,self_control
from test_universal_agent import Fake,call,final
from test_plan_review import actions,verdict

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for k in ("XDG_DATA_HOME","XDG_STATE_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(k,str(tmp_path))
    for k in ("PLANS","PLAN_BATCH","PLAN_REVIEW","CONSTRAINED_PLANS"):
        monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_"+k,"1")
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setattr(self_control,"_MODE_CACHE",None)

def author(ident="a",args=None):return call("create_typed_plan",{} if args is None else args,ident)
def select(ident="b"):return call("execute_current_step",{},ident)
def obj(value):return final(json.dumps(value))
def draft(n=3,a=None):return obj({"actions":actions() if a is None else a,"steps_now":n})
def permission(scope="all",n=0):return obj({"scope":scope,"count":n})

class Model(Fake):
    def request(self,messages,schemas,*args,**kw):
        schema=kw.get("response_schema")
        if schema:
            assert schemas==[] and len(messages)==2
            if schema==R.exact_plan_schema():
                assert isinstance(messages[1]["content"],str)
                assert "proposed_ordered_actions" not in messages[1]["content"]
            elif schema==R.PERMISSION_SCHEMA:
                assert "proposed_ordered_actions" not in messages[1]["content"]
            else:
                payload=json.loads(messages[1]["content"])
                assert schema==R.exact_review_schema(len(payload["proposed_ordered_actions"]))
        elif not self.requests:
            tool=next(s for s in schemas if s["function"]["name"]=="create_typed_plan")
            assert tool["function"]["parameters"]["properties"]=={}
        return super().request(messages,schemas,*args)

def generate(monkeypatch,tmp_path,m,text="Create note.txt containing PROOF, read it back and calculate 6*7. Finish now."):
    monkeypatch.setattr(P,"configured",lambda mode:m)
    return "".join(U.generate(text,"moonlight",[],tmp_path/"history",mode="local"))

def test_exact_schema_derived_from_catalog():
    branches=C.exact_schema()["items"]["anyOf"]
    by={b["properties"]["tool"]["enum"][0]:b["properties"]["arguments"] for b in branches}
    assert set(by)==C.TOOLS
    for tool,params in by.items():
        assert params["additionalProperties"] is False
        assert params["properties"]==U.BY_NAME[tool]["properties"]
        expected=set(U.BY_NAME[tool]["required"])
        if tool=="terminal":expected.add("expected_output")
        assert set(params["required"])==expected
    assert set(by["read_file"]["properties"])=={"path"}
    assert by["system_status"]["properties"]=={}

def test_constrained_full_plan_and_independent_review(monkeypatch,tmp_path):
    m=Model(author(),draft(),verdict(),permission(),draft(),select("b"),select("c"),select("d"))
    answer=generate(monkeypatch,tmp_path,m)
    meta=U.last_meta()
    assert "42" in answer and "PROOF" in answer
    assert meta["plan_checkpointed"]==3 and meta["plan_status"]=="completed"
    assert meta["plan_drafts"][0]["steps_now"]==3
    assert meta["tool_calls"]==4
    assert m.requests[1][0][1]["content"]==m.requests[4][0][1]["content"]

def test_pause_prefix_preserved(monkeypatch,tmp_path):
    m=Model(author(),draft(2),verdict(3),permission("prefix",1),draft(2),select())
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["plan_checkpointed"]==1 and U.last_meta()["plan_status"]=="paused"
    assert U.last_meta()["plan_total"]==3

def test_save_only_has_no_execution_lease(monkeypatch,tmp_path):
    m=Model(author(),draft(0),verdict(3),permission("none"),draft(0))
    answer=generate(monkeypatch,tmp_path,m,"Save the plan but do not perform any actions yet.")
    meta=U.last_meta()
    assert meta["outcome"]=="completed" and meta["plan_status"]=="paused"
    assert meta["plan_checkpointed"]==0 and meta["plan_total"]==3 and meta["tool_calls"]==1
    assert "No planned action was executed" in answer
    assert not (W.root()/"note.txt").exists()
    with T.Store().connect() as db:
        row=db.execute("SELECT cursor,status,lease_task FROM plans WHERE id=?",(meta["plan_id"],)).fetchone()
        assert tuple(row)==(0,"paused",None)
        assert db.execute("SELECT COUNT(*) FROM plan_operations").fetchone()[0]==0
        assert "PROOF" not in str(db.execute("SELECT specification FROM plan_contracts").fetchall())

def test_zero_budget_needs_explicit_none_and_matching_projection(monkeypatch,tmp_path):
    m=Model(author(),draft(0),verdict(3),permission("unclear"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0 and not (W.root()/"note.txt").exists()

def test_author_positive_permission_zero_never_executes(monkeypatch,tmp_path):
    m=Model(author(),draft(3),verdict(3),permission("none"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0

def test_invalid_draft_reproposal_is_model_selected(monkeypatch,tmp_path):
    bad=actions();bad[1]["arguments"]["content"]="extra"
    m=Model(author(),draft(3,bad),author("b"),draft(),verdict(),permission(),draft(),select("c"),select("d"),select("e"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["plan_status"]=="completed"
    assert [x["status"] for x in U.last_meta()["plan_drafts"]]==["invalid","valid"]
    assert "invalid_draft" in m.requests[3][0][0]["content"]

def test_invalid_review_can_repropose_once(monkeypatch,tmp_path):
    m=Model(author(),draft(),final("bad"),author("b"),draft(),verdict(),permission(),draft(),select("c"),select("d"),select("e"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["plan_status"]=="completed"

def test_retry_cannot_fall_back_to_other_tool(monkeypatch,tmp_path):
    m=Model(author(),draft(),verdict(0,"revise","wrong_target_or_value"),
            call("write_file",{"path":"bad","content":"no"},"b"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0 and not (W.root()/"bad").exists()

def test_two_invalid_drafts_stop(monkeypatch,tmp_path):
    m=Model(author(),final("bad"),author("b"),final("bad"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0 and len(U.last_meta()["plan_drafts"])==2

def test_cancelled_drafting_has_no_effect(monkeypatch,tmp_path):
    flag=[False]
    class Cancel(Model):
        def request(self,messages,schemas,*args,**kw):
            result=super().request(messages,schemas,*args,**kw)
            if kw.get("response_schema"):flag[0]=True
            return result
    with U.progress_context(None,lambda:flag[0]):
        generate(monkeypatch,tmp_path,Cancel(author(),draft()))
    assert U.last_meta()["outcome"]=="cancelled" and U.last_meta()["tool_calls"]==0

def test_zero_budget_without_ticket_is_rejected(tmp_path):
    with T.turn("a"*12,"Fixture","moonlight",tmp_path/"history") as turn:
        T.bind(SimpleNamespace(name="local",model="fixture"))
        args={"action":"create","actions":actions(),"max_steps":0}
        op=T.begin("task_plan",args)
        assert "review" in plans.command(args)["error"]
        T.finish(op,"error",{})
        with pytest.raises(ValueError):R.ticket(actions(),1,0)

def test_zero_budget_requires_feature(monkeypatch):
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_CONSTRAINED_PLANS")
    with pytest.raises(ValueError):R.ticket(actions(),0,0)
    with pytest.raises(ValueError):U.validate("task_plan",{"action":"create","actions":actions(),"max_steps":0})


def test_revision_cannot_increase_prior_valid_budget(monkeypatch,tmp_path):
    m=Model(author(),draft(1),verdict(0,"revise","wrong_target_or_value"),
            author("b"),draft(3),verdict(3),permission(),draft(3),select("c"))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["plan_checkpointed"]==1
    assert U.last_meta()["plan_drafts"][1]["ceiling"]==1

def test_save_only_draft_cannot_become_execution_on_retry(monkeypatch,tmp_path):
    m=Model(author(),draft(0),verdict(0,"revise","wrong_target_or_value"),
            author("b"),draft(3))
    generate(monkeypatch,tmp_path,m)
    assert U.last_meta()["tool_calls"]==0 and not (W.root()/"note.txt").exists()

def test_review_grammar_discriminates_zero_positive_and_rejection():
    branches=R.exact_review_schema(3)["anyOf"]
    assert branches[0]["properties"]["steps_now"]=={"type":"integer","minimum":1,"maximum":3}
    assert branches[1]["properties"]["issue"]["enum"]==["no_execution"]
    assert branches[2]["properties"]["steps_now"]=={"type":"integer","minimum":0,"maximum":0}
    assert "none" not in branches[2]["properties"]["issue"]["enum"]
