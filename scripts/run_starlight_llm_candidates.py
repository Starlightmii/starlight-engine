"""Compare two candidates serially, with an explicit idle-window opt-in."""
from __future__ import annotations
import argparse, json, os, signal, subprocess, sys, threading, time, urllib.request, uuid
from pathlib import Path

SERVICE="starlight-llm.service"
KEEP=("starlight-asr.service","starlight-ggml-tts.service","starlight-voice-loop.service")
MODEL_DIR=Path("models/starlight-benchmark")
P=Path("reports")
BASE="http://127.0.0.1:18081"
LIVE="http://127.0.0.1:8081"
ENV={**os.environ,"PYTHONPATH":"scripts:engines/voice:engines:."}
SUMMARY=P/"starlight-llm-candidates-20261212.json"
LLM="/usr/bin/llama-server"

def manager(*args, check=True):
    return subprocess.run(["systemctl","--user",*args], text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,check=check,timeout=12)

def pid(unit):
    return int(manager("show",unit,"-p","MainPID","--value").stdout.strip())

def request(base, path, timeout=2):
    with urllib.request.urlopen(base+path,timeout=timeout) as r:
        return json.load(r)

def idle():
    slots=request(LIVE,"/slots")
    if not isinstance(slots,list) or not slots or any(x.get("is_processing",True) for x in slots):
        raise RuntimeError("MiniCPM is handling a request; pause not started")
    health=request("http://127.0.0.1:9880","/health")
    if health.get("playback",{}).get("busy"):
        raise RuntimeError("Moonlight is speaking; pause not started")
    asr=request("http://127.0.0.1:8780","/health/ready")
    if asr.get("active_streams",1):
        raise RuntimeError("Speech recognition is active; pause not started")

def stop_signal(signal_number, frame):
    raise KeyboardInterrupt("Interrupted; restoring original service")

def loop_until(seconds, predicate):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        try:
            if predicate():return True
        except (OSError,ValueError):pass
        time.sleep(.5)
    return False

def shutdown(child):
    if child is None or child.poll() is not None:return
    child.terminate()
    try:child.wait(timeout=9)
    except subprocess.TimeoutExpired:
        child.kill();child.wait(timeout=4)

def sample_mem(pid_, stop, report):
    while not stop.is_set():
        try:
            g=subprocess.check_output(["nvidia-smi","--query-gpu=memory.free","--format=csv,noheader,nounits"],text=True,timeout=2)
            apps=subprocess.check_output(["nvidia-smi","--query-compute-apps=pid,used_memory","--format=csv,noheader,nounits"],text=True,timeout=2)
            free=int(g.strip().splitlines()[0])
            report["minimum_gpu_free_mib"]=min(report.get("minimum_gpu_free_mib",free),free)
            for line in apps.splitlines():
                p,m=(v.strip() for v in line.split(","))
                if p==str(pid_):report["peak_model_process_mib"]=max(report.get("peak_model_process_mib",0),int(m))
        except (ValueError,OSError,subprocess.SubprocessError):pass
        stop.wait(1)

def run_stage(argv, path, max_seconds, server, end):
    with path.open("x") as f:
        with subprocess.Popen(argv,env=ENV,stdout=f,stderr=subprocess.STDOUT) as proc:
            try:
                deadline=min(end,time.monotonic()+max_seconds)
                while proc.poll() is None:
                    if time.monotonic()>deadline or server.poll() is not None or pid(SERVICE)>0:
                        raise RuntimeError("Benchmark stage stopped for timeout or production-server recovery")
                    time.sleep(.6)
                return proc.returncode
            finally:shutdown(proc)

def verify_downloads():
    import hashlib
    manifest=json.loads((P/"starlight-llm-downloads-20261212.json").read_text())
    expected={MODEL_DIR/"LFM3-1.7B-QAD-Q4_0.gguf",MODEL_DIR/"LFM3-1.7B-DSpark-Q8_0.gguf"}
    if {Path(row["file"]) for row in manifest} != expected: raise RuntimeError("Unverified model manifest")
    for row in manifest:
        f=Path(row["file"])
        with f.open("rb") as r:
            if hashlib.file_digest(r,"sha256").hexdigest()!=row["sha256"]:raise RuntimeError("Model hash changed")

def main():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("--idle-window-approved", action="store_true")
    args=a.parse_args()
    if not args.idle_window_approved:a.error("Explicit permission to pause MiniCPM is required")
    if SUMMARY.exists():raise RuntimeError("Candidate results already exist; do not overwrite")
    verify_downloads()
    for profile in ("lfm3-qad","lfm3-dspark"):
        if any(P.glob(f"llm-{profile}-20261212.*")):
            raise RuntimeError("Prior candidate reports exist; no pause started")
    if not (P/"llm-minicpm-20261212.json").is_file():raise RuntimeError("Baseline API report missing")
    idle()
    before={unit:pid(unit) for unit in (SERVICE,*KEEP)}
    if not all(before.values()):raise RuntimeError("Expected existing services not all active")
    watchdog="starlight-llm-bench-restore-"+uuid.uuid4().hex[:7]
    watchdog_cmd=["systemd-run","--user",f"--unit={watchdog}","--on-active=9m30s",
                  "/usr/bin/systemctl","--user","start",SERVICE]
    subprocess.run(watchdog_cmd,timeout=10,check=True)
    signal.signal(signal.SIGTERM,stop_signal)
    signal.signal(signal.SIGINT,stop_signal)
    data=dict(before=before,profiles={},done=False,restored=False)
    def save():
        draft=SUMMARY.with_suffix(".new")
        draft.write_text(json.dumps(data,indent=2)+"\n");draft.replace(SUMMARY)
    try:
        idle()
        manager("stop",SERVICE)
        end=time.monotonic()+535
        data["stopped_default"]=True
        save()
        for name,spec in (("lfm3-qad",False),("lfm3-dspark",True)):
            if pid(SERVICE)>0 or end-time.monotonic()<25:break
            alias=name
            file=MODEL_DIR/"LFM3-1.7B-QAD-Q4_0.gguf"
            argv=[LLM,"-m",str(file),"--host","127.0.0.1","--port","18081","--alias",alias,
                  "-c","8192","-np","1","-ngl","99","-b","512","-ub","128","-fa","on","-t","2","--jinja"]
            flags=(["--spec-type","draft-dspark","-md",str(MODEL_DIR/"LFM3-1.7B-DSpark-Q8_0.gguf"),
                    "--spec-draft-n-max","4","--spec-draft-n-min","0","--spec-draft-ngl","99"]
                   if spec else ["--spec-type","none"])
            dest=P/f"llm-{name}-20261212"
            row={"speculation":flags,"ctx":8192,"slots":1}
            data["profiles"][name]=row
            with dest.with_suffix(".server.log").open("x") as serverlog:
                server=subprocess.Popen(argv+flags,stdout=serverlog,stderr=subprocess.STDOUT)
                stop=threading.Event()
                mem=threading.Thread(target=sample_mem,args=(server.pid,stop,row),daemon=True)
                mem.start()
                try:
                    if not loop_until(30,lambda: request(BASE,"/health").get("status")=="ok"):
                        row["error"]="Candidate did not start; check server log"
                        continue
                    row["api_exit"]=run_stage([sys.executable,"scripts/benchmark_local_llms.py","--base",BASE+"/v1",
                        "--model",alias,"--profile",name,"--report",str(dest.with_suffix(".json")),
                        "--require-context","--runtime-note","CUDA, one 8192-token slot, flash attention on, 2 CPU threads."],
                        dest.with_suffix(".log"),85,server,end)
                    if row["api_exit"]!=0:continue
                    row["workflow_exit"]=run_stage([sys.executable,"scripts/benchmark_starlight_workflows.py",
                        "--base",BASE+"/v1","--model",alias,
                        "--report",str(P/f"starlight-llm-bench-{name}-workflows-20261212.json"),
                        "--deadline","135"],dest.with_suffix(".workflows.log"),155,server,end)
                except Exception as exc:
                    row["error"]=str(exc)
                finally:
                    stop.set();mem.join(timeout=3);shutdown(server);save()
    finally:
        try:
            if pid(SERVICE)==0:manager("start",SERVICE)
            data["restored"]=loop_until(35,lambda:request(LIVE,"/health").get("status")=="ok")
            data["after"]={unit:pid(unit) for unit in (SERVICE,*KEEP)}
            data["speech_processes_unchanged"]=all(data["after"][k]==before[k] for k in KEEP)
            if data["restored"]:
                manager("stop",watchdog+".timer",check=False)
        finally:
            data["done"]=True
            save()

if __name__=="__main__":main()
