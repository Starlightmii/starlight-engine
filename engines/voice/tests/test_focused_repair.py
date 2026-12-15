"""Evidence-first repair: real sandbox candidate evaluation, fake model protocol tests."""
import os,json,threading
import pytest
from brain import focused_repair as F,project_session as P,universal as U,provider
from test_project_agent import setup,session,dispatch,git
from test_universal_agent import call

@pytest.fixture(autouse=True)
def focused(monkeypatch):
    monkeypatch.setenv(F.FLAG,"1")
    monkeypatch.setattr(F.repair_admission,"check",lambda:{"admitted":True,"reason":None})

def worker(s,cancelled=None):
    return F.Worker(s,cancelled or s.cancelled)
def invoke(w,name,args=None):
    return w.registry.dispatch(name,args or {},w.session,w.session.authorize)
def evidence(w):
    return invoke(w,"project_repair_evidence")

def test_failed_trial_does_not_modify_staged_or_host_source(setup):
    root,info=setup;s=session(setup);w=worker(s)
    assert invoke(w,"project_test")["reproduced"]
    e=evidence(w);target=e["targets"][0];before=s.digest();original=s.current(info[0])
    row=invoke(w,"project_trial_body",{"target":target["id"],"body":"return 0"})
    assert row["status"]=="rejected" and not row["edited"] and not row["verified"]
    assert s.digest()==before and s.current(info[0])==original and (root/info[0]).read_bytes()==original
    assert s.state["last_test"]["snapshot_sha256"]==before
    with pytest.raises(P.Blocked,match="Identical candidate"):
        invoke(w,"project_trial_body",{"target":target["id"],"body":"return 0"})
    assert len(s.state["focused_trials"])==1
    assert not list(s.area.glob("repair-trial-*"))

def test_candidate_adoption_needs_independent_final_test_and_apply_grant(setup):
    root,info=setup;s=session(setup,("inspect","edit","run"));w=worker(s)
    assert invoke(w,"project_test")["reproduced"]
    e=evidence(w);before=(root/info[0]).read_bytes()
    result=invoke(w,"project_trial_body",{"target":e["targets"][0]["id"],"body":"return a + b"})
    assert result["edited"] and result["verified"] and s.state["last_test"] is None
    assert not s.verified()
    assert invoke(w,"project_test")["passed"] and s.verified()
    assert (root/info[0]).read_bytes()==before
    with pytest.raises(P.Blocked):s.apply()

def test_stale_target_and_unknown_id_never_run_candidate(monkeypatch,setup):
    root,info=setup;s=session(setup);w=worker(s)
    invoke(w,"project_test");evidence(w)
    with pytest.raises(P.Blocked):invoke(w,"project_trial_body",{"target":16,"body":"return 0"})
    dispatch(s,"project_edit",{"path":info[0],"old":"return a - b","new":"return a * b"})
    monkeypatch.setattr(P,"run_tests",lambda *a:pytest.fail("Stale candidate executed"))
    with pytest.raises(P.Conflict):invoke(w,"project_trial_body",{"target":1,"body":"return a + b"})

def test_missing_run_permission_no_trial_dispatch(monkeypatch,setup):
    s=session(setup,("inspect","edit"));w=worker(s)
    evidence(w)
    monkeypatch.setattr(P,"run_tests",lambda *a:pytest.fail("Denied test executed"))
    with pytest.raises(ValueError):invoke(w,"project_trial_body",{"target":1,"body":"return 0"})

def test_flag_off_rejects_all_new_actions(monkeypatch,setup):
    s=session(setup);w=worker(s);invoke(w,"project_test");evidence(w)
    monkeypatch.delenv(F.FLAG)
    with pytest.raises(ValueError):evidence(w)
    with pytest.raises(ValueError):invoke(w,"project_trial_body",{"target":1,"body":"return a + b"})
    assert not s.changed()

def test_preserves_docstring_owner_comments_and_other_functions(setup):
    root,info=setup;path=root/info[0]
    path.write_text('# owner note\n\ndef add(a, b):\n    """Important docstring."""\n    return a - b\n\ndef helper(x):\n    # owner comment\n    return x\n')
    s=session(setup);w=worker(s);invoke(w,"project_test")
    e=evidence(w);assert [x["symbol"] for x in e["targets"]]==["add"]
    result=invoke(w,"project_trial_body",{"target":1,"body":"return a + b"})
    assert result["edited"] and b'"""Important docstring."""' in s.current(info[0])
    assert b"# owner comment\n    return x" in s.current(info[0])
    assert s.current(info[0]).startswith(b"# owner note\n")

def test_cancellation_after_trial_does_not_adopt(monkeypatch,setup):
    root,info=setup;s=session(setup);stop=threading.Event();w=worker(s,stop.is_set)
    invoke(w,"project_test");evidence(w);before=s.digest()
    actual=P.run_tests
    def stop_after(*a,**kw):
        r=actual(*a,**kw);stop.set();return r
    monkeypatch.setattr(P,"run_tests",stop_after)
    result=invoke(w,"project_trial_body",{"target":1,"body":"return a + b"})
    assert not result["edited"] and s.digest()==before and not s.verified()

def test_model_recovery_from_wrong_candidate_and_real_verify(monkeypatch,setup):
    root,info=setup;s=session(setup)
    answers=iter([call("project_trial_body",{"target":1,"body":"return 0"},"a"),
                  call("project_trial_body",{"target":1,"body":"return a + b"},"b")])
    class Model:
        name="local";model="fixture";base="http://127.0.0.1:1/v1";context=12288;llama_cpp=True;native_tools=True;context_verified=True;bundled=False
        def request_stream(self,messages,schemas,*a,**kw):
            assert kw["require_tool"] and [x["function"]["name"] for x in schemas]==["project_trial_body"]
            data=json.loads(messages[1]["content"])
            assert "tests/test_logic.py" in data["evidence"]["tests"]
            return next(answers)
    monkeypatch.setattr(provider,"configured",lambda mode:Model())
    out="".join(U.generate("Repair","moonlight",[],s.area/"history",mode="local",project_session=s))
    meta=U.last_meta()
    assert "Verified repair" in out and s.verified() and meta["project_trials"]==2 and meta["project_adopted_trials"]==1
    assert meta["project_recovery_rounds"]==1 and (root/info[0]).read_text().endswith(info[2])

def test_reject_candidate_that_reduces_count_but_changes_test_id(monkeypatch,setup):
    s=session(setup);w=worker(s)
    first=invoke(w,"project_test");evidence(w);before=s.digest()
    fake={**first,"test_ids":first["test_ids"][:1],"test_count":1,"failed_tests":[],"passed":True,"reproduced":False,"returncode":0}
    monkeypatch.setattr(P,"run_tests",lambda *a,**k:fake)
    result=invoke(w,"project_trial_body",{"target":1,"body":"return a + b"})
    assert not result["edited"] and not result["verified"] and s.digest()==before

def test_reject_syntax_error_without_running(monkeypatch,setup):
    s=session(setup);w=worker(s);invoke(w,"project_test");evidence(w)
    monkeypatch.setattr(P,"run_tests",lambda *a:pytest.fail("Invalid source executed"))
    with pytest.raises(P.Blocked,match="syntax"):invoke(w,"project_trial_body",{"target":1,"body":"return ("})
    assert not s.changed()


def test_remaining_target_ranking_is_advisory():
    evidence={"tests":{"tests/test_demo.py":"def test_first(self):\n    self.assertEqual(first(), 1)\ndef test_second(self):\n    self.assertEqual(Thing().second(), 2)\n"},"targets":[{"id":1,"symbol":"first"},{"id":2,"symbol":"Thing.second"},{"id":3,"symbol":"helper"}]}
    assert F.relevant_targets(evidence,{"failed_tests":["test_second (test_demo.Tests.test_second)"]})==[2]
    assert F.relevant_targets(evidence,{"failed_tests":["unknown"]})==[]
    assert len(evidence["targets"])==3


@pytest.mark.parametrize("raw,finish",[
    ('{"target":1,"target":1,"body":"return 0"}',"stop"),
    ('{"target":true,"body":"return 0"}',"stop"),
    ('{"target":2,"body":"return 0"}',"stop"),
    ('{"target":1,"body":"return 0","extra":1}',"stop"),
    ('{"target":1,"body":"return 0"}',"length"),
    ('{"target":1,"body":""}',"stop"),
])
def test_structured_proposal_rejects_invalid_arguments(raw,finish):
    evidence={"targets":[{"id":1}]}
    with pytest.raises(P.Blocked):F.parse_proposal({"message":{"content":raw},"finish_reason":finish},evidence)

def test_structured_recovery_uses_existing_verified_dispatch(monkeypatch,setup):
    root,info=setup;s=session(setup);monkeypatch.setenv(F.PROPOSAL_FLAG,"1")
    monkeypatch.setattr(F.repair_admission,"check",lambda:{"admitted":True,"reason":None})
    replies=iter([call("project_trial_body",{"target":1,"body":"return 0"},"a"),
                  {"message":{"content":json.dumps({"target":1,"body":"return a + b"})},"finish_reason":"stop"}])
    class Model:
        name="local";model="fixture";base="http://127.0.0.1:1/v1";context=12288;llama_cpp=True;native_tools=True;context_verified=True;bundled=False
        def request_stream(self,messages,schemas,*a,**kw):
            if not schemas:
                assert kw["response_schema"]["properties"]["target"]["enum"]==[1]
                assert "rejected_proposals" in json.loads(messages[1]["content"])
            return next(replies)
    monkeypatch.setattr(provider,"configured",lambda mode:Model())
    answer="".join(U.generate("Repair","moonlight",[],s.area/"history",mode="local",project_session=s))
    assert "Verified repair" in answer and s.verified() and U.last_meta()["project_structured_requests"]==1
    assert (root/info[0]).read_text().endswith(info[2])

def test_structured_proposal_rejects_embedded_tool_calls():
    with pytest.raises(P.Blocked):
        F.parse_proposal({"message":{"content":'{"target":1,"body":"return 0"}',"tool_calls":[{}]},"finish_reason":"stop"},{"targets":[{"id":1}]})

@pytest.mark.parametrize("proposals",["0","1"])
def test_resource_pressure_prevents_new_dispatch(monkeypatch,setup,proposals):
    root,info=setup;s=session(setup);monkeypatch.setenv(F.PROPOSAL_FLAG,proposals)
    monkeypatch.setattr(F.repair_admission,"check",lambda:{"admitted":False,"reason":"low_available_ram"})
    class Model:
        name="local";model="fixture";base="http://127.0.0.1:1/v1";context=12288;llama_cpp=True;native_tools=True;context_verified=True;bundled=False
        def request_stream(self,*a,**kw):pytest.fail("Inference should not start")
    monkeypatch.setattr(provider,"configured",lambda mode:Model())
    monkeypatch.setattr(P,"run_tests",lambda *a:pytest.fail("Test should not start"))
    answer="".join(U.generate("Repair","moonlight",[],s.area/"history",mode="local",project_session=s))
    assert "low_available_ram" in answer and not s.changed() and U.last_meta()["tool_calls"]==0


def test_context_count_retries_transient_timeout_only(monkeypatch):
    monkeypatch.setattr(F.time,"sleep",lambda _:None)
    attempts=[]
    checks=[]
    def count(*args):
        attempts.append(args)
        if len(attempts)==1:raise provider.ProviderError("Local API unavailable (TimeoutError)")
        return 111
    assert F.fit_repair_context(count,None,[],[],False,100,F.time.monotonic()+10,
                                lambda:False,lambda:checks.append(1))==111
    assert len(attempts)==2 and len(checks)==3


@pytest.mark.parametrize("message,budget,attempts",[
    ("Local API unavailable (TimeoutError)",10,2),
    ("Local API unavailable (TimeoutError)",2,1),
    ("Local API HTTP 400",10,1),
    ("Provider stream failed",10,1),
])
def test_context_failure_is_bounded(monkeypatch,message,budget,attempts):
    monkeypatch.setattr(F.time,"sleep",lambda _:None)
    calls=[]
    def count(*args):
        calls.append(args)
        raise provider.ProviderError(message)
    with pytest.raises(provider.ProviderError):
        F.fit_repair_context(count,None,[],[],False,100,F.time.monotonic()+budget,
                             lambda:False,lambda:None)
    assert len(calls)==attempts


@pytest.mark.parametrize("state",["pressure","cancel"])
def test_no_generation_after_change_during_token_count(monkeypatch,setup,state):
    s=session(setup)
    changed=[]
    class Model:
        name="local";model="fixture";base="http://127.0.0.1:1/v1";context=12288;llama_cpp=True;native_tools=True;context_verified=True;bundled=False
        def count_input_tokens(self,*args):
            changed.append(1)
            if state=="cancel":monkeypatch.setattr(s,"cancelled",lambda:True)
            return 200
        def request_stream(self,*args,**kw):pytest.fail("Generation should not start")
    monkeypatch.setattr(provider,"configured",lambda mode:Model())
    monkeypatch.setattr(F.repair_admission,"check",lambda:{"admitted":not changed,"reason":"low_available_ram"})
    answer="".join(U.generate("Repair","moonlight",[],s.area/"history",mode="local",project_session=s))
    assert changed==[1] and not s.changed()
    assert ("Cancelled" if state=="cancel" else "low_available_ram") in answer
