#!/usr/bin/env python3
"""Warm the actual configured Spark model before systemd startup completes."""
from __future__ import annotations
import argparse,json,time,urllib.request,urllib.error,sys

def warm(base,model,timeout):
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    start=time.monotonic();end=start+timeout
    def get(path,body=None,limit=3):
        remaining=end-time.monotonic()
        if remaining<=0:raise TimeoutError("startup warm-up deadline")
        req=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers={"Content-Type":"application/json"})
        with opener.open(req,timeout=min(remaining,limit)) as f:return json.load(f)
    while time.monotonic()<end:
        try:
            if get("/health").get("status")=="ok" and any(x.get("id")==model for x in get("/v1/models").get("data",[])):break
        except (OSError,ValueError,urllib.error.HTTPError):pass
        time.sleep(.5)
    else:raise TimeoutError("model not ready")
    ready=time.monotonic()
    answer=get("/v1/chat/completions",{"model":model,"messages":[{"role":"user","content":"Reply with OK."}],"max_tokens":1,"temperature":0,"cache_prompt":True,"reasoning_effort":"none","chat_template_kwargs":{"enable_thinking":False}},limit=60)
    tokens=(answer.get("usage") or {}).get("completion_tokens")
    if tokens!=1 or answer.get("model")!=model:raise ValueError("one-token warm-up not confirmed")
    return {"status":"ready","model":model,"health_ms":round((ready-start)*1000),"warmup_ms":round((time.monotonic()-ready)*1000),"tokens":tokens}

def main():
    p=argparse.ArgumentParser();p.add_argument("--base",default="http://127.0.0.1:8081");p.add_argument("--model",default="spark-x2.6-4b");p.add_argument("--timeout",type=float,default=145)
    args=p.parse_args()
    try:print("STARLIGHT_WARMUP "+json.dumps(warm(args.base.rstrip("/"),args.model,args.timeout)),flush=True);return 0
    except Exception as e:print("STARLIGHT_WARMUP "+json.dumps({"status":"unconfirmed","error":type(e).__name__}),flush=True);return 1
if __name__=="__main__":raise SystemExit(main())
