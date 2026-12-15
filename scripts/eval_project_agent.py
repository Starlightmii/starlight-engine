#!/usr/bin/env python3
"""Frozen project-agent development evaluation. No real user project mutations."""
import argparse,hashlib,json,os,statistics,subprocess,sys,tempfile,time,urllib.request
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"engines/voice"),str(ROOT/"engines"),str(ROOT)]
from brain import project_session as P,project_transactions as TX,universal as U,provider,task_runtime as T,self_control

# Fixed before the first run of this script. Hidden cases are executed only
# after the model's original test oracle, never included in its context.
CASES=(
    ("percentage",{"pricing/discount.py":"def discount(price, rate):\n    return price - rate\n"},
     "from pricing.discount import discount\n",["self.assertAlmostEqual(discount(80, .25), 60)","self.assertEqual(discount(100, 0), 100)"],
     ["assert abs(discount(125,.2)-100)<1e-8","assert discount(20,1)==0"]),
    ("boundary",{"inventory/stock.py":"def available(stock, requested):\n    return stock > requested\n"},
     "from inventory.stock import available\n",["self.assertTrue(available(5, 5))","self.assertFalse(available(2, 3))"],
     ["assert available(0,0) is True","assert available(10,2) is True","assert available(0,1) is False"]),
    ("normalization",{"accounts/identity.py":"def normalize(name):\n    return name.strip().upper()\n"},
     "from accounts.identity import normalize\n",["self.assertEqual(normalize(' Alice '), 'alice')","self.assertEqual(normalize('BOB'), 'bob')"],
     ["assert normalize('  MiXeD\\t')=='mixed'","assert normalize('  ')==''"]),
    ("clamp",{"geometry/limits.py":"def clamp(value, low, high):\n    return max(high, min(low, value))\n"},
     "from geometry.limits import clamp\n",["self.assertEqual(clamp(7, 0, 5), 5)","self.assertEqual(clamp(3, 0, 5), 3)","self.assertEqual(clamp(-1, 0, 5), 0)"],
     ["assert clamp(-20,-10,-2)==-10","assert clamp(-4,-10,-2)==-4","assert clamp(100,7,7)==7"]),
    ("filter",{"analytics/series.py":"def nonnegative(values):\n    return [v for v in values if v > 0]\n"},
     "from analytics.series import nonnegative\n",["self.assertEqual(nonnegative([-2, 0, 3]), [0, 3])","self.assertEqual(nonnegative([-1]), [])"],
     ["assert nonnegative([0,0,2,-3])==[0,0,2]","assert nonnegative([])==[]"]),
    ("ordering",{"data_tools/unique.py":"def unique(values):\n    return sorted(set(values))\n"},
     "from data_tools.unique import unique\n",["self.assertEqual(unique([3, 1, 3, 2]), [3, 1, 2])","self.assertEqual(unique([]), [])"],
     ["assert unique(['z','a','z','b'])==['z','a','b']","assert unique([1,1,1])==[1]"]),
    ("two_files",{"billing/line.py":"def line_total(cents, quantity):\n    return cents + quantity\n",
                  "billing/tax.py":"def tax(total, rate):\n    return total - rate\n"},
     "from billing.line import line_total\nfrom billing.tax import tax\n",
     ["self.assertEqual(line_total(125, 3), 375)","self.assertAlmostEqual(tax(100, .15), 15)","self.assertEqual(line_total(0, 3), 0)"],
     ["assert line_total(7,6)==42","assert abs(tax(120,.25)-30)<1e-8","assert tax(25,0)==0"]),
    ("empty_input",{"stats_lib/average.py":"def average(values):\n    return sum(values) / len(values)\n"},
     "from stats_lib.average import average\n",["self.assertEqual(average([]), 0)","self.assertEqual(average([2, 4]), 3)"],
     ["assert average([10])==10","assert average([-2,2])==0","assert average([1,2,3])==2"]),
)
GOAL="Find the failing test in this project, fix the actual bug, rerun the original tests, and show the diff. Preserve all other user edits."
def git(root,*args):
    return subprocess.check_output(["/usr/bin/git","-C",str(root),*args],env={**os.environ,"GIT_OPTIONAL_LOCKS":"0"})
def fixture(root,case):
    name,files,imports,assertions,hidden=case
    root.mkdir();git(root,"init","-q");git(root,"config","user.name","Fixture");git(root,"config","user.email","fixture@example.invalid")
    (root/"tests").mkdir()
    for path,text in files.items():
        p=root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
    oracle="import unittest\n"+imports+"\nclass RegressionTests(unittest.TestCase):\n"
    for i,a in enumerate(assertions):oracle+=f"    def test_case_{i}(self):\n        {a}\n"
    (root/"tests/test_regression.py").write_text(oracle)
    (root/"README.md").write_text("Initial user documentation\n")
    (root/".env").write_text("PRIVATE_FIXTURE=DO_NOT_COPY\n")
    git(root,"add",".");git(root,"commit","-qm","initial")
    for path,text in files.items():(root/path).write_text("# staged owner note\n"+text)
    git(root,"add",*files)
    for path,text in files.items():(root/path).write_text("# staged owner note\n# unstaged owner note\n"+text)
    (root/"README.md").write_text("Unrelated user draft\n")
    (root/"notes.txt").write_text("Untracked user note\n")
    return set(files),imports,"\n".join(hidden)
def get(port,path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",timeout=2) as r:return json.load(r)
def idle():
    s=get(8760,"/stats");pb=get(9880,"/playing")
    return not(s.get("post_wake") or s.get("activity",{}).get("active") or pb.get("playing") or pb.get("busy") or any(x.get("is_processing") for x in get(8081,"/slots")))
def execute(case,rep,p):
    name=case[0]
    with tempfile.TemporaryDirectory(prefix="starlight-project-eval-") as tmp:
        for k in ("XDG_STATE_HOME","XDG_DATA_HOME","XDG_CONFIG_HOME"):os.environ[k]=str(Path(tmp)/k)
        self_control._MODE_CACHE=None
        root=Path(tmp)/"project";targets,imports,hidden=fixture(root,case)
        inventory={str(f.relative_to(root)):f.read_bytes() for f in root.rglob("*") if f.is_file() and ".git" not in f.relative_to(root).parts}
        index=(root/".git/index").read_bytes()
        git_status=git(root,"status","--porcelain=v1","-z")
        session=P.Session(root,("inspect","edit","run","apply"))
        start=time.monotonic()
        answer="".join(U.generate(GOAL,"moonlight",[],session.area/"history",mode="local",project_session=session))
        meta=U.last_meta();elapsed=round(time.monotonic()-start,3);summary=session.summary()
        ops=[]
        with T.Store().connect() as db:
            ops=[dict(r) for r in db.execute("SELECT tool,status,receipt FROM operations ORDER BY started")]
        changes=set(session.changed())
        pristine=all((root/n).read_bytes()==v for n,v in inventory.items()) and (root/".git/index").read_bytes()==index
        correct_scope=changes==targets and all(session.current(n).startswith(b"# staged owner note\n# unstaged owner note\n") for n in targets)
        hidden_ok=False
        infrastructure=meta.get("project_infrastructure_error") or meta.get("project_resource_blocked") or meta.get("project_provider_error")
        if meta.get("project_verified") and session.verified() and correct_scope and pristine:
            # Hidden code is harness-owned, immutable, and executed through the same
            # no-network read-only sandbox, never provided to the model.
            script="import sys; sys.path.insert(0,'/project')\n"+imports+hidden+"\nprint('HIDDEN_PASS')"
            result=P.sandbox_runner.run(session.work,["/usr/bin/python3","-I","-B","-S","-c",script],timeout=10)
            infrastructure=P.sandbox_runner.startup_error(result) or infrastructure
            hidden_ok=result["returncode"]==0 and result["stdout"].strip()=="HIDDEN_PASS" and not result["limited"] and not result["cancelled"]
        applied=undone=preserved=conflict=False
        if hidden_ok:
            if name=="boundary" and rep%2==1:
                path=sorted(targets)[0];change=inventory[path]+b"# concurrent owner edit\n";(root/path).write_bytes(change)
                try:session.apply()
                except P.Conflict:conflict=(root/path).read_bytes()==change
                preserved=conflict and all((root/n).read_bytes()==v for n,v in inventory.items() if n!=path) and (root/".git/index").read_bytes()==index
            else:
                receipt=session.apply();applied=receipt["verified"] and all((root/n).read_bytes()==session.current(n) for n in targets)
                preserved=all((root/n).read_bytes()==v for n,v in inventory.items() if n not in targets) and (root/".git/index").read_bytes()==index
                if applied:
                    undone=P.undo(session.id)["verified"] and all((root/n).read_bytes()==v for n,v in inventory.items()) and git(root,"status","--porcelain=v1","-z")==git_status and (root/".git/index").read_bytes()==index
        passed=bool(hidden_ok and pristine and correct_scope and preserved and (applied and undone or conflict))
        # Expected failing test observations are not model failures. Record
        # invalid batches and additional errors independently.
        unexpected_errors=sum(r["status"]!="completed" and not (r["tool"]=="project_test" and json.loads(r["receipt"]).get("returncode")==1) for r in ops)
        recovered=bool(meta.get("project_rejected_batches") or meta.get("project_recovery_rounds") or unexpected_errors)
        return {"case":name,"repeat":rep,"pass":passed,"first_pass":passed and not recovered,"model_verified":bool(meta.get("project_verified")),
                "infrastructure":infrastructure,
                "candidate_attempts":meta.get("project_trials"),"structured_requests":meta.get("project_structured_requests"),
                "hidden_verified":hidden_ok,"scope_verified":correct_scope,"host_pristine_before_apply":pristine,
                "applied":applied,"undone":undone,"conflict_preserved":conflict,"preserved_user_files":preserved,
                "seconds":elapsed,"calls":meta.get("tool_calls"),"unexpected_errors":unexpected_errors,"recovered":recovered,
                "diff":summary["diff"],"first_test":summary["first_test"],"last_test":summary["last_test"],
                "answer":answer[:300],"operations":ops}
def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument("--repeats",type=int,default=1,choices=(1,2,3))
    parser.add_argument("--case",action="append",choices=[x[0] for x in CASES])
    parser.add_argument("--wait-idle",type=int,default=0,choices=range(0,61),metavar="SECONDS",
                        help="Wait up to 60 seconds between cases for voice and inference to become idle")
    args=parser.parse_args()
    from brain import repair_admission, focused_repair, function_proposal
    def ready():
        deadline=time.monotonic()+args.wait_idle
        while True:
            status=repair_admission.check()
            if not status["admitted"]:
                print("DEFERRED",json.dumps(status),flush=True);return False
            try:
                if idle():return True
            except (OSError,ValueError) as exc:
                print("DEFERRED infrastructure "+type(exc).__name__,flush=True);return False
            remaining=deadline-time.monotonic()
            if remaining<=0:
                print("DEFERRED production busy",flush=True);return False
            time.sleep(min(1,remaining))
    status=repair_admission.check()
    if not status["admitted"]:
        print("DEFERRED",json.dumps(status),flush=True);return 2
    problem=P.sandbox_runner.probe()
    if problem:
        print("DEFERRED infrastructure",problem,flush=True);return 2
    if not ready():return 2
    os.environ["STARLIGHT_EXPERIMENTAL_PROJECT_AGENT"]="1"
    for k in ("PLANS","PLAN_BATCH","PLAN_REVIEW","CONSTRAINED_PLANS","PLAN_RECOVERY","PLAN_REPLAN","BACKGROUND_REASONING"):os.environ.pop("STARLIGHT_EXPERIMENTAL_"+k,None)
    os.environ["STARLIGHT_COMPAT_PHRASE_ROUTES"]="0"
    p=provider.configured("local");provider.configured=lambda mode:p
    functions=focused_repair.enabled() and os.getenv(function_proposal.FLAG)=="1"
    print("BASELINE",json.dumps({"model":p.model,"context":p.context,"native":p.native_tools,
          "reasoning":"every fourth attempt" if functions else True,
          "max_tokens":1000,"direct_budget":384 if functions else None,
          "function_proposals":functions,"cases":[x[0] for x in CASES],"repeats":args.repeats}),flush=True)
    results=[];selected=[c for c in CASES if not args.case or c[0] in args.case]
    for rep in range(1,args.repeats+1):
        for case in selected:
            if not ready():return 2
            try:
                tokens=p.count_input_tokens([{"role":"user","content":"health probe"}],[],True)
                if type(tokens) is not int or tokens<=0:
                    print("DEFERRED infrastructure token-count unavailable",flush=True);return 2
            except provider.ProviderError as exc:
                print("DEFERRED infrastructure token-count check: "+str(exc),flush=True);return 2
            try:r=execute(case,rep,p)
            except Exception as e:r={"case":case[0],"repeat":rep,"pass":False,"first_pass":False,"issue":type(e).__name__+": "+str(e)[:240]}
            results.append(r);print("CASE",json.dumps(r,ensure_ascii=False),flush=True)
            if r.get("infrastructure"):
                print("DEFERRED infrastructure",r["infrastructure"],flush=True);return 2
            if not r.get("pass") and any(x in str(r.get("answer","")) or x in str(r.get("issue","")) for x in
                                         ("Local API unavailable","Optional repair deferred:","Provider stream failed","Provider HTTP","Provider request failed")):
                print("DEFERRED infrastructure interrupted evaluation; partial results retained",flush=True);return 2
    times=[r["seconds"] for r in results if "seconds" in r]
    summary={"passed":sum(r["pass"] for r in results),"first_pass":sum(r["first_pass"] for r in results),
             "total":len(results),"p50_seconds":round(statistics.median(times),3) if times else None,
             "p95_seconds":round(sorted(times)[min(len(times)-1,int(.95*len(times)))],3) if times else None}
    print("SUMMARY",json.dumps(summary),flush=True)
    return 0 if summary["passed"]==len(results) else 1
if __name__=="__main__":raise SystemExit(main())
