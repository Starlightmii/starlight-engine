#!/usr/bin/env python3
"""Run the benign 1,000-case Voice API acceptance catalog one case at a time."""
from __future__ import annotations

import argparse
import collections
from dataclasses import asdict, replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import stat
import tempfile
import time
from urllib.parse import urlsplit

from starlight_1000_cases import CASES

VERSION = 1
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / "reports/starlight-voice-api-1000-20261212.json"
DEFAULT_BASE = "http://127.0.0.1:8081/v1"
DEFAULT_MODEL = "moonlight-minicpm5-2b"
STATIC_FILES = (
    "scripts/starlight_voice_1000.py", "scripts/starlight_1000_cases.py",
    "scripts/eval_agent_workflows.py", "engines/voice/brain/universal.py",
    "engines/voice/brain/workspace.py", "engines/voice/brain/workspace_output.py",
    "engines/voice/brain/provider.py", "engines/voice/voice_loop.py", "engines/voice/main.py",
)
SANDBOX_MARKER = "STELLAR_ISOLATION_CONFIRMED"
_STOP = False


def digest(value):
    return hashlib.sha256(value).hexdigest()


def manifest(base, model, budget, retries):
    files = {name: digest((ROOT / name).read_bytes()) for name in STATIC_FILES}
    contents = json.dumps([asdict(case) for case in CASES], sort_keys=True, ensure_ascii=False).encode()
    return {
        "version": VERSION, "total": len(CASES), "suite_sha256": digest(contents),
        "source_sha256": files, "transport": "voice_api_isolated_loopback",
        "provider": base, "model": model, "case_budget_seconds": budget, "retry_limit": retries,
    }


def atomic_write_json(path, data):
    fd, tmp = tempfile.mkstemp(prefix="."+path.name+".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def open_regular(path):
    fd = os.open(path,os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,0o600)
    data = os.fstat(fd)
    if not stat.S_ISREG(data.st_mode) or data.st_nlink != 1 or data.st_uid != os.getuid():
        os.close(fd)
        raise RuntimeError("Journal/lock must be an owner-owned regular file")
    return os.fdopen(fd,"r+b",buffering=0)


class Ledger:
    def __init__(self, file, spec):
        self.file=file
        self.rows = collections.defaultdict(dict)
        self.pending = set()
        self.spec = spec
        file.seek(0)
        raw=file.read()
        if raw and not raw.endswith(b"\n"):
            # A torn tail is not a complete event. No other data is removed.
            raw=raw[:raw.rfind(b"\n")+1]
            file.seek(len(raw))
            file.truncate()
            os.fsync(file.fileno())
        lines=raw.splitlines()
        if not lines:
            self.write({"kind":"manifest","spec":spec})
        else:
            if json.loads(lines[0]) != {"kind":"manifest","spec":spec}:
                raise RuntimeError("Catalog, options or source changed; keep this report and start a new report path")
            valid_ids={case.key for case in CASES}
            for row in lines[1:]:
                line=json.loads(row)
                key,n=line.get("case"),line.get("attempt")
                if key not in valid_ids or type(n) is not int or not 0 <= n <= spec["retry_limit"]:
                    raise RuntimeError("Unexpected case or attempt in the existing journal")
                pair=(key,n)
                if line.get("kind")=="start" and pair not in self.pending and n not in self.rows[key] and len(self.rows[key])==n:
                    self.pending.add(pair)
                elif line.get("kind")=="result" and pair in self.pending and isinstance(line.get("result"),dict):
                    self.pending.remove(pair)
                    self.rows[key][n]=line["result"]
                else:
                    raise RuntimeError("Invalid event sequence in the existing journal")
        for key,n in sorted(self.pending):
            # Starting a request that was interrupted consumes that attempt.
            # A subsequent safe retry starts from a genuinely fresh workspace.
            self.finish(key,n,{"case":key,"passed":False,"seconds":0,"error":"Interrupted before a result was recorded","interrupted":True})

    def write(self, row):
        data=json.dumps(row,ensure_ascii=False,separators=(",",":")).encode()+b"\n"
        self.file.seek(0,os.SEEK_END)
        if self.file.write(data) != len(data):
            raise RuntimeError("Short journal write")
        os.fsync(self.file.fileno())

    def start(self,key,n):
        if len(self.rows[key])!=n or (key,n) in self.pending:
            raise RuntimeError("Attempt accounting mismatch")
        self.write({"kind":"start","case":key,"attempt":n,"unix_ts":time.time()})
        self.pending.add((key,n))

    def finish(self,key,n,result):
        if (key,n) not in self.pending:
            raise RuntimeError("No such pending attempt")
        result=dict(result)
        self.write({"kind":"result","case":key,"attempt":n,"result":result,"unix_ts":time.time()})
        self.pending.remove((key,n))
        self.rows[key][n]=result

    def result(self, key, n):
        return self.rows.get(key,{}).get(n)

    def done(self, key):
        r=self.rows.get(key,{})
        return bool(r and (any(x.get("passed") for x in r.values()) or len(r)>self.spec["retry_limit"]))

    def report(self):
        outcomes=[]
        by_family={}
        transport_errors=0
        for c in CASES:
            summary=by_family.setdefault(c.family,{"category":c.category,"total":0,"completed":0,"first_pass":0,"recovered":0,"passed":0})
            summary["total"]+=1
            rows=self.rows.get(c.key,{})
            if not rows:
                continue
            first=bool(rows[0].get("passed"))
            passed=any(x.get("passed") for x in rows.values())
            recovered=passed and not first
            done=self.done(c.key)
            summary["completed"]+=done
            summary["first_pass"]+=first
            summary["recovered"]+=recovered
            summary["passed"]+=passed
            transport_errors+=sum(bool(x.get("transport_error")) for x in rows.values())
            outcomes.append({"case":c.key,"family":c.family,"attempts":len(rows),
                             "first_pass":first,"recovered":recovered,"passed":passed,"complete":done,
                             "seconds":round(sum(x.get("seconds",0) for x in rows.values()),2)})
        completed=sum(c["complete"] for c in outcomes)
        return {"manifest":self.spec,"total":len(CASES),"families":40,
                "started":len(outcomes),"completed":completed,"complete":completed==len(CASES),
                "first_pass":sum(c["first_pass"] for c in outcomes),
                "recovered":sum(c["recovered"] for c in outcomes),
                "passed":sum(c["passed"] for c in outcomes),
                "attempts":sum(c["attempts"] for c in outcomes),"transport_errors":transport_errors,
                "by_family":by_family,"cases":outcomes,"updated_unix":time.time()}


def isolation_probe():
    from unittest.mock import patch
    from brain import workspace as w
    if not Path("/usr/bin/bwrap").is_file():
        raise RuntimeError("Bubblewrap is required. No fallback is allowed.")
    with tempfile.TemporaryDirectory(prefix="starlight-preflight-") as t:
        base=Path(t)
        outer=base/"host-only"
        outer.write_text("temporary host marker")
        host_net=os.readlink("/proc/self/ns/net")
        host_pid=os.readlink("/proc/self/ns/pid")
        steps=[
            "test \"$PWD\" = /workspace",
            f"test ! -e {shlex.quote(str(outer))}",
            f"test \"$(readlink /proc/self/ns/net)\" != {shlex.quote(host_net)}",
            f"test \"$(readlink /proc/self/ns/pid)\" != {shlex.quote(host_pid)}",
            "test ! -e /home/starlight",
            "command -v python3 >/dev/null", "command -v node >/dev/null",
            f"printf '%s' {SANDBOX_MARKER}",
        ]
        with patch.dict(os.environ,{"XDG_DATA_HOME":str(base/"data")}):
            result=w.shell(" && ".join(steps),timeout=8)
        if (result.get("returncode")!=0 or result.get("output","").strip()!=SANDBOX_MARKER
                or result.get("limited") or result.get("cancelled")
                or result.get("cwd")!="/workspace"
                or result.get("sandbox")!="workspace-write, no network"):
            raise RuntimeError("Bubblewrap preflight failed; no model-generated program was run")


def feedback(first):
    if first.get("interrupted") or first.get("transport_error"):
        detail="The prior call did not complete; start from the unchanged inputs."
    elif any(c.get("returncode") not in (0,None) for c in first.get("independent_checks",[])):
        detail="An independent program check did not exit successfully. Inspect the relevant artifact, repair it and rerun the requested verification."
    elif not first.get("artifact_ok",True):
        detail="The independent artifact check did not match the requested structure or exact output. Verify spacing, ordering and preserved input before reporting success."
    elif not first.get("expected_ok",True):
        detail="The prior response or executed output did not exactly match the requested form. Follow the precise formatting and reply instructions."
    else:
        detail="Completion was not independently verified. Use the requested workspace tools, and run only the originally requested safe verification."
    return "\n\nRetest note: "+detail+" The original requirements and inputs above are unchanged."


def call_case(case, base, model, budget, previous=None):
    import eval_agent_workflows as runner
    if previous is not None:
        case=replace(case,prompt=case.prompt+feedback(previous))
    if case.checks:
        runner.VALIDATORS[case.key]=case.checks
    result=runner.run_case(case.legacy(),base,model,False,budget,True,
                           preserve_seeds=case.preserve,strict_reply=case.strict_reply)
    # Distinguish endpoint availability failures from ordinary wrong answers.
    error=result.get("error") or ""
    result["transport_error"]=bool(error and any(k in error.lower() for k in
        ("provider", "timeout", "connection", "voice api 500", "urlerror", "stream transport")))
    return result


def requested_stop(_sig,_stack):
    global _STOP
    _STOP=True


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path,default=DEFAULT_REPORT)
    parser.add_argument("--base",default=DEFAULT_BASE)
    parser.add_argument("--model",default=DEFAULT_MODEL)
    parser.add_argument("--budget",type=int,default=24)
    parser.add_argument("--retry",type=int,choices=(0,1),default=1)
    parser.add_argument("--limit",type=int,help="Maximum new distinct cases for this invocation")
    parser.add_argument("--probe-only",action="store_true",help="Test sandbox before starting any cases")
    parser.add_argument("--describe",action="store_true",help="Print deterministic catalog totals, no tests")
    args=parser.parse_args(argv)
    p=urlsplit(args.base)
    if (p.scheme!="http" or p.hostname not in {"127.0.0.1","::1","localhost"}
        or p.username or p.password or p.fragment or p.query or not 20<=args.budget<=90
        or (args.limit is not None and not 1<=args.limit<=len(CASES))):
        parser.error("Use the existing loopback provider, a 20–90s budget, and optionally limit 1–1000")
    if args.describe:
        print(json.dumps({"total":len(CASES),"task_families":40,
                          "categories":collections.Counter(c.category for c in CASES)}))
        return 0
    # Bring in the existing tested engine and per-case workspace glue, not a
    # second host command executor. All generated execution stays in w.shell.
    import eval_agent_workflows
    isolation_probe()
    print("Bubblewrap preflight passed: separate PID/net namespaces, no host marker, Python and Node present.",flush=True)
    if args.probe_only:
        return 0
    path=args.report
    report_root=(ROOT/"reports").resolve()
    if path.suffix!=".json" or path.parent.resolve()!=report_root:
        parser.error("Choose a .json report directly under this project's reports directory")
    paths=(path.with_suffix(".journal.jsonl"),path.with_suffix(".lock"))
    spec=manifest(args.base.rstrip("/"),args.model,args.budget,args.retry)
    signal.signal(signal.SIGINT,requested_stop)
    signal.signal(signal.SIGTERM,requested_stop)
    with open_regular(paths[1]) as lock, open_regular(paths[0]) as journal:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another process is already running this report.")
        state=Ledger(journal,spec)
        atomic_write_json(path,state.report())
        count=0
        outage=0
        for case in CASES:
            if _STOP or (args.limit is not None and count>=args.limit):
                break
            if state.done(case.key):
                continue
            count+=1
            first=state.result(case.key,0)
            while not state.done(case.key) and not _STOP:
                n=0 if first is None else 1
                state.start(case.key,n)
                try:
                    r=call_case(case,spec["provider"],args.model,args.budget,first)
                except (ValueError,RuntimeError,OSError) as exc:
                    r={"case":case.key,"passed":False,"seconds":0,
                       "error":f"{type(exc).__name__}: {str(exc)[:220]}","transport_error":True}
                state.finish(case.key,n,r)
                progress=state.report()
                atomic_write_json(path,progress)
                outage=outage+1 if r.get("transport_error") else 0
                print(json.dumps({"case":case.key,"attempt":n,"passed":bool(r.get("passed")),
                                  "completed":progress["completed"],"first_pass":progress["first_pass"],
                                  "recovered":progress["recovered"],"passed_total":progress["passed"],
                                  "error":r.get("error")},ensure_ascii=False),flush=True)
                if outage>=2:
                    print("Two consecutive transport errors: paused. The journal can resume after the provider is healthy.",flush=True)
                    return 3
                if first is None:
                    first=r
        progress=state.report()
        atomic_write_json(path,progress)
        print(json.dumps({k:progress[k] for k in ("total","completed","first_pass","recovered","passed","attempts","complete")}),flush=True)
        return 0


if __name__=="__main__":
    raise SystemExit(main())

