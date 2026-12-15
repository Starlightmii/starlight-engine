"""Paired offline benchmark waves until a user-approved cutoff (one LLM service)."""
from __future__ import annotations
import argparse, collections, datetime, json, os, signal, statistics, subprocess, sys, threading, time, uuid
from pathlib import Path
import benchmark_starlight_50_matched as f
import compare_music_players_live as live
import test_gemini_minicpm_dspark as ds
import benchmark_starlight_workflows as wf

ROOT=live.ROOT
P=ROOT/"reports/starlight-evening-20261212"
API=live.ops.LIVE+"/v1"
CUTOFF=int(datetime.datetime.fromisoformat("2026-12-12T20:00:00+05:30").timestamp())
STOP_WORK=CUTOFF-90
PROFILES=("lfm3-dspark","minicpm-dspark")

def phases():
    grouped={}
    for case in wf.runner.CASES:
        family=case.family
        idx=int(case.key.rsplit("-",1)[1])
        grouped.setdefault(family,{})[idx]=case
    assert len(grouped)==40 and all(len(g)==25 for g in grouped.values())
    idx=[i for i in range(1,26) if i!=13]
    return grouped,idx

def corpus(round_no):
    branches,idx=phases()
    offsets=((round_no*2)%len(idx),(round_no*2+1)%len(idx))
    # List all kinds in each half, so a time-cut response doesn't bias by category.
    jobs=[g[idx[o]] for o in offsets for g in branches.values()]
    return jobs

def rt_cases(w):
    n=w+17
    color=("Indigo","Coral","Mint","Silver")[w%4]
    alias=f"{color} {n}"
    prompt=lambda s,h=():f.dialog(s,h)
    return [
        ("brief-greeting",prompt(f"Say exactly: Ready, station {n}."),f"Ready, station {n}."),
        ("mental-arithmetic",prompt(f"{n*3} plus 7. Say only the number."),str(n*3+7)),
        ("unit-convert",prompt(f"{n} minutes is how many seconds? Only the integer."),str(n*60)),
        ("recall-local",prompt("What did I name the file? Return the name only.",(("user",f"I named it {alias}."),("assistant","I’ll remember."))),alias),
        ("correction",prompt(f"No, the current name is {alias}. Say only the new name.",(("user","Call the profile Dune."),("assistant","Understood."))),alias),
        ("barge-in-cancel",prompt(f"Cancel the previous request. Say exactly: Cancelled {n}.",(("user","I was considering another request."),("assistant","I’m listening."))),f"Cancelled {n}."),
        ("spoken-format",prompt(f"Reply without Markdown or emoji. Say exactly: Line {n} is ready."),f"Line {n} is ready."),
        ("latest-item",prompt(f"Options are Mist, {color}, and Star. Say only the second option."),color),
        ("status-not-assumed",prompt(f"Sensor {n} is offline. Do not guess a fix; say only the supplied status."),"offline"),
        ("context-anchor",prompt("Return the saved marker only.",
          (("user",f"The saved marker is {alias}.\n"+("These are fictional notes for a panel audit. Indicator B shows normal. "*(85+w%5))),
           ("assistant","I read the notes."))),alias),
    ]

def atomic(path,value):f.atomic(path,value)

def paths(w,name):return P/f"round-{w:02d}-{name}.jsonl"

def worker(w,name,model,until):
    path=paths(w,name)
    with path.open("x",encoding="utf-8") as fh:
        def emit(r):
            fh.write(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n");fh.flush()
        for i,(k,msg,expected) in enumerate(rt_cases(w)):
            if time.time()>until-10:break
            r=f.stream(model,msg,9203+w*100+i)
            out=(r.content or "").strip()
            emit(dict(id=f"rt-{w:02d}-{k}",family=k,category="streaming-assistant",
                      passed=not r.error and f.norm(out)==f.norm(expected),expected=expected,answer=out[:400],
                      ttfc_s=r.ttfc_s,seconds=r.e2e_s,error=r.error))
        for case in corpus(w):
            if time.time()>until-28:break
            record=wf.runner.call_case(case,API,model,20)
            emit(dict(id=case.key,category=case.category,family=case.family,**record))

def readlog(path):
    result={}
    if not path.exists():return result
    for line in path.read_text(encoding="utf-8").splitlines():
        try:r=json.loads(line)
        except ValueError:continue
        result[r["id"]]=r
    return result

def summary():
    first={}; total={"matched":0,"lfm3-dspark":0,"minicpm-dspark":0}; by_category={}
    timed={name:[] for name in PROFILES}; counts=collections.Counter()
    for i in range(60):
        rows={name:readlog(paths(i,name)) for name in PROFILES}
        for name,data in rows.items():counts[name]+=len(data)
        for k in rows[PROFILES[0]].keys() & rows[PROFILES[1]].keys():
            a={name:rows[name][k] for name in PROFILES}
            assert a[PROFILES[0]]["category"]==a[PROFILES[1]]["category"]
            total["matched"]+=1
            for name in PROFILES:total[name]+=int(a[name]["passed"])
            if k in first:continue
            first[k]=a
            cat=a[PROFILES[0]]["category"]
            row=by_category.setdefault(cat,{"matched":0,PROFILES[0]:0,PROFILES[1]:0})
            row["matched"]+=1
            for name in PROFILES:
                entry=a[name];row[name]+=int(entry["passed"])
                if cat=="streaming-assistant" and entry["passed"] and entry.get("ttfc_s") is not None:
                    timed[name].append(entry["ttfc_s"])
    paired={"matched":len(first),**{name:sum(v[name]["passed"] for v in first.values()) for name in PROFILES}}
    paired["only_lfm"]=sum(v[PROFILES[0]]["passed"] and not v[PROFILES[1]]["passed"] for v in first.values())
    paired["only_mini"]=sum(v[PROFILES[1]]["passed"] and not v[PROFILES[0]]["passed"] for v in first.values())
    return dict(matched_unique=paired,matched_including_repeats=total,by_category=by_category,
                completed_by_profile=dict(counts),
                streaming_median_correct_s={name:statistics.median(timed[name]) if timed[name] else None for name in PROFILES})

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--worker",nargs=4)
    a=parser.parse_args()
    if a.worker:
        i,name,model,until=a.worker
        worker(int(i),name,model,int(until));return
    assert time.time()<STOP_WORK-600
    assert not live.OVERRIDE.exists() and not live.OVERRIDE.is_symlink()
    assert not ds.RESULT.exists() and ds.weights.valid(ds.DRAFT)
    mini=f.replace_context(f.exec_from(live.CONFIG/"52-manual-minicpm-32k.conf","# Manual MiniCPM test hold"))
    lfm=f.replace_context(f.exec_from(live.CONFIG/"51-manual-lfm3-16k.conf","# Manual LFM3 32K maximum-thinking hold"))
    lfm+=" -ctk q8_0 -ctv q8_0 --spec-draft-type-k q8_0 --spec-draft-type-v q8_0"
    mini=mini.replace("--spec-type none",f'-md "{ds.DRAFT}" --spec-type draft-dspark --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-draft-ngl 99')
    mini+=" --spec-draft-type-k q8_0 --spec-draft-type-v q8_0"
    assert ds.wait_ctx(32768)
    cfg={"lfm3-dspark":(live.LFM,lfm),"minicpm-dspark":(live.MINI,mini)}
    phases();wf.runner.isolation_probe()
    if not live.ops.loop_until(25,live.ready_for_reload):raise RuntimeError("Live LLM or TTS is busy; no changes")
    P.mkdir(exist_ok=False)
    speech={u:live.ops.pid(u) for u in live.ops.KEEP}
    state=dict(done=False,restored=False,cutoff_utc="2026-12-12T14:30:00Z",
               stop_issuing_utc="2026-12-12T14:28:30Z",ctx=ds.CTX,profiles=[],speech_before=speech,
               endpoint=live.ops.LIVE,mode="offline agent safe sandbox and streaming exact answer; no audio/browser/network tests in this campaign")
    def save():
        state["summary"]=summary()
        atomic(P/"status.json",state)
    save()
    key=uuid.uuid4().hex[:12]; timer="starlight-evening-restore-"+key
    subprocess.run(["systemd-run","--user",f"--unit={timer}",f"--on-active={max(10,int(CUTOFF-time.time()-10))}s",
                    sys.executable,str(ROOT/"scripts/compare_music_players_live.py"),"--restore",key],
                   check=True,timeout=15)
    def interrupt(*_):raise KeyboardInterrupt("Evening evaluation stopped")
    signal.signal(signal.SIGINT,interrupt);signal.signal(signal.SIGTERM,interrupt)
    try:
        for i in range(60):
            if time.time()+100>STOP_WORK:break
            # Alternate order by paired wave; bound each side separately.
            for name in PROFILES[::1 if i%2==0 else -1]:
                if time.time()+50>STOP_WORK:break
                if not live.ops.loop_until(30,live.ready_for_reload):
                    raise RuntimeError("Live LLM or TTS remained busy; stopping safely")
                if state.get("running") and live.ops.pid(live.ops.SERVICE)!=state["running"]["pid"]:
                    raise RuntimeError("Service changed outside this benchmark; stopping")
                alias,cmd=cfg[name]
                pid=ds.install_trial(key,cmd,alias)
                row=dict(round=i,model=name,pid=pid)
                state["running"]=row;state["profiles"].append(row);save()
                stop=threading.Event()
                mem=threading.Thread(target=live.ops.sample_mem,args=(pid,stop,row),daemon=True);mem.start()
                end=min(STOP_WORK,int(time.time())+420)
                with (P/f"round-{i:02d}-{name}.log").open("x") as log:
                    w=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"--worker",str(i),name,alias,str(end)],
                                       stdout=log,stderr=subprocess.STDOUT)
                    last_update=0.
                    try:
                        while w.poll() is None:
                            if time.time()>=end:raise RuntimeError("Batch deadline reached")
                            if live.ops.pid(live.ops.SERVICE)!=pid:raise RuntimeError("LLM service changed while testing")
                            if row.get("minimum_gpu_free_mib",512)<85:raise RuntimeError("GPU headroom below 85 MiB")
                            if time.monotonic()-last_update>20:save();last_update=time.monotonic()
                            time.sleep(1)
                        row["exit"]=w.returncode
                    except Exception as e:row["stop_reason"]=str(e)
                    finally:
                        live.ops.shutdown(w)
                        stop.set();mem.join(3)
                row["completed"]=len(readlog(paths(i,name)));row.update(ds.draft_stats(pid));save()
                if "LLM service changed" in row.get("stop_reason",""):raise RuntimeError(row["stop_reason"])
                print(i,name,row["completed"],flush=True)
    except Exception as e:state["error"]=f"{type(e).__name__}: {e}"
    finally:
        state.pop("running",None)
        try:
            try:live.restore(key)
            except Exception as e:state["restore_note"]=f"{type(e).__name__}: {e}"
            state["active_pid"]=ds.wait_ctx(32768);state["restored"]=True
            state["speech_unchanged"]=speech=={u:live.ops.pid(u) for u in live.ops.KEEP}
            subprocess.run(["systemctl","--user","stop",timer+".timer"],check=False,timeout=10)
        finally:state["done"]=True;save()

if __name__=="__main__":main()

