"""Initial real-project milestone: Git preservation, oracle, grants, undo."""
import json,os,subprocess,threading,time
from pathlib import Path
import pytest
from brain import project_session as P,capabilities as C,universal as U,provider,task_runtime as T

def git(root,*args):
    return subprocess.check_output(["/usr/bin/git","-C",str(root),*args],env={**os.environ,"GIT_OPTIONAL_LOCKS":"0"})

def fixture(root,variant=0):
    root.mkdir()
    git(root,"init","-q");git(root,"config","user.name","Fixture");git(root,"config","user.email","fixture@example.invalid")
    (root/"tests").mkdir()
    if variant==0:
        path="src/math_ops.py";symbol="add"
        source="def add(a, b):\n    return a - b\n"
        fixed="def add(a, b):\n    return a + b\n"
        test="import unittest\nfrom src.math_ops import add\n\nclass MathTests(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(4, 3), 7)\n    def test_zero(self):\n        self.assertEqual(add(0, 0), 0)\n"
    else:
        path="billing/rates.py";symbol="total"
        source="def total(cents, count):\n    return cents + count\n"
        fixed="def total(cents, count):\n    return cents * count\n"
        test="import unittest\nfrom billing.rates import total\n\nclass RateTests(unittest.TestCase):\n    def test_quantity(self):\n        self.assertEqual(total(125, 3), 375)\n    def test_one(self):\n        self.assertEqual(total(200, 1), 200)\n"
    target=root/path;target.parent.mkdir();target.write_text(source)
    (root/"tests/test_logic.py").write_text(test)
    (root/"README.md").write_text("Original documentation\n")
    (root/".env").write_text("PRIVATE_FIXTURE=DO_NOT_COPY\n")
    git(root,"add",".");git(root,"commit","-qm","initial")
    # Both staged and unstaged user work in the actual repair target.
    target.write_text("# user staged note\n"+source);git(root,"add",path)
    target.write_text("# user staged note\n# user unstaged note\n"+source)
    (root/"README.md").write_text("User unrelated unstaged documentation\n")
    (root/"local-notes.txt").write_text("Untracked user work\n")
    return path,symbol,source,fixed

@pytest.fixture
def setup(monkeypatch,tmp_path):
    monkeypatch.setenv("STARLIGHT_EXPERIMENTAL_PROJECT_AGENT","1")
    monkeypatch.setenv("XDG_STATE_HOME",str(tmp_path/"state"))
    monkeypatch.setenv("XDG_DATA_HOME",str(tmp_path/"data"))
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    root=tmp_path/"project";info=fixture(root)
    return root,info

def session(setup,effects=("inspect","edit","run","apply")):
    root,_=setup
    return P.Session(root,effects)

def dispatch(s,name,args=None):
    with s.lock:return P.build_registry().dispatch(name,args or {},s,s.authorize)

def repair(s,info):
    path,symbol,source,fixed=info
    baseline=dispatch(s,"project_test")
    assert baseline["reproduced"] and baseline["returncode"]==1,baseline
    assert dispatch(s,"project_search",{"query":symbol,"kind":"symbol"})["matches"][0]["path"]==path
    assert source in dispatch(s,"project_read",{"path":path})["content"]
    dispatch(s,"project_edit",{"path":path,"old":source,"new":fixed})
    passed=dispatch(s,"project_test")
    assert passed["passed"] and passed["returncode"]==0,passed
    assert s.verified()
    return baseline,passed

def test_real_dirty_project_repair_apply_undo(setup):
    root,info=setup;path,_,source,fixed=info
    before=(root/path).read_bytes();index=(root/".git/index").read_bytes()
    dirty=git(root,"status","--porcelain=v1","-z")
    other={n:(root/n).read_bytes() for n in ("README.md","local-notes.txt",".env","tests/test_logic.py")}
    s=session(setup)
    assert not (s.work/".env").exists() and not (s.work/".git").exists()
    assert (s.work/"local-notes.txt").read_bytes()==other["local-notes.txt"]
    assert (s.work/path).read_bytes()==before
    first,last=repair(s,info)
    assert first["test_count"]==last["test_count"]==2 and first["test_ids"]==last["test_ids"]
    assert (root/path).read_bytes()==before
    diff=dispatch(s,"project_diff")
    assert diff["changed"]==[path] and "-    return a - b" in diff["diff"] and "+    return a + b" in diff["diff"]
    receipt=s.apply()
    assert receipt["verified"] and s.state["state"]=="applied"
    assert (root/path).read_bytes()==before.replace(source.encode(),fixed.encode())
    assert (root/".git/index").read_bytes()==index
    assert all((root/n).read_bytes()==v for n,v in other.items())
    assert P.undo(s.id)["verified"] and (root/path).read_bytes()==before
    assert git(root,"status","--porcelain=v1","-z")==dirty and (root/".git/index").read_bytes()==index
    with pytest.raises(P.Blocked):P.undo(s.id)

def test_concurrent_edit_survives(setup):
    root,info=setup;path=info[0];s=session(setup);repair(s,info)
    independent=(root/path).read_text()+"# concurrent user edit\n"
    (root/path).write_text(independent)
    with pytest.raises(P.Conflict):s.apply()
    assert (root/path).read_text()==independent and s.state["state"]=="ready"

def test_exchange_conflict_preserves_displaced_user_version(monkeypatch,setup):
    root,info=setup;path=info[0];s=session(setup);repair(s,info)
    replacement=(root/path).read_bytes()+b"# concurrent exchange edit\n"
    original=P.exchange;calls=[]
    def race(fd,a,b):
        if not calls:
            with os.fdopen(os.open(b,os.O_WRONLY|os.O_TRUNC,dir_fd=fd),"wb") as f:f.write(replacement)
        calls.append(1);return original(fd,a,b)
    monkeypatch.setattr(P,"exchange",race)
    with pytest.raises(P.Conflict):s.apply()
    assert (root/path).read_bytes()==replacement and s.state["state"]=="apply_uncertain"
    assert len(calls)==2

def test_undo_conflict_preserves_later_edit(setup):
    root,info=setup;path=info[0];s=session(setup);repair(s,info);s.apply()
    later=(root/path).read_text()+"# later edit\n";(root/path).write_text(later)
    with pytest.raises(P.Conflict):P.undo(s.id)
    assert (root/path).read_text()==later

def test_grant_denial_expiry_revocation_cancellation_zero_dispatch(monkeypatch,setup):
    root,info=setup;s=session(setup,("inspect",))
    assert {x["function"]["name"] for x in P.build_registry().discover(s)}=={"project_tree","project_search","project_read","project_diff"}
    monkeypatch.setattr(s,"test",lambda a:pytest.fail("Denied test dispatched"))
    monkeypatch.setattr(s,"edit",lambda a:pytest.fail("Denied edit dispatched"))
    with pytest.raises(ValueError):dispatch(s,"project_test")
    with pytest.raises(ValueError):dispatch(s,"project_edit",{"path":info[0],"old":"a","new":"b"})
    monkeypatch.setattr(s,"tree",lambda a:pytest.fail("Denied observation dispatched"))
    s.grant.expires=time.monotonic()-1
    with pytest.raises(P.Blocked):dispatch(s,"project_tree")
    s.grant.expires=time.monotonic()+100;s.grant.revoked.set()
    with pytest.raises(P.Blocked):dispatch(s,"project_tree")
    s.grant.revoked.clear();s.external_cancel=lambda:True
    with pytest.raises(P.Blocked):dispatch(s,"project_tree")
    monkeypatch.delenv("STARLIGHT_EXPERIMENTAL_PROJECT_AGENT")
    with pytest.raises(ValueError):dispatch(s,"project_tree")

def test_path_escape_and_test_oracle_denied(setup):
    root,info=setup;s=session(setup)
    for name in ("../outside","/etc/passwd",".env",".git/index"):
        with pytest.raises(P.Blocked):dispatch(s,"project_read",{"path":name})
    with pytest.raises(P.Blocked):dispatch(s,"project_edit",{"path":info[0],"old":"a","new":"b"})
    dispatch(s,"project_test")
    with pytest.raises(P.Blocked):dispatch(s,"project_edit",{"path":"tests/test_logic.py","old":"7","new":"1"})
    with pytest.raises(P.Blocked):dispatch(s,"project_edit",{"path":info[0],"old":"not there","new":"x"})
    assert not s.changed()

def test_symlink_and_hardlink_rejected(setup):
    root,info=setup;outside=root.parent/"outside.txt";outside.write_text("private")
    (root/"leak.txt").symlink_to(outside)
    with pytest.raises((OSError,P.Blocked)):session(setup)
    (root/"leak.txt").unlink();os.link(outside,root/"leak.txt")
    with pytest.raises(P.Blocked):session(setup)
    assert outside.read_text()=="private"

def test_test_oracle_and_proof_invalidation(setup):
    root,info=setup;s=session(setup);repair(s,info)
    path=info[0]
    dispatch(s,"project_edit",{"path":path,"old":"return a + b","new":"return a - b"})
    assert not s.verified()
    with pytest.raises(P.Blocked):s.apply()
    assert (root/path).read_text().endswith(info[2])

def test_multi_file_staging_host_apply_and_undo(setup):
    root,info=setup;(root/"extra.py").write_text("VALUE = 1\n")
    s=session(setup);repair(s,info)
    dispatch(s,"project_edit",{"path":"extra.py","old":"VALUE = 1","new":"VALUE = 2"})
    assert dispatch(s,"project_test")["passed"] and s.verified()
    assert s.apply()["file_count"]==2 and (root/"extra.py").read_text()=="VALUE = 2\n"
    assert P.undo(s.id)["verified"] and (root/"extra.py").read_text()=="VALUE = 1\n"
    assert (root/info[0]).read_text().endswith(info[2])

def test_index_change_and_pending_checkpoint_no_replay(setup):
    root,info=setup;s=session(setup);repair(s,info)
    git(root,"add","README.md")
    with pytest.raises(P.Conflict):s.apply()
    s.state["state"]="apply_pending";s.save()
    with pytest.raises(P.Blocked):s.apply()
    with pytest.raises(P.Blocked):P.undo(s.id)

def test_registry_duplicate_load_atomic_and_schema_copy(setup):
    s=session(setup);r=P.build_registry()
    original=r.discover(s)
    original[0]["function"]["name"]="fake"
    assert r.discover(s)[0]["function"]["name"]=="project_tree"
    with pytest.raises(ValueError):r.load([r.get("project_tree")])
    assert len(r.discover(s))==7

def test_no_project_authority_in_normal_voice_or_guest_cloud(monkeypatch,setup):
    s=session(setup)
    def forbidden(*a,**kw):pytest.fail("No model inference or project dispatch allowed")
    monkeypatch.setattr(provider,"configured",forbidden)
    for speaker,mode in (("other","local"),("starlight","cloud")):
        out="".join(U.generate("Repair","moonlight",[],s.area/"history",speaker=speaker,mode=mode,project_session=s))
        assert "requires" in out and U.last_meta()["tool_calls"]==0
    assert not any(x["function"]["name"].startswith("project_") for x in U.CATALOG)


def test_shadow_unittest_module_does_not_replace_runner(setup):
    root,info=setup
    (root/"unittest.py").write_text("raise RuntimeError('shadow unittest')\n")
    s=session(setup)
    first=dispatch(s,"project_test")
    assert first["reproduced"] and first["test_count"]==2 and "shadow unittest" not in first["stderr"]

def test_inverse_checkpoint_tamper_prevents_host_apply(setup):
    root,info=setup;s=session(setup);repair(s,info)
    (s.area/"baseline"/info[0]).write_text("damaged checkpoint")
    with pytest.raises(P.Conflict,match="Inverse checkpoint"):s.apply()
    assert (root/info[0]).read_text().endswith(info[2])

def test_skipped_test_oracle_not_accepted(setup):
    root,info=setup
    p=root/"tests/test_logic.py";p.write_text(p.read_text().replace("    def test_add","    @unittest.skip('fixture')\n    def test_add"))
    s=session(setup)
    observed=dispatch(s,"project_test")
    assert not observed["passed"] and not observed["reproduced"] and not s.verified()

def test_cancelled_sandbox_test_not_published(setup):
    root,info=setup
    p=root/"tests/test_logic.py";p.write_text(p.read_text().replace("        self.assertEqual(add(4, 3), 7)","        import time; time.sleep(5)\n        self.assertEqual(add(4, 3), 7)"))
    s=session(setup);stop=threading.Event();s.external_cancel=stop.is_set
    th=threading.Timer(.3,stop.set);th.start()
    try:
        result=dispatch(s,"project_test")
        assert result["cancelled"] and not result["passed"] and not s.verified()
    finally:th.cancel();th.join()

def test_model_inspection_batch_and_single_edit_recovery(monkeypatch,setup):
    from test_universal_agent import call,final
    root,info=setup;path,_,source,fixed=info
    first=call("project_tree",{},"a")
    first["message"]["tool_calls"]+=call("project_test",{},"b")["message"]["tool_calls"]
    edit=call("project_edit",{"path":path,"old":source,"new":fixed},"c")
    edit["message"]["tool_calls"]+=call("project_edit",{"path":path,"old":fixed,"new":source},"d")["message"]["tool_calls"]
    answers=iter([first,edit,call("project_test",{},"e")])
    class Model:
        name="local";model="fixture";base="http://127.0.0.1:1/v1";context=12288;llama_cpp=True;native_tools=True;context_verified=True;bundled=False
        def request_stream(self,messages,schemas,*a,**kw):
            return next(answers)
    monkeypatch.setattr(provider,"configured",lambda mode:Model())
    s=session(setup)
    out="".join(U.generate("Repair","moonlight",[],s.area/"history",mode="local",project_session=s))
    assert "Verified repair" in out and s.verified() and U.last_meta()["tool_calls"]==4
    assert U.last_meta()["project_rejected_batches"]==1
    assert s.current(path).endswith(fixed.encode())
    assert (root/path).read_text().endswith(source)


def test_copy_inventory_rejects_untracked_or_symlink_in_private_copy(setup):
    root,info=setup;s=session(setup)
    extra=s.work/"extra.py";extra.write_text("x=1")
    with pytest.raises(P.Conflict):s.digest()
    extra.unlink();extra.symlink_to(root/info[0])
    with pytest.raises(P.Conflict):s.changed()


def test_reopen_fresh_grant_invalidates_stale_owner_and_reuses_proof(setup):
    root,info=setup;s=session(setup);repair(s,info)
    before=s.state["last_test"]["snapshot_sha256"]
    reopened=P.Session.reopen(s.id,("inspect","edit","run","apply"))
    assert reopened.verified() and reopened.state["last_test"]["snapshot_sha256"]==before
    with pytest.raises(P.Blocked,match="newer local grant"):dispatch(s,"project_tree")
    with pytest.raises(P.Blocked):s.apply()
    assert reopened.apply()["verified"]
    assert P.undo(s.id)["verified"]

def test_persistent_revocation_and_session_busy(setup):
    root,info=setup;s=session(setup)
    with P.file_lock(s.area/"session.lock"):
        with pytest.raises(P.Blocked,match="busy"):P.Session.reopen(s.id,("inspect",))
        assert P.revoke(s.id)["revoked"]
    assert P.status(s.id)["revoked"]
    with pytest.raises(P.Blocked):dispatch(s,"project_tree")
    with pytest.raises(P.Blocked):P.Session.reopen(s.id,("inspect",))

def test_cross_process_revoke_interrupts_running_test(setup):
    import sys
    root,info=setup
    p=root/"tests/test_logic.py";p.write_text(p.read_text().replace("        self.assertEqual(add(4, 3), 7)","        import time; time.sleep(5)\n        self.assertEqual(add(4, 3), 7)"))
    s=session(setup)
    def revoke():
        subprocess.check_call([sys.executable,"-c","from brain import project_session as P; P.revoke("+repr(s.id)+")"])
    worker=threading.Timer(.3,revoke);worker.start()
    try:
        t=time.monotonic();result=dispatch(s,"project_test")
        assert result["cancelled"] and not result["passed"] and time.monotonic()-t<3
    finally:worker.cancel();worker.join()
    assert P.status(s.id)["revoked"]

def crash_child(s,code,expected=79):
    import sys
    child=subprocess.run([sys.executable,"-c",code, s.id],capture_output=True,text=True,timeout=10)
    assert child.returncode==expected,child.stdout+child.stderr

def test_real_crash_after_exchange_reconciles_without_replay(setup):
    from brain import project_transactions as TX
    root,info=setup;path=info[0];s=session(setup);repair(s,info)
    baseline=(root/path).read_bytes();fixed=s.current(path);index=(root/".git/index").read_bytes()
    crash_child(s,"import os,sys; from brain import project_session as P\ns=P.Session.reopen(sys.argv[1],('inspect','edit','run','apply'))\noriginal=P.exchange\ndef crash(*a):\n original(*a); os._exit(79)\nP.exchange=crash\ns.apply()")
    assert (root/path).read_bytes()==fixed
    state=P.status(s.id);assert state["state"]=="apply_pending"
    inode=(root/path).stat().st_ino
    observed=TX.recover(s.id)
    assert observed["status"]=="applied" and observed["replayed"] is False
    assert (root/path).stat().st_ino==inode
    assert observed["observations"][0]["retained_temp"]=="known"
    assert P.undo(s.id)["verified"] and (root/path).read_bytes()==baseline
    assert (root/".git/index").read_bytes()==index

def test_crash_partial_batch_undo_only_confirmed_files(setup):
    from brain import project_transactions as TX
    root,info=setup;path=info[0];(root/"extra.py").write_text("VALUE = 1\n")
    s=session(setup);repair(s,info)
    dispatch(s,"project_edit",{"path":"extra.py","old":"VALUE = 1","new":"VALUE = 2"})
    assert dispatch(s,"project_test")["passed"]
    baseline=(root/path).read_bytes();idx=(root/".git/index").read_bytes()
    crash_child(s,"import os,sys; from brain import project_session as P\ns=P.Session.reopen(sys.argv[1],('inspect','edit','run','apply'))\noriginal=P.replace_checked\ndef crash(*a,**k):\n original(*a,**k); os._exit(79)\nP.replace_checked=crash\ns.apply()")
    assert (root/"extra.py").read_text()=="VALUE = 2\n" and (root/path).read_bytes()==baseline
    rec=TX.recover(s.id);assert rec["status"]=="partially_applied" and not rec["replayed"]
    assert [r["state"] for r in rec["observations"]]==["applied","not_applied"]
    assert P.undo(s.id)["verified"]
    assert (root/"extra.py").read_text()=="VALUE = 1\n" and (root/path).read_bytes()==baseline and (root/".git/index").read_bytes()==idx

def test_crash_undo_observation_reconciles_without_second_write(setup):
    from brain import project_transactions as TX
    root,info=setup;path=info[0];s=session(setup);repair(s,info)
    baseline=(root/path).read_bytes();s.apply()
    crash_child(s,"import os,sys; from brain import project_session as P\noriginal=P.exchange\ndef crash(*a):\n original(*a); os._exit(79)\nP.exchange=crash\nP.undo(sys.argv[1])")
    assert (root/path).read_bytes()==baseline
    inode=(root/path).stat().st_ino
    rec=TX.recover(s.id);assert rec["status"]=="undone" and not rec["replayed"]
    assert (root/path).stat().st_ino==inode
    with pytest.raises(P.Blocked):P.undo(s.id)

def test_multi_apply_conflict_preflight_never_changes_first_file(setup):
    root,info=setup;path=info[0];(root/"extra.py").write_text("VALUE = 1\n")
    s=session(setup);repair(s,info)
    dispatch(s,"project_edit",{"path":"extra.py","old":"VALUE = 1","new":"VALUE = 2"})
    assert dispatch(s,"project_test")["passed"]
    (root/path).write_text("concurrent user content\n")
    with pytest.raises(P.Conflict):s.apply()
    assert (root/"extra.py").read_text()=="VALUE = 1\n" and (root/path).read_text()=="concurrent user content\n"

def test_reopen_rechecks_original_baseline(setup):
    root,info=setup;s=session(setup);repair(s,info)
    (root/"README.md").write_text("Concurrent unrelated edit")
    with pytest.raises(P.Conflict):P.Session.reopen(s.id,("inspect","edit","run"))
    assert (root/"README.md").read_text()=="Concurrent unrelated edit"

def test_reopen_rejects_tampered_baseline(setup):
    root,info=setup;s=session(setup)
    (s.area/"baseline"/info[0]).write_text("tampered")
    with pytest.raises(P.Conflict):P.Session.reopen(s.id,("inspect",))


def test_optional_command_scope_and_real_build(setup):
    root,info=setup
    restricted=session(setup)
    assert "project_command" not in {x["function"]["name"] for x in P.build_registry().discover(restricted)}
    with pytest.raises(ValueError):dispatch(restricted,"project_command",{"command":"true"})
    s=session(setup,("inspect","edit","run","command"))
    names={x["function"]["name"] for x in P.build_registry().discover(s)}
    assert {"project_command","project_build"}<=names
    result=dispatch(s,"project_build")
    assert result["verified"] and result["compiled_count"]==2 and result["returncode"]==0
    output=dispatch(s,"project_command",{"command":"printf 'int main(void){return 0;}' > /tmp/demo.c; gcc /tmp/demo.c -o /tmp/demo && /tmp/demo && printf BUILD_OK"})
    assert output["returncode"]==0 and output["stdout"]=="BUILD_OK" and output["verified"]
    assert not s.changed() and not s.verified()

def test_sandbox_command_no_host_or_snapshot_mutation(setup):
    root,info=setup;s=session(setup,("inspect","command"))
    before=s.digest()
    out=dispatch(s,"project_command",{"command":"printf hello; printf diagnostic >&2; test ! -e /project/.env && test ! -e /project/.git && test ! -e /home/starlight && test ! -e /run/user/1000 && ! touch /project/should-not-write"})
    assert out["returncode"]==0 and out["stdout"]=="hello" and "diagnostic" in out["stderr"]
    assert not (root/"should-not-write").exists() and not (s.work/"should-not-write").exists() and s.digest()==before
    with pytest.raises(P.Blocked):dispatch(s,"project_command",{"command":"pwd","cwd":"../"})
    with pytest.raises(P.Blocked):dispatch(s,"project_command",{"command":"pwd","cwd":"/"})
    result=dispatch(s,"project_command",{"command":"pwd","cwd":"src"})
    assert result["stdout"].strip()=="/project/src"

def test_sandbox_timeout_cancellation_and_output_bound(setup):
    s=session(setup,("inspect","command"))
    result=dispatch(s,"project_command",{"command":"sleep 4","timeout":1})
    assert result["timed_out"] and not result["verified"]
    result=dispatch(s,"project_command",{"command":"yes output"})
    assert result["limited"] and not result["verified"]
    stop=threading.Event();s.external_cancel=stop.is_set
    th=threading.Timer(.2,stop.set);th.start()
    try:
        result=dispatch(s,"project_command",{"command":"sleep 4"})
        assert result["cancelled"] and not result["verified"]
    finally:th.cancel();th.join()

def test_build_check_not_repair_oracle(setup):
    root,info=setup;s=session(setup,("inspect","edit","run","command","apply"))
    result=dispatch(s,"project_command",{"command":"printf 'Ran 2 tests in 0.001s\\nOK\\n' >&2"})
    assert result["verified"] and not s.state["first_test"] and not s.verified()
    with pytest.raises(P.Blocked):dispatch(s,"project_edit",{"path":info[0],"old":"return a - b","new":"return a + b"})
    assert dispatch(s,"project_build")["verified"]
    with pytest.raises(P.Blocked):s.apply()

def test_version_checked_line_patch_recovers_exact_edit_failure(setup):
    root,info=setup;s=session(setup);path=info[0]
    assert dispatch(s,"project_test")["reproduced"]
    with pytest.raises(P.EditRejected) as e:
        dispatch(s,"project_edit",{"path":path,"old":"wrong old text","new":"unused"})
    obs=e.value.observation
    assert "4:     return a - b" in obs["numbered_source"]
    with pytest.raises(P.EditRejected):
        dispatch(s,"project_patch",{"path":path,"version":"0"*16,"start_line":4,"end_line":4,"new":"    return a + b"})
    result=dispatch(s,"project_patch",{"path":path,"version":obs["version"],"start_line":4,"end_line":4,"new":"    return a + b"})
    assert result["verified"] and dispatch(s,"project_test")["passed"] and s.verified()
    assert (root/path).read_text().endswith(info[2])

def test_line_patch_oracle_and_syntax_protection(setup):
    root,info=setup;s=session(setup);dispatch(s,"project_test")
    src=dispatch(s,"project_read",{"path":info[0]})
    with pytest.raises(P.EditRejected):
        dispatch(s,"project_patch",{"path":info[0],"version":src["version"],"start_line":4,"end_line":4,"new":"    return ("})
    with pytest.raises(P.Blocked):
        dispatch(s,"project_patch",{"path":"tests/test_logic.py","version":src["version"],"start_line":1,"end_line":1,"new":"pass"})
    assert not s.changed()


def test_preview_and_list_do_not_reopen_grant(setup):
    root,info=setup;s=session(setup);repair(s,info)
    state=P.load_state(s.area,s.id)
    assert "-    return a - b" in P.preview(s.id)
    assert "+    return a + b" in P.preview(s.id)
    assert P.list_sessions()==[{"session_id":s.id,"root":str(root),"state":"ready","revoked":False}]
    assert P.load_state(s.area,s.id)==state and (root/info[0]).read_text().endswith(info[2])
    P.revoke(s.id)
    assert P.preview(s.id) and P.list_sessions()[0]["revoked"]

def test_registry_result_schema_and_approval_no_dispatch():
    schema={"type":"function","function":{"name":"fixture","parameters":{"type":"object","properties":{},"required":[]}}}
    calls=[]
    cap=C.Capability("fixture",1,schema,{"type":"object","required":["verified"],"properties":{"verified":{"type":"boolean"}}},
                     "inspect",lambda c,a:".",lambda c:True,lambda c,a:calls.append(1) or {"verified":"false"},
                     lambda c,a,r:True,"observe_only")
    registry=C.Registry();registry.load([cap])
    assert registry.dispatch("fixture",{},None,lambda *a:{"kind":"approval"})=={"kind":"approval"} and not calls
    with pytest.raises(RuntimeError,match="Invalid capability receipt"):
        registry.dispatch("fixture",{},None,lambda *a:None)
    assert calls==[1]
