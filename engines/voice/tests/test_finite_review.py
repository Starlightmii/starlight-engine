import hashlib
import json
from pathlib import Path
import pytest
from brain import finite_review as F, sandbox_runner, task_runtime as T
from desktop import host_files

def choice(source,kind="reference_python"):
    return {"finish_reason":"stop","message":{"content":json.dumps({"kind":kind,"source":source})}}

def receipt(stdout):
    return {"environment":"host","returncode":0,"stdout_complete":True,
            "stdout":stdout,"verified":True}

def target(tmp_path,source="print(2870)\n"):
    p=tmp_path/"authored.py"
    p.write_text(source)
    return p, (str(p),hashlib.sha256(p.read_bytes()).hexdigest())

def test_direct_invocation_only_and_version(tmp_path):
    p,key=target(tmp_path)
    authored={key[0]:key[1]}
    args={"command":f'python3 -u "{p}"',"cwd":str(tmp_path)}
    assert F.candidate(args,authored)==key
    for command in ("python3 authored.py --test","python3 authored.py; true",
                    "python3 authored.py > output","python3 $FILE",
                    "python3 -c 'print(1)'","python3 missing.py"):
        assert F.candidate({"command":command,"cwd":str(tmp_path)},authored) is None
    p.write_text("print(210)")
    assert F.candidate(args,authored) is None

def test_independent_mismatch_cannot_be_hidden_by_successful_exit(tmp_path,monkeypatch):
    p,key=target(tmp_path)
    calls=[]
    def ask(messages,schema,budget):
        calls.append(messages)
        payload=json.loads(messages[-1]["content"])
        assert payload=={"latest_request":"Sum the integers from 1 to 20 in a program and run it."}
        return choice("print(sum(range(1,21)))")
    monkeypatch.setattr(F,"reference",lambda source,cancelled:"210\n")
    review=F.Review()
    out=review.apply(key,receipt("2870\n"),"Sum the integers from 1 to 20 in a program and run it.",ask,lambda:False)
    assert out["returncode"]==0 and out["verification_state"]=="failed"
    assert out["semantic_check"]=={"matched":False} and not out["retry_original"]
    assert T._receipt(out)["semantic_check"]=={"matched":False}
    assert "reference_expected_stdout" not in T._receipt(out)
    assert "2870" not in json.dumps(calls)
    p.write_text("print(210)")
    updated=(str(p),hashlib.sha256(p.read_bytes()).hexdigest())
    passed=review.apply(updated,receipt("210\n"),"same",ask,lambda:False)
    assert passed["semantic_check"]=={"matched":True} and "error" not in passed
    assert len(calls)==1

def test_no_review_for_truncated_failed_or_changed_source(tmp_path):
    p,key=target(tmp_path)
    r=F.Review()
    def no(*a):pytest.fail("Reference requested without suitable execution evidence")
    for result in ({**receipt("210"),"stdout_complete":False},
                   {**receipt("210"),"returncode":1},
                   {**receipt("210"),"kind":"approval"}):
        assert r.apply(key,result,"task",no,lambda:False)==result
    p.write_text("print(210)")
    result=receipt("210")
    assert r.apply(key,result,"task",no,lambda:False)==result

def test_reference_executes_in_isolation():
    issue=sandbox_runner.probe()
    if issue:pytest.skip(issue)
    source="import pathlib\nassert not pathlib.Path('/home').exists()\nprint(sum(range(1,21)))\n"
    assert F.reference(source,lambda:False)=="210\n"

def test_no_oracle_claim_on_skip_or_bad_reference(tmp_path,monkeypatch):
    _,key=target(tmp_path)
    r=F.Review()
    out=r.apply(key,receipt("whatever"),"ambiguous",lambda *a:choice("","skip"),lambda:False)
    assert out["semantic_review"]=="not_applicable" and "semantic_check" not in out
    r=F.Review()
    monkeypatch.setattr(F,"reference",lambda *a:None)
    out=r.apply(key,receipt("whatever"),"task",lambda *a:choice("print(1)"),lambda:False)
    assert out["semantic_review"]=="unavailable" and "semantic_check" not in out


def test_passing_reference_becomes_stale_when_source_changes(tmp_path,monkeypatch):
    p,key=target(tmp_path,"print(210)")
    r=F.Review()
    monkeypatch.setattr(F,"reference",lambda *a:"210")
    r.apply(key,receipt("210"),"request",lambda *a:choice("print(210)"),lambda:False)
    assert r.unresolved() is None
    p.write_text("print(2870)")
    assert r.unresolved() and "stale" in r.unresolved()


from test_universal_agent import call, final, generate, isolated

@pytest.mark.parametrize("repair",[False,True])
def test_actual_agent_checks_finite_program_with_independent_reference(monkeypatch,tmp_path,isolated,repair):
    from brain import provider as P,universal as U,workspace
    from desktop import access
    access.set_mode("system")
    p=P.Provider("local","http://127.0.0.1:1/v1","fixture",context=32768,llama_cpp=True,native_tools=True)
    monkeypatch.setattr(P.Provider,"count_input_tokens",lambda *a,**k:512)
    monkeypatch.setattr(F,"reference",lambda *a:"210\n")
    goal="Create a new Python program adding the integers from 1 through 20 and run it."
    steps=[
        call("write_file",{"path":"probe.py","content":"print(2870)\n"},"w"),
        call("terminal",{"command":"python3 probe.py"},"t")]
    if repair:
        steps.extend([call("edit_file",{"path":"probe.py","old":"2870","new":"sum(range(1,21))"},"e"),
                      call("terminal",{"command":"python3 probe.py"},"r"),final("Verified.")])
    else:
        steps.extend([final("Done."),final("Done.")])
    answers=iter(steps)
    reviews=[]
    def request(self,messages,schemas,*a,**kw):
        if kw.get("response_schema")==F.SCHEMA:
            reviews.append(messages)
            assert json.loads(messages[-1]["content"])=={"latest_request":goal}
            return choice("print(sum(range(1,21)))")
        return next(answers)
    monkeypatch.setattr(P.Provider,"request",request)
    answer=generate(monkeypatch,tmp_path,p,goal)
    assert len(reviews)==1
    assert U.last_meta()["outcome"]==("completed" if repair else "partial")
    assert U.last_meta()["finite_review"]==("reference_output_matched" if repair else "reference_output_mismatch")
    assert "stale" in answer if not repair else answer=="Verified."


def test_reference_accepts_exact_markdown_wrapper_only():
    assert F.parse(choice("\x60\x60\x60python\nprint(sum(range(1,21)))\n\x60\x60\x60"))=="print(sum(range(1,21)))"
    for invalid in ("\x60\x60\x60bash\nprint(1)\n\x60\x60\x60",
                    "\x60\x60\x60python\nprint(1)\n\x60\x60\x60\nextra",
                    "print("):
        with pytest.raises(ValueError):
            F.parse(choice(invalid))
