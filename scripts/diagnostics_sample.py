#!/usr/bin/env python3
"""Read-only, bounded local diagnostics. Never records speech or chat content."""
from __future__ import annotations
import argparse
import collections
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib.request import urlopen

UNITS=("starlight-engine","starlight-voice-loop","starlight-asr","starlight-llm","starlight-ggml-tts")
ROOT=Path.home()/".local/state/starlight/diagnostics"
MAX_BYTES=512*1024

def run(args,timeout=4):
    try:
        result=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        return result.stdout
    except (OSError,subprocess.SubprocessError):
        return ""

def get(port,path):
    t=time.monotonic()
    try:
        with urlopen(f"http://127.0.0.1:{port}{path}",timeout=3) as r:
            payload=json.load(r)
        return payload,round((time.monotonic()-t)*1000)
    except Exception as e:
        return {"probe_error":type(e).__name__},None

def select(data,keys):
    return {k:data.get(k) for k in keys if k in data}

def cpu_ram():
    def ticks():
        values=list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
        return sum(values), values[3]+values[4]
    try:
        ta,ia=ticks();time.sleep(.12);tb,ib=ticks()
        cpu=round(100*(1-(ib-ia)/max(tb-ta,1)),1)
        m={}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key,value=line.split(":",1)
            m[key]=int(value.split()[0])
        total,available=m["MemTotal"],m["MemAvailable"]
        return {"cpu_pct":cpu,"ram_total_mib":total//1024,
                "ram_available_mib":available//1024,"ram_used_pct":round(100*(total-available)/total,1),
                "swap_used_mib":(m["SwapTotal"]-m["SwapFree"])//1024}
    except (OSError,ValueError,KeyError,IndexError):
        return {"unavailable":True}

def sample():
    state=run(["systemctl","--user","is-active",*UNITS]).splitlines()
    disk=shutil.disk_usage("/")
    rec={"at":datetime.datetime.now(datetime.timezone.utc).isoformat(),
         "units":dict(zip(UNITS,state)),
         "host":cpu_ram(),
         "disk":{"available_mib":disk.free//1048576,"used_pct":round(100*disk.used/max(disk.used+disk.free,1),1)}}
    g=run(["nvidia-smi","--query-gpu=memory.total,memory.used,memory.free,utilization.gpu","--format=csv,noheader,nounits"])
    try:
        total,used,free,util=map(int,g.strip().splitlines()[0].split(","))
        rec["gpu"]={"total_mib":total,"used_mib":used,"free_mib":free,"util_pct":util}
    except (ValueError,IndexError):
        rec["gpu"]={"unavailable":True}
    stats,lat=get(8760,"/stats")
    rec["voice"]={"probe_ms":lat,**select(stats,("probe_error","llm_mode","persona","listen_all","mic_muted","voice_loop_enabled","post_wake"))}
    rec["voice"]["capture"]=select(stats.get("capture") or {},("running","chunks_per_sec","native_rate"))
    rec["voice"]["vad"]=select(stats.get("vad") or {},("loaded","is_speaking","confidence"))
    rec["voice"]["asr"]=select(stats.get("live_asr") or {},("active","connected","partial_count","finish_latency_ms","first_partial_ms","sent_ms"))
    asr,lat=get(8780,"/health/ready")
    rec["asr"]={"probe_ms":lat,**select(asr,("probe_error","state","active_streams","loop_lag","streams"))}
    tts,lat=get(9880,"/health")
    rec["tts"]={"probe_ms":lat,**select(tts,("probe_error","ready","voices_loaded","cuda_free_mb","synth_count","synth_failures","oom_retries","last_synth_s"))}
    llm,lat=get(8081,"/health")
    rec["llm"]={"probe_ms":lat,**select(llm,("status","probe_error"))}
    # Journal message bodies are never persisted, only error category counts.
    counts={}
    for unit in UNITS:
        out=run(["journalctl","--user","-u",unit,"--since","2 minutes ago","-n","250","--no-pager","-o","cat"])
        c=collections.Counter()
        for line in out.splitlines():
            l=line.lower()
            if "outofmemory" in l or "cuda out of memory" in l: c["cuda_oom"]+=1
            elif "traceback (most recent call last)" in l: c["traceback"]+=1
            elif "connection reset by peer" in l: c["peer_reset"]+=1
            elif "timed out" in l or "timeout" in l and "error" in l: c["timeout"]+=1
            elif "loop stalled" in l: c["loop_stall"]+=1
        if c: counts[unit]=dict(c)
    rec["recent_errors"]=counts
    return rec

def append(record):
    ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
    path=ROOT/"health.jsonl"
    if path.exists() and path.stat().st_size>MAX_BYTES:
        os.replace(path,ROOT/"health.previous.jsonl")
    with path.open("a",encoding="utf-8") as f:
        os.chmod(path,0o600)
        f.write(json.dumps(record,separators=(",",":"))+"\n")

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--append",action="store_true")
    args=p.parse_args()
    rec=sample()
    if args.append: append(rec)
    print(json.dumps(rec,indent=2))
