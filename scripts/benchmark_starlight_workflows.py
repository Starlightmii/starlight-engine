"""Pinned, serial workflow comparison using Starlight's sandboxed Voice API."""
from __future__ import annotations
import argparse
from collections import Counter
from pathlib import Path
import time
from urllib.parse import urlsplit

import starlight_voice_1000 as runner


def select_cases():
    by_family = {}
    for case in runner.CASES:
        if case.key.endswith("-13"):
            by_family[case.family] = case
    assert len(by_family) == 40
    return tuple(by_family.values())


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base",required=True)
    p.add_argument("--model",required=True)
    p.add_argument("--report",type=Path,required=True)
    p.add_argument("--deadline",type=int,default=240)
    args=p.parse_args()
    url=urlsplit(args.base)
    if url.scheme!="http" or url.hostname!="127.0.0.1" or url.username or url.password or url.query or url.fragment or url.path!="/v1":
        p.error("Use the loopback model endpoint")
    if args.report.parent.resolve()!=(runner.ROOT/"reports").resolve() or args.report.suffix!=".json" or args.report.exists() or args.report.is_symlink():
        p.error("Select a new JSON file under reports/")
    runner.isolation_probe()
    started=time.monotonic()
    cases=select_cases()
    out=[]
    for case in cases:
        if time.monotonic()-started > args.deadline:
            break
        z=runner.call_case(case,args.base,args.model,20)
        out.append({**z,"family":case.family,"category":case.category})
        categories={}
        for category in sorted({c.category for c in cases}):
            chosen=[r for r in out if r["category"]==category]
            categories[category]=dict(done=len(chosen),passed=sum(r["passed"] for r in chosen))
        data=dict(model=args.model,completed=len(out),total=len(cases),passed=sum(r["passed"] for r in out),
                  errors=sum(r.get("transport_error",False) for r in out),complete=len(out)==len(cases),
                  by_category=categories,cases=out)
        runner.atomic_write_json(args.report,data)
        print(f'{len(out)}/{len(cases)} {case.key}: {"pass" if z["passed"] else "fail"}',flush=True)
        if len(out)>=3 and all(r.get("transport_error") for r in out[-3:]):
            break

if __name__=="__main__":
    main()
