"""Run identical local HTML prompts, no tool calls or execution of generated code."""
from __future__ import annotations
import hashlib, json, re, subprocess, time, urllib.request
from pathlib import Path
from urllib.error import URLError

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"reports/music-player-models-20261212"
CONTEXT=8192
LFM="http://127.0.0.1:8081"
MINI="http://127.0.0.1:18083"
PROMPT="""Build a simple, polished music player as a single standalone HTML file. It must play local audio files the user selects, support selecting multiple files into a clickable playlist, and offer play/pause, previous/next, a seek bar with elapsed and total time, and a volume slider. Show the current track and a friendly empty state. Use a responsive layout, labeled controls, and inline CSS and JavaScript. It must work offline without libraries, external assets, a server, or a build step. Return only one complete HTML document, from <!DOCTYPE html> through </html>; no Markdown fences or explanation."""
CONFIG={"n_predict":6144,"seed":61703,"temperature":0,"top_k":50,"top_p":0.9,"min_p":0.05,
        "repeat_penalty":1.1,"cache_prompt":False,"reasoning_budget_tokens":-1,"stream":False,
        "stop":["<|im_end|>","<|im_start|>","<|eot_id|>"]}
OPEN=urllib.request.build_opener(urllib.request.ProxyHandler({}))

def http(base,route,data=None,timeout=10):
    req=urllib.request.Request(base+route,None if data is None else json.dumps(data).encode(),
                               {"Content-Type":"application/json"})
    with OPEN.open(req,timeout=timeout) as stream:
        return json.load(stream)

def write_status(rows):
    (OUT/"status.tmp").write_text(json.dumps({"prompt_sha256":hashlib.sha256(PROMPT.encode()).hexdigest(),"request":CONFIG,
                                              "profiles":rows},indent=2,ensure_ascii=False)+"\n")
    (OUT/"status.tmp").replace(OUT/"status.json")

def run(base,name,alias):
    model_ids=[x["id"] for x in http(base,"/v1/models")["data"]]
    assert alias in model_ids, model_ids
    props=http(base,"/props")
    assert props["default_generation_settings"]["n_ctx"]==CONTEXT
    raw=http(base,"/apply-template",{"messages":[{"role":"user","content":PROMPT}],
                                    "chat_template_kwargs":{"enable_thinking":True}})
    template=raw["prompt"]
    start=time.monotonic()
    reply=http(base,"/completion",{"prompt":template,**CONFIG},timeout=2400 if CONTEXT>8192 else 720)
    dt=time.monotonic()-start
    content=reply["content"]
    # Never export hidden reasoning. The document itself is copied byte-for-byte.
    closed="</think>" in content
    if closed:
        answer=content.split("</think>",1)[1]
    elif template.rstrip().endswith("<think>") or content.lstrip().startswith("<think>"):
        answer=""  # an unclosed hidden thought is not a final answer
    else:
        answer=content
    if answer:
        (OUT/(name+"-final.txt")).write_text(answer,encoding="utf-8")
    m=re.search(r"<!doctype\s+html\b.*?</html\s*>",answer,re.I|re.S)
    html=m.group(0) if m else ""
    if html:
        (OUT/(name+"-music-player.html")).write_text(html,encoding="utf-8")
    t=reply.get("timings",{})
    info=dict(alias=alias,backend=reply.get("model"),seconds=round(dt,2),stop=reply.get("stop_type"),
              tokens=reply.get("tokens_predicted"),native_thinking_marker=template.rstrip().endswith("<think>"),
              completed_thinking=closed,document_complete=bool(html),document_bytes=len(html.encode()),
              document_sha256=hashlib.sha256(html.encode()).hexdigest() if html else None,
              draft_n=t.get("draft_n"),draft_n_accepted=t.get("draft_n_accepted"),
              note="Exact generated HTML, excluding surrounding model text.")
    print(name,json.dumps(info),flush=True)
    return info

def main():
    OUT.mkdir(exist_ok=False)
    (OUT/"same-prompt.txt").write_text(PROMPT+"\n",encoding="utf-8")
    rows={}
    write_status(rows)
    try:
        rows["lfm3-dspark"]=run(LFM,"lfm3-dspark","moonlight-lfm3-1.7b")
    except Exception as e:
        rows["lfm3-dspark"]={"error":str(e)}
        print("LFM3 failed:",type(e).__name__,str(e),flush=True)
    write_status(rows)
    target=ROOT/"models/MiniCPM5-2B-Q4_K_M.gguf"
    assert target.is_file()
    avail=next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:"))
    assert avail>=3*1024**2,"Not enough available system RAM for the isolated MiniCPM run"
    argv=["nice","-n","7","/usr/bin/llama-server","-m",str(target),"--device","none","-ngl","0",
          "--alias","minicpm-compare","--host","127.0.0.1","--port","18083","--jinja",
          "--reasoning","on","--reasoning-budget","-1","-c","8192","-np","1","-b","512","-ub","128",
          "-t","6","-tb","6","--spec-type","none","--no-warmup"]
    with (OUT/"minicpm-server.log").open("x") as log:
        server=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT)
        try:
            deadline=time.monotonic()+100
            while True:
                if server.poll() is not None or time.monotonic()>=deadline:
                    raise RuntimeError("Isolated CPU MiniCPM did not start")
                try:
                    if http(MINI,"/health",timeout=2).get("status")=="ok":break
                except (OSError,ValueError):pass
                time.sleep(1)
            rows["minicpm"]=run(MINI,"minicpm","minicpm-compare")
        except Exception as e:
            rows["minicpm"]={"error":str(e)}
            print("MiniCPM failed:",type(e).__name__,str(e),flush=True)
        finally:
            server.terminate()
            try:server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill();server.wait(timeout=10)
    write_status(rows)
    print("Comparison complete. Live LFM3 was not changed.",flush=True)

if __name__=="__main__":main()

