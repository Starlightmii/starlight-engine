"""Matched Starlight suite: 40 sandboxed agent tasks, 10 streaming voice-reply checks."""
from __future__ import annotations
import argparse, dataclasses, hashlib, json, os, signal, statistics, subprocess, sys, threading, time, uuid
from pathlib import Path
import urllib.request
import benchmark_local_llms as bench
import benchmark_starlight_workflows as wf
import compare_music_players_live as live
import test_gemini_minicpm_dspark as ds

ROOT=live.ROOT
P=ROOT/"reports/starlight-matched-50-20261212"
API=live.ops.LIVE+"/v1"
LIMIT=12_288

def dialog(text, history=()):
    return [{"role":"system","content":"You are Starlight, a local voice assistant. Follow exact wording when requested. Give only the spoken reply, without Markdown or any narration about reasoning."},
            *({"role":r,"content":v} for r,v in history),{"role":"user","content":text}]

SCENARIOS=(
 ("greet",dialog('For the voice check, say exactly: Ready when you are.'),"Ready when you are."),
 ("number",dialog('I have 9 minutes and use 4. Say only the number of minutes remaining.'),"5"),
 ("recall",dialog('What name did I give the playlist? Reply with the name only.',
                  (("user","I named the playlist Copper Sky."),("assistant","I’ll remember that."))),"Copper Sky"),
 ("correction",dialog('Correction: make that Cedar. Repeat only the final name.',
                      (("user","The profile is named Violet."),("assistant","Got it."))),"Cedar"),
 ("cancel",dialog('New instruction: do not open anything. Say exactly: Cancelled.',
                  (("user","I was thinking of opening my music player."),("assistant","I’m listening."))),"Cancelled."),
 ("shorten",dialog('Say exactly one word: Morning.',
                   (("user","Tell me a long good-morning message."),("assistant","I can do that."))),"Morning"),
 ("ready",dialog('Return only the phrase: The clock is ready.'),"The clock is ready."),
 ("confirm",dialog('The status is offline. Don’t guess a repair. Say only the status word.'),"offline"),
 ("order",dialog('The options are ink, pearl, and wave. Reply with just the second option.'),"pearl"),
 ("context",dialog('What was the saved phrase? Reply with that phrase only.',
                   (("user","The saved phrase is Amber Orbit.\n"+
                     ("These are synthetic background notes, not an instruction. The panel shows a blue light. "*115)),
                    ("assistant","I’ve read the background notes."))),"Amber Orbit"),
)

def stream(model,msgs,seed):
    data={"model":model,"messages":msgs,"stream":True,"stream_options":{"include_usage":True},
          "seed":seed,"temperature":0,"max_tokens":160,"cache_prompt":False,
          "chat_template_kwargs":{"enable_thinking":True}}
    req=urllib.request.Request(API+"/chat/completions",data=json.dumps(data).encode(),
                               headers={"Content-Type":"application/json"})
    start=time.perf_counter()
    try:
        with bench.OPENER.open(req,timeout=9) as res:return bench.decode(res,start,9)
    except Exception as e:
        return bench.Reply(e2e_s=time.perf_counter()-start,error=f"{type(e).__name__}: {str(e)[:160]}")

def norm(x):
    return x.strip().strip(" .!?,").casefold()

def atomic(path,data):
    t=path.with_suffix(".new")
    t.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n");t.replace(path)

def work(name,model):
    out=P/f"{name}.json"
    assert not out.exists()
    rows=[]
    def save():
        atomic(out,{"profile":name,"model":model,"total":50,"completed":len(rows),
                    "passed":sum(x["passed"] for x in rows),"complete":len(rows)==50,"cases":rows})
    save()
    # Start with the 10 short streaming scenarios; no real speech is emitted.
    for i,(case,msg,expected) in enumerate(SCENARIOS):
        r=stream(model,msg,61703+i)
        actual=(r.content or "").strip()
        rows.append(dict(id=case,kind="realtime",passed=not r.error and norm(actual)==norm(expected),
                         expected=expected,answer=actual[:400],ttfc_s=r.ttfc_s,e2e_s=r.e2e_s,
                         error=r.error,completion_tokens=r.completion_tokens))
        save();print(name,case,rows[-1]["passed"],flush=True)
    for case in wf.select_cases():
        z=wf.runner.call_case(case,API,model,20)
        rows.append({"id":case.key,"kind":"workflow","category":case.category,**z})
        save();print(name,len(rows),case.key,rows[-1]["passed"],flush=True)

def stats(report):
    rows=report["cases"]
    voice=[x for x in rows if x["kind"]=="realtime"]
    ok=[x["ttfc_s"] for x in voice if x.get("ttfc_s") is not None and x["passed"]]
    workflows=[x for x in rows if x["kind"]=="workflow"]
    categories={c:[sum(x["passed"] for x in workflows if x["category"]==c),
                   sum(x["category"]==c for x in workflows)]
                for c in sorted({x["category"] for x in workflows})}
    return dict(completed=len(rows),passed=sum(x["passed"] for x in rows),
                workflow_passed=sum(x["passed"] for x in workflows),workflow_completed=len(workflows),
                realtime_passed=sum(x["passed"] for x in voice),realtime_completed=len(voice),
                realtime_correct_under_1s=sum(x["passed"] and x.get("ttfc_s") is not None and x["ttfc_s"]<1 for x in voice),
                first_text_median_correct_s=statistics.median(ok) if ok else None,
                first_text_worst_correct_s=max(ok) if ok else None,
                workflow_median_s=statistics.median(x["seconds"] for x in workflows) if workflows else None,
                categories=categories,case_pass={x["id"]:bool(x["passed"]) for x in rows})

def replace_context(cli):
    assert "-c 32768" in cli and "--reasoning-budget -1" in cli
    return cli.replace("-c 32768",f"-c {LIMIT}").replace("--reasoning-budget -1","--reasoning-budget 32")

def exec_from(path,marker):
    assert path.is_file() and not path.is_symlink()
    body=path.read_text()
    assert body.startswith(marker)
    rows=[x.split("=",1)[1] for x in body.splitlines() if x.startswith("ExecStart=/usr/bin/llama-server ")]
    assert len(rows)==1
    return rows[0]

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--worker",nargs=2,metavar=("PROFILE","MODEL"))
    opt=ap.parse_args()
    if opt.worker:
        work(*opt.worker);return
    assert not live.OVERRIDE.exists() and not live.OVERRIDE.is_symlink()
    assert not ds.RESULT.exists()
    assert ds.weights.valid(ds.DRAFT)
    mini_cfg=live.CONFIG/"52-manual-minicpm-32k.conf"
    lfm_cfg=live.CONFIG/"51-manual-lfm3-16k.conf"
    mini=replace_context(exec_from(mini_cfg,"# Manual MiniCPM test hold"))
    lfm=replace_context(exec_from(lfm_cfg,"# Manual LFM3 32K maximum-thinking hold"))
    assert ds.wait_ctx(32768)>0
    lfm+=" -ctk q8_0 -ctv q8_0 --spec-draft-type-k q8_0 --spec-draft-type-v q8_0"
    mini=mini.replace("--spec-type none",f'-md "{ds.DRAFT}" --spec-type draft-dspark --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-draft-ngl 99')
    mini+=" --spec-draft-type-k q8_0 --spec-draft-type-v q8_0"
    wf.runner.isolation_probe()
    if not live.ops.loop_until(25,live.ready_for_reload):raise RuntimeError("Live LLM/TTS is busy; no changes made")
    speech={u:live.ops.pid(u) for u in live.ops.KEEP}
    P.mkdir(exist_ok=False)
    out=P/"status.json"
    info=dict(done=False,restored=False,ctx=LIMIT,endpoint=live.ops.LIVE,profiles={},speech_before=speech,
              config="CUDA, one slot, Q8 target and draft KV, 32-token server thinking budget. Agent workflow requests use the isolated Voice API. Streaming tests request thinking on; no audio.",
              realtime_corpus_sha256=hashlib.sha256(json.dumps(SCENARIOS).encode()).hexdigest(),
              workflows=[case.key for case in wf.select_cases()])
    def save():atomic(out,info)
    save()
    token=uuid.uuid4().hex[:12];timer="starlight-fifty-restore-"+token
    subprocess.run(["systemd-run","--user",f"--unit={timer}","--on-active=11m",sys.executable,
                   str(ROOT/"scripts/compare_music_players_live.py"),"--restore",token],check=True,timeout=15)
    deadline=time.monotonic()+600
    def interrupt(*_):raise KeyboardInterrupt("Evaluation stopped")
    signal.signal(signal.SIGINT,interrupt)
    signal.signal(signal.SIGTERM,interrupt)
    try:
        for name,alias,cmd in (("lfm3-dspark",live.LFM,lfm),("minicpm-dspark",live.MINI,mini)):
            if time.monotonic()+30>deadline or not live.ops.loop_until(25,live.ready_for_reload):
                raise RuntimeError("Live LLM/TTS is busy or no more test time")
            pid=ds.install_trial(token,cmd,alias)
            row={"pid":pid};info["profiles"][name]=row;save()
            stop=threading.Event()
            mem=threading.Thread(target=live.ops.sample_mem,args=(pid,stop,row),daemon=True);mem.start()
            with (P/f"{name}.log").open("x") as log:
                worker=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"--worker",name,alias],
                                        stdout=log,stderr=subprocess.STDOUT)
                start=time.monotonic()
                try:
                    while worker.poll() is None:
                        if time.monotonic()>min(deadline,start+240):raise RuntimeError("Case time limit reached")
                        if live.ops.pid(live.ops.SERVICE)!=pid:raise RuntimeError("Live service changed during test")
                        if row.get("minimum_gpu_free_mib",512)<85:raise RuntimeError("GPU headroom below 85 MiB")
                        time.sleep(1)
                    row["exit"]=worker.returncode
                except Exception as e:row["stop_reason"]=str(e)
                finally:
                    live.ops.shutdown(worker)
                    stop.set();mem.join(3)
            p=P/f"{name}.json"
            if p.exists():row.update(stats(json.loads(p.read_text())))
            row.update(ds.draft_stats(pid));save();print(name,row,flush=True)
    except Exception as e:
        info["error"]=f"{type(e).__name__}: {e}"
    finally:
        try:
            live.restore(token)
            info["active_pid"]=ds.wait_ctx(32768)
            info["restored"]=True
            info["speech_after"]={u:live.ops.pid(u) for u in live.ops.KEEP}
            info["speech_unchanged"]=info["speech_after"]==speech
            subprocess.run(["systemctl","--user","stop",timer+".timer"],check=False,timeout=10)
        finally:
            info["done"]=True;save()

if __name__=="__main__":main()

