#!/usr/bin/env python3
"""Seeded, bounded acceptance sample of the existing independent-oracle catalog.

No model substitution, host actions, private input, or retry of uncertain effects.
Design inspired by evaluator separation in Terminal-Bench and SWE-bench.
"""
from pathlib import Path
import argparse,collections,hashlib,json,os,random,statistics,time,urllib.request
import starlight_voice_1000 as runner
from starlight_1000_cases import CASES

def choose(seed,count):
    rng=random.Random(seed)
    families=collections.defaultdict(list)
    for c in CASES:families[c.family].append(c)
    names=sorted(families)
    for rows in families.values():rng.shuffle(rows)
    result=[]
    # Each family appears before a second member is selected.
    while len(result)<count:
        order=names[:];rng.shuffle(order)
        for name in order:
            if families[name]:result.append(families[name].pop())
            if len(result)==count:break
    return result

def json_get(url):
    with urllib.request.urlopen(url,timeout=3) as f:return json.load(f)

def guard():
    try:
        s=json_get("http://127.0.0.1:8760/stats")
        a=json_get("http://127.0.0.1:8760/activity")
        if not s.get("mic_user_muted") or not s.get("mic_muted"):return "saved microphone mute changed"
        if a.get("active") or s.get("post_wake") or s.get("barge_in",{}).get("is_playing") or s.get("speech_turn",{}).get("phase") not in ("idle",None):return "live engine busy"
        disk=os.statvfs("/")
        if disk.f_bavail*disk.f_frsize<4*1024**3:return "root free space below 4 GiB"
    except Exception:return "health guard unavailable"

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report",required=True,type=Path)
    p.add_argument("--seed",type=int,default=381723)
    p.add_argument("--count",type=int,default=100)
    p.add_argument("--max-seconds",type=int,default=240)
    p.add_argument("--case-seconds",type=int,default=12)
    p.add_argument("--model",required=True)
    a=p.parse_args()
    if not 1<=a.count<=100 or not 10<=a.max_seconds<=600 or not 5<=a.case_seconds<=30:p.error("invalid bounded benchmark budget")
    if a.report.exists():p.error("report already exists; select a new path")
    base="http://127.0.0.1:8081/v1"
    assert a.model in {m["id"] for m in json_get(base+"/models")["data"]}
    cases=choose(a.seed,a.count)
    assert len(set(c.key for c in cases))==len(cases)
    runner.isolation_probe()
    data={"seed":a.seed,"model":a.model,"endpoint":base,"planned":len(cases),
          "planned_ids":[c.key for c in cases],"completed":0,"passed":0,"cases":[],
          "source_manifest":runner.manifest(base,a.model,a.case_seconds,0),
          "scope":"isolated terminal, code, files, reasoning and HTML artifacts; not live desktop/browser or physical speech",
          "complete":False}
    start=time.monotonic()
    runner.atomic_write_json(a.report,data)
    for c in cases:
        reason=guard()
        if reason or time.monotonic()-start+a.case_seconds>=a.max_seconds:
            data["stop_reason"]=reason or "bounded wall-clock budget"
            break
        v=runner.call_case(c,base,a.model,a.case_seconds)
        data["cases"].append({**v,"family":c.family,"category":c.category})
        data["completed"]=len(data["cases"])
        data["passed"]=sum(bool(x.get("passed")) for x in data["cases"])
        data["elapsed_s"]=round(time.monotonic()-start,2)
        runner.atomic_write_json(a.report,data)
        print(c.key,"PASS" if v.get("passed") else "FAIL",v.get("seconds"),flush=True)
        if len(data["cases"])>=2 and all(x.get("transport_error") for x in data["cases"][-2:]):
            data["stop_reason"]="two consecutive transport failures"
            break
    rows=data["cases"];dur=sorted(float(x["seconds"]) for x in rows if isinstance(x.get("seconds"),(int,float)))
    data["complete"]=len(rows)==len(cases)
    data["elapsed_s"]=round(time.monotonic()-start,2)
    data["families_covered"]=len({x["family"] for x in rows})
    data["by_category"]={cat:{"completed":sum(x["category"]==cat for x in rows),"passed":sum(x["category"]==cat and bool(x["passed"]) for x in rows)} for cat in sorted({x.category for x in cases})}
    data["p50_s"]=statistics.median(dur) if dur else None
    data["p95_s"]=dur[max(0,(95*len(dur)+99)//100-1)] if dur else None
    runner.atomic_write_json(a.report,data)
    print(json.dumps({k:v for k,v in data.items() if k not in ("source_manifest","planned_ids","cases")},indent=2),flush=True)

if __name__=="__main__":main()
