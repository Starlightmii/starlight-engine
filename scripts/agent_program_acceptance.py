"""Opt-in, one-case native agent evaluation. No launches or host command dispatch.

Run with the voice interpreter. All user-level operations are redirected to a
fresh directory. Commands and independent checks run inside Bubblewrap against
a read-only copy. The model cannot select or modify the external oracle.
"""
import argparse
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import urllib.request
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engines/voice"), str(ROOT / "engines"), str(ROOT), str(ROOT / "scripts")]
from brain import (program_contract, program_preview, provider, provider_settings, repair_admission,
                   sandbox_runner, universal, workspace)
from desktop import access
import agent_model_trial

# Keep the first failure even if an evaluation takes more than 20 rounds.
# The live service and its observation buffer are unaffected.

CASES = {
    "animated": ("Make a new Python timer. Start it from zero, count up indefinitely, "
                 "make it glow and change colour. Test the normal program. Don't launch a desktop window.", None),
    "numbers": ("Write and test a Python program that prints the squares of the first five positive integers, separated by spaces.", "1 4 9 16 25"),
    "words": ("Create and test a Python script that sorts the unique words from 'pear fig pear lime' then prints them joined with commas.", "fig,lime,pear"),
    "fibonacci": ("Make and verify a Python script that prints the first eight Fibonacci numbers starting at 0, separated by spaces.", "0 1 1 2 3 5 8 13"),
    "clock": ("Write and check a new Python terminal clock showing local HH:MM:SS continuously. No visible launch.", None),
    "colors": ("Make and test an animated Python terminal banner showing the word Aurora in changing RGB colors every 100ms indefinitely. No visible launch.", None),
    "json": ("Create and test a Python program printing JSON for an object with one key, numbers, containing the list of integers 1 through 5.", {"numbers":[1,2,3,4,5]}),
    "unicode": ("Write and run a Python script that prints the text नमस्ते and nothing else.", "नमस्ते"),
    "primes": ("Build a Python program that prints the prime numbers less than 20 separated by spaces. Verify the output.", "2 3 5 7 11 13 17 19"),
    "matrix": ("Create and test a Python script printing a 3 by 3 identity matrix as 3 lines, space-separated integers.", "1 0 0\n0 1 0\n0 0 1"),
}


def endpoint(path):
    with urllib.request.urlopen("http://127.0.0.1:8760/"+path, timeout=4) as response:
        return json.load(response)


def isolated_dispatch(root, original, events):
    def guarded(name, args, *pos, **kwargs):
        def confined(value):
            target=(root/Path(value).expanduser()).resolve()
            if not target.is_relative_to(root):
                raise ValueError("Acceptance runs are confined to the temporary project.")
            return target
        if not isinstance(args,dict):
            raise ValueError("Malformed test tool call.")
        if name in ("write_file","edit_file","read_file","list_files"):
            confined(args.get("path", "."))
        elif name=="terminal" and isinstance(args.get("command"), str):
            cwd=confined(args.get("cwd","."))
            command=args["command"].replace(str(root),"/project")
            r=sandbox_runner.run(root,["/usr/bin/bash","--noprofile","--norc","-c",command],
                                 cwd=str(cwd.relative_to(root)),timeout=5)
            events.append({"tool":name,"exit":r["returncode"],"limited":r["limited"],"stderr_bytes":len(r["stderr"].encode()),"stdout_bytes":len(r["stdout"].encode())})
            return {**r,"output":r["stdout"],"environment":"isolated","cwd":str(cwd)}
        elif name=="process" and args.get("action")=="preview":
            confined(args.get("path","."))
        else:
            events.append({"tool":name,"blocked":True})
            return {"error":"The acceptance sandbox permits files, process preview and finite terminal checks only.",
                    "execution_started":False}
        r=original(name,args,*pos,**kwargs)
        events.append({"tool":name,"verified":r.get("verified"),"checks":r.get("checks"),
                       "code":r.get("error_code")})
        return r
    return guarded


def oracle(case, path):
    expected=CASES[case][1]
    if expected is not None:
        r=sandbox_runner.run(path.parent,["/usr/bin/python3","-I","-B", "/project/"+path.name],timeout=4)
        value=r["stdout"].strip()
        if case=="json":
            try: value=json.loads(value)
            except ValueError: value=None
        return {"passed":r["returncode"]==0 and not r["limited"] and value==expected,
                "exit":r["returncode"],"limited":r["limited"]}
    checks=["continuous","updates"]
    if case!="clock":checks.append("rgb_changes")
    if case!="colors":checks.append("text_changes")
    r=program_preview.preview(str(path),checks,cancelled=lambda:False)
    readings=r.get("samples",[])
    result={k:r[k] for k in ("distinct_rgb","observed_ms","output_samples","checks") if k in r}
    correct=r.get("verified") is True
    if case=="colors":
        correct=correct and all("Aurora" in row["text"] for row in readings)
    else:
        values=[]
        for row in readings:
            text=row["text"]
            match=re.search(r"(?<!\d)(\d{1,3}):(\d\d):(\d\d)(?!\d)",text)
            if match:
                h,m,s=map(int,match.groups())
                values.append(h*3600+m*60+s)
            elif case=="animated" and (match:=re.search(r"(?<![\d.])\d+(?:\.\d+)?",text)):
                values.append(float(match[0]))
        correct=correct and len(values)==len(readings)>=3
        if case=="animated":
            correct=correct and values[0]<.25 and 2<=values[-1]<3.25 and all(
                0<=row["ms"]/1000-v+.15<=1.3 for row,v in zip(readings,values))
            result["elapsed_values"]=values
        else:
            correct=correct and (values[-1]-values[0])%86400 in (2,3)
    result["passed"]=bool(correct)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case",required=True,choices=CASES)
    parser.add_argument("--run",action="store_true",help="Authorize one synthetic inference task on the configured route")
    parser.add_argument("--local",action="store_true",help="Use only the configured local endpoint in this isolated evaluation")
    parser.add_argument("--candidate",choices=agent_model_trial.CANDIDATES,help="Use a temporary CPU-only server with pre-installed weights")
    parser.add_argument("--save",type=Path,help="Create a NEW destination only for a passing artifact")
    parser.add_argument("--inspect-source",type=Path,help="Private NEW copy even on failure for manual review. Never executes it outside the sandbox.")
    args=parser.parse_args()
    if not args.run:parser.error("Live inference is opt-in. Use --run for one case.")
    for dest in (args.save,args.inspect_source):
        if dest and dest.exists():parser.error("Destination exists")
    state=endpoint("providers")
    stats=endpoint("stats")
    if (state["running_tasks"] or stats.get("post_wake") or stats.get("barge_in",{}).get("is_playing")
            or not repair_admission.check()["admitted"] or sandbox_runner.probe()):
        raise SystemExit("Deferred because of active work, memory pressure or sandbox readiness.")
    if args.candidate:
        with agent_model_trial.trial(args.candidate) as candidate:
            return evaluate(args,{"local":candidate},"local",endpoint("config"))
    mode="local" if args.local else state["mode"]
    config=endpoint("config")
    routes={}
    for key in (["local"] if mode=="local" else ["omni","local"] if mode=="both" else ["omni"]):
        route=provider.configured(key)
        expected=state["providers"][route.name]
        if route.base!=expected["base_url"] or route.model!=expected["model"]:
            raise SystemExit("Live provider configuration does not match.")
        routes[key]=route
    return evaluate(args,routes,mode,config)


def evaluate(args,routes,mode,config):
    provider_settings._OBSERVATIONS = deque(maxlen=100)
    events=[]
    real_test=program_contract.Repair.test
    def observe_test(self,content,cancelled):
        if args.inspect_source:
            trial=1+sum(e.get("tool")=="candidate_preview" for e in events)
            dest=args.inspect_source.with_name(args.inspect_source.name+f".trial-{trial}")
            fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,"wb") as f:f.write(content.encode("utf-8"))
        result=real_test(self,content,cancelled)
        events.append({"tool":"candidate_preview","verified":result.get("verified",False),
                       "checks":result.get("checks"),"bytes":len(content.encode("utf-8"))})
        return result
    before=time.monotonic()
    with tempfile.TemporaryDirectory(prefix="starlight-acceptance-") as tmp, patch.dict(os.environ,
            {key:tmp for key in ("XDG_STATE_HOME","XDG_CONFIG_HOME","XDG_DATA_HOME","HOME")}):
        access.set_mode("system")
        root=workspace.root()
        with patch.object(program_contract.Repair,"test",observe_test), \
                patch.object(provider,"configured",side_effect=routes.__getitem__), \
                patch.object(universal,"execute",side_effect=isolated_dispatch(root,universal.execute,events)), \
                universal.progress_context(cancelled=lambda:time.monotonic()-before>135):
            try:
                list(universal.generate(CASES[args.case][0],"zero_two",[],Path(tmp)/"history",
                        mode=mode,reasoning=config["llm_reasoning"],stream_transport=config["llm_stream"]))
            except (provider.ProviderError,OSError) as exc:
                events.append({"provider_error":provider_settings._safe_error(exc)["code"]})
        meta=universal.last_meta()
        paths=list(root.glob("*.py"))
        result=oracle(args.case,paths[0]) if len(paths)==1 else {"passed":False,"sources":len(paths)}
        passed=result["passed"] and meta.get("outcome")=="completed"
        for dest in (args.save if passed else None,args.inspect_source):
            if dest and len(paths)==1:
                fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,"wb") as f:f.write(paths[0].read_bytes())
        record={"case":args.case,"deployment":"cpu_trial" if args.candidate else "configured_provider","elapsed_s":round(time.monotonic()-before,2),"agent":{
            k:meta[k] for k in ("model","provider","outcome","tool_calls","tool_errors","reused_results","provider_handoff","preview_review","focused_repairs") if k in meta},
            "operations":events,"oracle":result,"passed":passed,
            "model_calls":[{"error_code":row.get("error",{}).get("code"),"http_status":row.get("error",{}).get("http_status"),**{k:row[k] for k in ("provider","requested_model","reported_model","ok","elapsed_ms","first_delta_ms","transport","request_bytes","finish_reason","tool_count","response_bytes","last_delta_ms","stream_events","deadline_phase","reasoning_effort","first_tool_delta_ms","first_content_delta_ms","first_reasoning_delta_ms","prompt_tokens","completion_tokens","reasoning_tokens") if k in row}}
                           for row in provider_settings._OBSERVATIONS]}
        if len(paths)==1:record["source_sha256"]=hashlib.sha256(paths[0].read_bytes()).hexdigest()
        print(json.dumps(record,indent=2))
        return 0 if passed else 1


if __name__=="__main__":
    sys.exit(main())
