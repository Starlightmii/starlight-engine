"""Unprivileged synthetic single-file previews. No access to an owner's desktop."""
import json
from pathlib import Path
import time

import pytest

from brain import program_preview as preview, sandbox_runner, task_runtime, universal as U
from desktop import access, host_files
from test_universal_agent import Fake, call, final, generate, isolated


def colored(r, label):
    return f"\033[1;38;2;{r};10;15m{label}\033[0m".encode()


def test_frame_integrity_with_split_utf8_and_split_ansi():
    samples=[]
    for t,i in ((.1,0),(.7,1),(2.1,2)):
        data=colored(22+i, "界"+str(i))
        samples.extend([(t,data[:7]),(t+.002,data[7:21]),(t+.007,data[21:])])
    f=preview._facts(samples,2.7,True)
    assert f["output_samples"]==3 and f["distinct_rgb"]==3
    assert all(f["checks"].values())
    assert [s["text"] for s in f["samples"]]==["界0","界1","界2"]


@pytest.mark.parametrize("bad",[
    lambda n:colored(n,""),
    lambda n:colored(300+n,"invalid"),
    lambda n:colored(5,"a")+colored(6,"b"),
    lambda n:f"\\033[38;2;{n};5;8mplain".encode(),
    lambda n:f"\033[3{n}mPalette".encode(),
    lambda n:b"\033]0;"+colored(n,"hidden")+b"\x07",
    lambda n:f"\033[38;2;{n};1;2m\033[0mplain".encode()
])
def test_no_false_color_change(bad):
    f=preview._facts([(.01,bad(1)),(.7,bad(2)),(2,bad(3))],2.7,True)
    assert not f["checks"]["rgb_changes"]


def test_burst_and_finished_program_do_not_prove_continuous():
    f=preview._facts([(.1, colored(1,"a")),(.105,colored(2,"b"))],2.75,False)
    assert not any(f["checks"].values())


@pytest.fixture
def sandbox():
    issue=sandbox_runner.probe()
    if issue:pytest.skip(issue)


def test_real_preview_only_copies_entrypoint_and_exercises_normal_path(tmp_path, sandbox):
    script=tmp_path/"hello world.py"
    (tmp_path/"other.txt").write_text("private")
    script.write_text(r"""import os, pathlib, sys, time
assert sys.stdout.isatty() and len(sys.argv)==1
assert os.environ['HOME']=='/tmp' and not pathlib.Path('/home').exists()
assert not pathlib.Path('other.txt').exists()
assert not any(name in os.environ for name in ['DISPLAY','WAYLAND_DISPLAY','DBUS_SESSION_BUS_ADDRESS'])
assert not any(p.name!='lo' for p in pathlib.Path('/sys/class/net').glob('*'))
try: pathlib.Path('cannot').write_text('test')
except OSError: pass
else: raise AssertionError()
n=0
while True:
    print(f'\033[1;38;2;{n};22;4mvalue {n}\033[m', flush=True)
    time.sleep(.12)
    n+=1
""")
    r=preview.preview(str(script),preview.CHECKS,cancelled=lambda:False)
    assert r["verified"] and r["samples"][0]["text"]=="value 0"
    assert r["distinct_rgb"]>=3 and not r["running"]
    assert r["observed_ms"]>=2500 and r["checks"]["continuous"]
    assert not (tmp_path/"cannot").exists()
    durable=task_runtime._receipt(r)
    assert durable["checks"]==dict.fromkeys(preview.CHECKS,True)
    assert "samples" not in durable and "value 0" not in json.dumps(durable)


def test_actual_exit_and_limit_and_cancel(tmp_path,sandbox):
    path=tmp_path/"exit.sh"
    path.write_text("echo problem >&2; exit 3")
    assert preview.preview(str(path),["continuous"],cancelled=lambda:False)["returncode"]==3
    path.write_text("yes")
    result=preview.preview(str(path),["updates"],cancelled=lambda:False)
    assert "exceeded" in result["error"] and not result["verified"]
    path.write_text("sleep 999")
    start=time.monotonic()
    result=preview.preview(str(path),["continuous"],cancelled=lambda:time.monotonic()-start>.2)
    assert result["cancelled"] and time.monotonic()-start<2


def test_bound_to_current_hash_and_strongest_checks(monkeypatch,tmp_path):
    script=tmp_path/"hello.py"
    script.write_text("original")
    book=preview.PreviewBook()
    colors=[(.1,colored(1,"start")),(.85,colored(1,"again"))]
    monkeypatch.setattr(preview,"_observe",lambda *a:preview._facts(colors,2.7,True))
    observe=lambda checks:book.observe(str(script),checks,lambda:False)
    assert "color_diagnostic" in observe(["rgb_changes"])
    assert not observe(["updates"])["verified"] and book.unresolved()
    colors.append((1.2,colored(18,"changed")))
    assert observe(["updates"])["verified"] and not book.unresolved()
    script.write_text("modified")
    assert book.unresolved()
    script.unlink()
    assert book.unresolved()


def test_concurrent_edit_rejects_preview(monkeypatch,tmp_path):
    target=tmp_path/"changing.py"
    target.write_text("first")
    def mutate(*args):
        target.write_text("after")
        return preview._facts([],2.8,True)
    monkeypatch.setattr(preview,"_observe",mutate)
    result=preview.preview(str(target),["continuous"],cancelled=lambda:False)
    assert not result["verified"] and result["verification_state"]=="inconclusive"


def process(ident):
    return call("process",{"action":"preview","path":"app.py","checks":["continuous","rgb_changes"]},ident)


def test_repair_uses_fresh_source_and_can_finish(monkeypatch,tmp_path,isolated):
    access.set_mode("system")
    observed=[]
    def inspect(work,name,cancel):
        observed.append((Path(work)/name).read_text())
        return preview._facts([(.03,colored(5,"a")),(.9,colored(len(observed)+4,"b"))],2.7,True)
    monkeypatch.setattr(preview,"_observe",inspect)
    model=Fake(call("write_file",{"path":"app.py","content":"first"},"w"),process("p1"),
               call("read_file",{"path":"app.py"},"r"),
               call("edit_file",{"path":"app.py","old":"first","new":"fixed"},"e"),
               process("p2"),final("Checked the saved program."))
    assert generate(monkeypatch,tmp_path,model)=="Checked the saved program."
    assert observed==["first","fixed"]
    assert U.last_meta()["outcome"]=="completed"


def test_failed_preview_cannot_be_waived_by_prose(monkeypatch,tmp_path,isolated):
    access.set_mode("system")
    monkeypatch.setattr(preview,"_observe",lambda *a:preview._facts([],2.8,True))
    model=Fake(call("write_file",{"path":"app.py","content":"first"},"w"),process("p1"),
               final("Perfect"),final("Done"))
    answer=generate(monkeypatch,tmp_path,model)
    assert "checks" in answer and U.last_meta()["outcome"]=="partial"


def test_preview_requires_full_owner_and_task(monkeypatch,tmp_path,isolated):
    monkeypatch.setattr(preview,"preview",lambda *a,**k:pytest.fail("No program may start"))
    access.set_mode("system")
    args={"action":"preview","path":"app.py","checks":["continuous"]}
    result=U.execute("process",args,tmp_path/"history","moonlight")
    assert result.get("execution_started") is False
    access.set_mode("ask")
    model=Fake(process("p1"),final("Denied"))
    generate(monkeypatch,tmp_path,model)
    assert U.last_meta()["outcome"]!="completed"
    with pytest.raises(ValueError):
        U.validate("process",{**args,"checks":["unknown"]})


@pytest.mark.parametrize("readings,expected,verdict",[
    (["value 0","value 1","value 2"], (0,1), (True,True)),
    (["00:00:00","00:00:01","00:00:02"], (0,1), (True,True)),
    (["0.0","1.25","2.50"],(0,1),(True,True)),
    (["1","14","27"],(0,1),(False,False)),
    (["10","8","5"],(10,-2),(True,True)),
    (["0 1","1 2","2 3"],(0,1),(False,False)),
    (["0","0","0"],(0,1),(True,False)),
    (["0","2","1"],(0,1),(True,False)),
    (["label","label","label"],(0,1),(False,False))
])
def test_numeric_contract_uses_observed_times(readings,expected,verdict):
    samples=[{"ms":stamp,"text":value} for stamp,value in zip([100,1350,2600],readings)]
    result=preview._numeric(samples,dict(zip(preview.NUMERIC,expected)))
    assert result==dict(zip(preview.NUMERIC,verdict))


def test_numeric_assertions_are_sticky_and_durable_without_output(monkeypatch,tmp_path):
    path=tmp_path/"app.py"
    path.write_text("x")
    book=preview.PreviewBook()
    frames=[(.1,b"1"),(1.4,b"14"),(2.6,b"27")]
    monkeypatch.setattr(preview,"_observe",lambda *a:preview._facts(frames,2.7,True))
    check=lambda expected:book.observe(str(path),["updates"],lambda:False,expected)
    failed=check({"initial_value":0,"rate_per_second":1})
    assert not failed["verified"] and "numeric_diagnostic" in failed
    assert not check({"initial_value":1})["verified"] and book.unresolved()
    assert not check({})["verified"]
    frames[:]=[(.1,b"0"),(1.4,b"1"),(2.6,b"2")]
    good=check({})
    assert good["verified"] and not book.unresolved()
    assert task_runtime._receipt(good)["checks"]["initial_value"] is True
    assert "samples" not in task_runtime._receipt(good)


def test_planner_can_only_strengthen_observable_properties():
    from brain import program_contract as review
    request="Display an animated reading from zero, increasing once a second."
    fields={"initial_value":0,"rate_per_second":1,"frame_interval_ms":None,"delivery":"file_and_test_only","output":"elapsed_seconds","rgb_changes":True}
    choice=final(json.dumps(fields))
    plan=review.parse(choice,request)
    assert plan=={"initial_value":0,"rate_per_second":1,"checks":list(preview.CHECKS),"delivery":"file_and_test_only"}
    assert "initial_value" not in review.parse(choice,"A clock showing the time of day")
    assert review.parse(final(json.dumps({**fields,"output":"finite_or_unknown"})),request) is None
    for bad in ({**fields,"output":"run"}, {**fields,"command":"x"}, {**fields,"initial_value":True}):
        with pytest.raises(ValueError):review.parse(final(json.dumps(bad)),request)
    with pytest.raises(ValueError):review.parse(process("p"),request)
    with pytest.raises(ValueError):review.messages("x"*5000)


def test_repair_round_is_bound_to_this_tasks_new_version(tmp_path):
    from brain import program_contract as review
    path=str(tmp_path/"app.py")
    receipt=host_files.write(path,"original")
    failed={"kind":"preview","error":"failed","sha256":receipt["sha256"],"path":path,"required":["continuous"]}
    versions={path:receipt["sha256"]}
    repair=review.Repair.from_failure(versions,failed)
    assert repair and not review.Repair.from_failure({},failed)
    assert not review.Repair.from_failure(versions,{**failed,"verification_state":"inconclusive"})
    write=("id","write_file",{"path":path,"content":"modified"})
    assert repair.accepts([write]) and not repair.accepts([write,write])
    for args in ({"path":path,"content":"original"},{"path":path+".bak","content":"new"},
                 {"path":path,"content":"new","extra":True}):
        assert not repair.accepts([("id","write_file",args)])
    assert not repair.accepts([("id","terminal",{"command":"wrong"})])
    Path(path).write_text("other writer")
    assert not review.Repair.from_failure(versions,failed)
    with pytest.raises(host_files.FileConflict):
        host_files.write(path,"modified",repair.digest)
    assert Path(path).read_text()=="other writer"


def test_candidate_must_pass_before_commit_and_match_bytes(tmp_path,monkeypatch):
    from brain import program_contract as review
    path=str(tmp_path/"new.py")
    receipt=host_files.write(path,"original")
    book=preview.PreviewBook()
    def run(work,name,cancel):
        content=(Path(work)/name).read_text()
        return preview._facts([(.1,colored(1,"value")),(2,colored(2 if content=="fixed" else 1,"value"))],2.7,True)
    monkeypatch.setattr(preview,"_observe",run)
    result=book.observe(path,["rgb_changes"],lambda:False)
    repair=review.Repair.from_failure({path:receipt["sha256"]},result)
    failed=repair.test("another mistake",lambda:False)
    assert not failed["verified"] and Path(path).read_text()=="original"
    assert not book.accept_tested(receipt,failed)
    success=repair.test("fixed",lambda:False)
    assert success["verified"] and not book.accept_tested(receipt,success)
    assert book.unresolved()
    written=host_files.write(path,"fixed",repair.digest)
    assert book.accept_tested(written,success) and not book.unresolved()
    assert repair.test("cancelled",lambda:True)["cancelled"]


def test_review_rate_without_explicit_start_and_decimal_interval():
    from brain import program_contract as review
    fields={"initial_value":None,"rate_per_second":2,"frame_interval_ms":200,
            "delivery":"file_and_test_only","output":"numeric_series","rgb_changes":False}
    choice=final(json.dumps(fields))
    plan=review.parse(choice,"Display a number increasing by two per second; redraw every 0.2 seconds.")
    assert plan["rate_per_second"]==2 and plan["frame_interval_ms"]==200
    assert "initial_value" not in plan and "text_changes" in plan["checks"]
    unclear=review.parse(choice,"Show 2 labels for 0.2 seconds.")
    assert "rate_per_second" not in unclear and "frame_interval_ms" not in unclear
    down=final(json.dumps({**fields,"rate_per_second":-2}))
    assert review.parse(down,"Count down by two per second.")["rate_per_second"]==-2
