"""Exact tool/argument/evidence contracts and deterministic result delivery."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain import plans as P, task_runtime as T, step_contracts as S, workspace as W
from brain import universal as U, provider, self_control as C

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for key in ("XDG_STATE_HOME","XDG_DATA_HOME","XDG_CONFIG_HOME"):
        monkeypatch.setenv(key,str(tmp_path))
    monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_PLANS","1")
    monkeypatch.delenv("STARLIGHT_COMPAT_PHRASE_ROUTES",raising=False)
    monkeypatch.setattr(C,"_MODE_CACHE",None)

def bind():
    T.bind(SimpleNamespace(name="local",model="fixture"))

def action(tool,**args):
    return {"tool":tool,"arguments":args}

def control(verb,**args):
    a={"action":verb,**args}
    op=T.begin("task_plan",a,read_only=verb in ("inspect","list"))
    result=P.command(a)
    T.finish(op,"error" if "error" in result else "completed",result)
    return result

def note_plan(content="EXACT_NOTE"):
    r=control("create",actions=[action("write_file",path="note.txt",content=content),
                                action("read_file",path="note.txt")])
    assert r["status"]=="active" and r["typed"]
    return r["plan_id"]

def test_exact_file_contract_and_cross_turn_result(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Create note then read it","moonlight",h):
        bind();pid=note_plan()
        with pytest.raises(P.PlanMismatch):
            T.begin("read_file",{"path":"note.txt"},read_only=True)
        with pytest.raises(P.PlanMismatch):
            T.begin("write_file",{"path":"different.txt","content":"EXACT_NOTE"})
        with pytest.raises(P.PlanMismatch):
            T.begin("write_file",{"path":"note.txt","content":"wrong"})
        assert "automatically" in control("checkpoint",plan_id=pid)["error"]
        args={"path":"note.txt","content":"EXACT_NOTE"}
        op=T.begin("write_file",args)
        checkpoint=T.finish(op,"completed",W.write(**{"name":args["path"],"text":args["content"]}))
        assert checkpoint["matched"] and checkpoint["progress"]["checkpointed"]==1
        assert checkpoint["progress"]["status"]=="paused" and T.current().plan_boundary
        with pytest.raises(P.PlanBlocked):T.begin("read_file",{"path":"note.txt"},read_only=True)
        T.complete("partial")
    assert P.context(h)["current_step"]["contract"]["tool"]=="read_file"
    with T.turn("b"*12,"Continue note plan","zero_two",h):
        bind();r=control("resume",plan_id=pid)
        assert r["current_step"]["contract"]["read_arguments"]=={"path":"note.txt"}
        op=T.begin("read_file",{"path":"note.txt"},read_only=True)
        actual=W.read("note.txt")
        checkpoint=T.finish(op,"completed",actual)
        assert checkpoint["matched"] and checkpoint["progress"]["status"]=="completed"
        assert "EXACT_NOTE" in S.render(checkpoint["contract"],actual,checkpoint["progress"],True)
        T.complete("completed")
    with T.Store().connect() as db:
        rows=db.execute("SELECT o.tool,o.status,o.receipt FROM plan_operations p JOIN operations o ON o.id=p.operation_id WHERE p.plan_id=? ORDER BY p.ordinal",(pid,)).fetchall()
        assert [(r["tool"],r["status"]) for r in rows]==[("write_file","completed"),("read_file","completed")]
        assert all(json.loads(r["receipt"])["contract_check"]["matched"] for r in rows)
        records=db.execute("SELECT specification FROM plan_contracts WHERE plan_id=?",(pid,)).fetchall()
        assert len(records)==2 and "EXACT_NOTE" not in json.dumps([r[0] for r in records])
        assert "EXACT_NOTE" not in json.dumps([r["receipt"] for r in rows])
        assert db.execute("PRAGMA foreign_key_check").fetchall()==[]

def test_readback_contract_rejects_changed_file(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Write note","moonlight",h):
        bind();pid=note_plan()
        op=T.begin("write_file",{"path":"note.txt","content":"EXACT_NOTE"})
        assert T.finish(op,"completed",W.write("note.txt","EXACT_NOTE"))["matched"]
        T.complete("partial")
    W.edit("note.txt","EXACT_NOTE","CHANGED")
    with T.turn("b"*12,"Read original content","zero_two",h):
        bind();control("resume",plan_id=pid)
        op=T.begin("read_file",{"path":"note.txt"},read_only=True)
        result=T.finish(op,"completed",W.read("note.txt"))
        assert not result["matched"] and result["progress"]["checkpointed"]==1
        assert result["progress"]["status"]=="paused"
        T.complete("partial")

def test_wrong_mutation_receipt_requires_review(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Write note","moonlight",h):
        bind();pid=note_plan()
        op=T.begin("write_file",{"path":"note.txt","content":"EXACT_NOTE"})
        actual=W.write("note.txt","wrong result")
        result=T.finish(op,"completed",actual)
        assert not result["matched"] and result["progress"]["status"]=="needs_review"
        T.complete("partial")
    with T.turn("b"*12,"Resume","moonlight",h):
        bind()
        assert "uncertain" in control("resume",plan_id=pid)["error"]
        T.complete("partial")
    assert P.context(h)["checkpointed"]==0

def test_contract_rejects_stale_or_unrelated_success(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Write and read","moonlight",h):
        bind()
        assert "error" in control("create",actions=[action("host_command",command="true"),action("read_file",path="x")])
        assert "error" in control("create",actions=[action("terminal",command="true"),action("read_file",path="x")])
        assert "error" in control("create",actions=[action("read_file",path="../x"),action("read_file",path="x")])
        assert "error" in control("create",actions=[action("read_file",path="x"),action("read_file",path="y")],max_steps=2)
        op=T.begin("calculator",{"expression":"2+2"},read_only=True);T.finish(op,"completed",{"value":4})
        assert "already ran" in control("create",actions=[action("read_file",path="x"),action("read_file",path="y")])["error"]
        T.complete("partial")

def test_shell_output_contract_checks_exact_bytes(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Run verified shell check","moonlight",h):
        bind()
        args={"command":"printf check","expected_output":"check"}
        r=control("create",actions=[action("terminal",**args),action("calculator",expression="5*3")])
        assert r["status"]=="active"
        with pytest.raises(P.PlanMismatch):
            T.begin("terminal",{"command":"printf check","expected_output":"different"})
        op=T.begin("terminal",args)
        # A zero exit with the wrong output must never advance.
        result=T.finish(op,"completed",{"returncode":0,"output":"wrong"})
        assert not result["matched"] and result["progress"]["status"]=="needs_review"
        T.complete("partial")

@pytest.mark.skipif(not Path("/usr/bin/bwrap").is_file(),reason="Bubblewrap required")
def test_real_shell_contract_success(tmp_path):
    h=tmp_path/"history"
    with T.turn("a"*12,"Shell check","moonlight",h):
        bind()
        args={"command":"printf contract-ok","expected_output":"contract-ok"}
        assert control("create",actions=[action("terminal",**args),action("get_time")])["status"]=="active"
        op=T.begin("terminal",args)
        result=W.shell(args["command"])
        outcome=T.finish(op,"completed",result)
        assert outcome["matched"] and "contract-ok" in S.render(outcome["contract"],result,outcome["progress"],True)
        T.complete("partial")

def test_mount_alias_only_normalization():
    assert S.workspace_name("/workspace/a.txt")=="a.txt"
    assert S.workspace_name("./a.txt")=="a.txt"
    for bad in ("/etc/passwd","/workspace/../etc/passwd","../../x","/workspace//etc/passwd"):
        with pytest.raises(ValueError):S.workspace_name(bad)

def test_live_model_loop_never_dispatches_wrong_step_or_extra_action(monkeypatch,tmp_path):
    from test_universal_agent import call,final
    h=tmp_path/"history"
    class Fixture:
        name="local";model="fixture";context=32768;bundled=False
        def __init__(self):self.round=0
        def request(self,messages,schemas,*args):
            self.round+=1
            if self.round==1:
                return call("task_plan",{"action":"create","actions":[action("write_file",path="note.txt",content="PROOF"),action("read_file",path="note.txt")]},"a")
            assert {s["function"]["name"] for s in schemas}=={"write_file"}
            if self.round==2:return call("calculator",{"expression":"1+1"},"b")
            if self.round==3:
                assert "does not match" in messages[-1]["content"]
                choice=call("write_file",{"path":"/workspace/note.txt","content":"PROOF"},"c")
                choice["message"]["tool_calls"].append(call("write_file",{"path":"forbidden.txt","content":"no"},"d")["message"]["tool_calls"][0])
                return choice
            raise AssertionError("No extra inference after committed contract")
    f=Fixture();monkeypatch.setattr(provider,"configured",lambda mode:f)
    reply="".join(U.generate("Create note then save the read step for later.","moonlight",[],h,mode="local"))
    assert "Verified creation" in reply and "1/2 steps checkpointed" in reply
    assert f.round==3 and not W.root().joinpath("forbidden.txt").exists()
    pid=U.last_meta()["plan_id"]
    class Resume:
        name="local";model="fixture";context=32768;bundled=False
        def __init__(self):self.round=0
        def request(self,messages,schemas,*args):
            self.round+=1
            if self.round==1:return call("task_plan",{"action":"resume","plan_id":pid},"e")
            if self.round==2:
                assert {s["function"]["name"] for s in schemas}=={"read_file"}
                return call("read_file",{"path":"note.txt"},"f")
            raise AssertionError("No final model summarization should be needed")
    f=Resume();monkeypatch.setattr(provider,"configured",lambda mode:f)
    answer="".join(U.generate("Continue and report actual file content.","zero_two",[],h,mode="local"))
    assert f.round==2 and "PROOF" in answer and U.last_meta()["plan_status"]=="completed"

def test_typed_result_rejects_truncated_read():
    c=S.build([action("read_file",path="x"),action("get_time")])[0][0]
    result={"path":"x","content":"fragment","verified":True,"sha256":"0"*64,"truncated":True}
    assert not S.verify(c,"completed",result)
