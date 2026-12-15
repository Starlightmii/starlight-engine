"""Check and compare MiniCPM DSpark on the existing Starlight service only."""
from __future__ import annotations
import hashlib, json, os, re, shutil, signal, subprocess, sys, tempfile, threading, time, uuid
from pathlib import Path
import benchmark_local_llms as bench
from benchmark_lfm3_voice_modes import make_invoke
import compare_music_players_live as ops
import download_minicpm_dspark as weights

ROOT=ops.ROOT
PORT=ops.ops.LIVE
BASE=PORT+"/v1"
SOURCE=ops.CONFIG/"52-manual-minicpm-32k.conf"
TEST=ops.CONFIG/"60-live-music-player-test.conf"
RESULT=ops.CONFIG/"53-manual-minicpm-dspark-12k.conf"
REPORT=ROOT/"reports/minicpm-dspark-comparison-20261212.json"
MODEL=ops.MINI
DRAFT=weights.DEST/weights.NAME
CTX=12288

def stage():
    if weights.valid(DRAFT):return
    if DRAFT.exists() or DRAFT.is_symlink():raise RuntimeError("Unexpected destination already exists")
    ext=Path("/run/media/starlight/Data Storage/Models")/weights.NAME
    if not weights.valid(ext):raise RuntimeError(f"Verified {weights.NAME} is not present yet")
    if shutil.disk_usage(DRAFT.parent).free<2*1024**3+ext.stat().st_size:
        raise RuntimeError("Preserve 2 GiB root disk space")
    with tempfile.NamedTemporaryFile(dir=DRAFT.parent,prefix=".verified-minicpm-",delete=False) as f:
        candidate=Path(f.name)
        try:
            with ext.open("rb") as src:shutil.copyfileobj(src,f)
            f.flush();os.fsync(f.fileno())
            if not weights.valid(candidate):raise RuntimeError("Draft copy hash mismatch")
            os.link(candidate,DRAFT)
        finally:candidate.unlink()
    print("MiniCPM draft GGUF SHA-256 verified",flush=True)

def wait_ctx(ctx,model=MODEL):
    def predicate():
        return (ops.ops.request(PORT,"/health",timeout=4).get("status")=="ok" and
                ops.m.http(PORT,"/v1/models")["data"][0]["id"]==model and
                ops.m.http(PORT,"/props")["default_generation_settings"]["n_ctx"]==ctx)
    if not ops.ops.loop_until(38,predicate):
        raise RuntimeError(f"{model} did not become ready with context {ctx}")
    return ops.ops.pid(ops.ops.SERVICE)

def install_trial(token,command,model):
    if TEST.is_symlink() or TEST.exists() and not ops.owned(token):raise RuntimeError("Unrelated test override exists")
    payload=(f"# Music player comparison {token}\n[Unit]\n"
             "Description=MiniCPM Gemini setup A/B (Starlight llama-server)\n"
             f"[Service]\nExecStart=\nExecStart={command}\n")
    with tempfile.NamedTemporaryFile(mode="w",dir=ops.CONFIG,prefix=".mini-dspark-",delete=False) as f:
        f.write(payload);f.flush();os.fsync(f.fileno());temp=Path(f.name)
    temp.replace(TEST)
    ops.manager("daemon-reload");ops.manager("restart",ops.ops.SERVICE)
    return wait_ctx(CTX,model)

def summarize(j):
    s=j["summary"]
    a=s["phases"]["plain_answer"]
    return dict(score=s["n_cases_passed"],count=s["n_cases_completed"],tool=s["tool_followup_passed"],
                first_text=a["ttfc_s"],text_completion=a["e2e_s"],decode=a["decode_tps"]["llama_server"],
                transport_errors=s["transport_errors"],by_family=s["by_family"])

def draft_stats(pid):
    log=subprocess.check_output(["journalctl","--user","-u",ops.ops.SERVICE,f"_PID={pid}","--no-pager"],text=True,timeout=10)
    pairs=re.findall(r"draft acceptance = [\d.]+ \(\s*(\d+) accepted /\s*(\d+) generated\)",log)
    return dict(draft_tokens_accepted=sum(int(a) for a,_ in pairs),draft_tokens_generated=sum(int(b) for _,b in pairs),
                turns_with_drafts=len(pairs))

def main():
    stage()
    assert SOURCE.is_file() and not SOURCE.is_symlink() and not TEST.exists() and not TEST.is_symlink()
    assert not RESULT.exists() and not RESULT.is_symlink() and not REPORT.exists()
    body=SOURCE.read_text()
    assert body.startswith("# Manual MiniCPM test hold, requested by operator.\n")
    cli=[s.split("=",1)[1] for s in body.splitlines() if s.startswith("ExecStart=/usr/bin/llama-server ")]
    assert len(cli)==1 and "-c 32768" in cli[0] and "--spec-type none" in cli[0]
    assert "--min-p 0.0" in cli[0] and "-ctk q8_0 -ctv q8_0" in cli[0]
    base=cli[0].replace("-c 32768","-c 12288")
    draft=base.replace("--spec-type none",f'-md "{DRAFT}" --spec-type draft-dspark --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-draft-ngl 99')
    lfm_config=ops.CONFIG/"51-manual-lfm3-16k.conf"
    assert lfm_config.is_file() and not lfm_config.is_symlink()
    lines=[s.split("=",1)[1] for s in lfm_config.read_text().splitlines() if s.startswith("ExecStart=/usr/bin/llama-server ")]
    assert len(lines)==1 and "-c 32768" in lines[0] and "draft-dspark" in lines[0]
    lfm=lines[0].replace("-c 32768","-c 12288 -ctk q8_0 -ctv q8_0")
    orig=wait_ctx(32768)
    if not ops.ops.loop_until(20,ops.ready_for_reload):raise RuntimeError("Live model or TTS is busy; no changes made")
    speech={u:ops.ops.pid(u) for u in ops.ops.KEEP}
    assert all(speech.values())
    token=uuid.uuid4().hex[:12]; timer=f"starlight-minicpm-trial-restore-{token}"
    info=dict(done=False,endpoint=PORT,ctx=CTX,starting_pid=orig,profiles={},speech_before=speech)
    def save():
        temp=REPORT.with_suffix(".new");temp.write_text(json.dumps(info,indent=2)+"\n");temp.replace(REPORT)
    save()
    subprocess.run(["systemd-run","--user",f"--unit={timer}","--on-active=7m",sys.executable,
                    str(ROOT/"scripts/compare_music_players_live.py"),"--restore",token],check=True,timeout=14)
    def quit_(*_):raise KeyboardInterrupt("Interrupted; restoring previous settings")
    signal.signal(signal.SIGTERM,quit_);signal.signal(signal.SIGINT,quit_)
    promoted=False
    try:
        for name,cmd,model in (("baseline",base,MODEL),("lfm3-dspark",lfm,ops.LFM),("dspark",draft,MODEL)):
            if not ops.ops.loop_until(20,ops.ready_for_reload):raise RuntimeError("Model busy; test ended")
            pid=install_trial(token,cmd,model)
            row=dict(pid=pid);info["profiles"][name]=row;save()
            stop=threading.Event()
            probe=threading.Thread(target=ops.ops.sample_mem,args=(pid,stop,row),daemon=True);probe.start()
            try:
                bench.invoke=make_invoke(False,False)
                out=ROOT/"reports"/f"minicpm-12k-{name}-detail-20261212.json"
                if out.exists():raise RuntimeError("A detailed result already exists")
                j=bench.run(BASE,model,f"matched-12k-{name}",out,10,
                            f"Matched CUDA 12288 single slot Q8 KV; explicit thinking off; profile: {name}",False)
                row.update(summarize(j))
                if name in ("dspark","lfm3-dspark"):row.update(draft_stats(pid))
                print(name,row,flush=True)
            finally:
                stop.set();probe.join(3);save()
        b=info["profiles"]["baseline"]; a=info["profiles"]["dspark"]
        suitable=(a.get("draft_tokens_accepted",0)>0 and a.get("transport_errors",1)==0
                  and a.get("minimum_gpu_free_mib",0)>=400
                  and a.get("decode",{}).get("median",0)>b.get("decode",{}).get("median",9999))
        if suitable:
            # Promote the already-running exact same configuration; no extra restart.
            # A very short gap between creating the stable override and removing the trial.
            content=("# Manual MiniCPM 12K DSpark hold; verified Starlight trial.\n"
                     "[Unit]\nDescription=Starlight MiniCPM DSpark 12K\n"
                     f"[Service]\nExecStart=\nExecStart={draft}\n")
            with RESULT.open("x") as f:f.write(content);f.flush();os.fsync(f.fileno())
            if not ops.owned(token):raise RuntimeError("Trial override identity changed")
            TEST.unlink();ops.manager("daemon-reload")
            promoted=True
    except Exception as e:
        info["error"]=f"{type(e).__name__}: {e}"
    finally:
        try:
            if not promoted:
                if RESULT.is_file() and not RESULT.is_symlink() and RESULT.read_text().startswith("# Manual MiniCPM 12K DSpark hold; verified Starlight trial.\n"):
                    RESULT.unlink()
                if not ops.restore(token):
                    ops.manager("daemon-reload");ops.manager("restart",ops.ops.SERVICE)
            current=wait_ctx(CTX if promoted else 32768)
            info.update(active_pid=current,active_ctx=CTX if promoted else 32768,dspark_kept=promoted)
            info["speech_unchanged"]=speech=={u:ops.ops.pid(u) for u in ops.ops.KEEP}
            subprocess.run(["systemctl","--user","stop",timer+".timer"],check=False,timeout=10)
        finally:
            info["done"]=True;save()

if __name__=="__main__":main()

