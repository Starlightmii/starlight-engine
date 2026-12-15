"""Compare bounded reasoning, fast mode, and an answer-first prompt on LFM3."""
from __future__ import annotations
import dataclasses, hashlib, http.client, json, time, urllib.request
from pathlib import Path
import benchmark_local_llms as bench

BASE="http://127.0.0.1:8081/v1"
ALIAS="moonlight-lfm3-1.7b"
BRIEF="Answer directly. For an exact-format request, emit only the requested output. If a provided tool is needed, use the tool rather than describing its invocation."

def make_invoke(think: bool, brief: bool):
    def invoke(base, model, messages, seed, timeout, tools=None, *, followup=False):
        if brief:
            messages=[{**m,"content":str(m["content"])+"\n"+BRIEF} if m["role"]=="system" else m for m in messages]
        body=dict(model=model,messages=messages,stream=True,stream_options={"include_usage":True},
                  seed=seed,temperature=0,max_tokens=bench.TOKEN_LIMIT,cache_prompt=False,
                  chat_template_kwargs={"enable_thinking":think})
        if tools:
            body.update(tools=tools,tool_choice="none" if followup else "auto",parallel_tool_calls=False)
        req=urllib.request.Request(base+"/chat/completions",method="POST",data=json.dumps(body).encode(),
                                   headers={"Content-Type":"application/json"})
        start=time.perf_counter()
        try:
            with bench.OPENER.open(req,timeout=timeout) as response:
                return bench.decode(response,start,timeout)
        except (ValueError,TypeError,KeyError,AttributeError,OSError,urllib.error.URLError,
                urllib.error.HTTPError,TimeoutError,http.client.HTTPException) as exc:
            err=f"HTTP {exc.code}" if isinstance(exc,urllib.error.HTTPError) else f"{type(exc).__name__}: {str(exc)[:160]}"
            return bench.Reply(e2e_s=time.perf_counter()-start,error=err)
    return invoke

def main():
    until=time.monotonic()+180
    while not Path("reports/starlight-lfm3-deployment-20261212.json").is_file():
        if time.monotonic()>=until: raise SystemExit("LFM3 deployment receipt unavailable")
        time.sleep(2)
    modes=[("cap32",True,False),("fast",False,False),("fast-brief",False,True)]
    reports={}
    for name,think,brief in modes:
        out=Path(f"reports/llm-lfm3-dspark-{name}-20261212.json")
        if out.exists():raise SystemExit(f"Refusing to replace {out}")
        bench.invoke=make_invoke(think,brief)
        note=f"LFM3+DSpark n-max=4, f16 KV, 8K/1 slot, system reasoning cap 32; request enable_thinking={think}, answer-first suffix={brief}"
        r=bench.run(BASE,ALIAS,"lfm3-dspark",out,20,note,True)
        r["config"].update(enable_thinking=think,brief_prompt=BRIEF if brief else None,
                           tuning_wrapper_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        bench.atomic(out,r)
        reports[name]=r["summary"]
        visible=r["summary"]["phases"]["plain_answer"]["ttfc_s"]["n"]
        print(f"{name}: {r['summary']['n_cases_passed']}/25; {visible}/21 visible",flush=True)
        informal=bench.invoke(BASE,ALIAS,bench.ask("Hindi में एक छोटा वाक्य लिखो: तैयारी हो गई है।"),42,20)
        print(name,"Hindi smoke",bool(informal.content.strip()),informal.finish,flush=True)
    bench.atomic(Path("reports/starlight-lfm3-tuning-20261212.json"),reports)

if __name__=="__main__": main()

