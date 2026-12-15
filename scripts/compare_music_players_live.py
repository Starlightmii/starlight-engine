"""Temporarily retune the single existing Starlight llama-server, test, restore."""
from __future__ import annotations
import argparse, hashlib, json, os, re, signal, subprocess, sys, tempfile, time, uuid
from pathlib import Path
import compare_music_player_models as m
import run_starlight_llm_candidates as ops

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"reports/music-player-live-16k-20261212"
CONFIG=Path.home()/".config/systemd/user/starlight-llm.service.d"
NORMAL=CONFIG/"40-lfm3-dspark.conf"
OVERRIDE=CONFIG/"60-live-music-player-test.conf"
LFM="moonlight-lfm3-1.7b"
MINI="moonlight-minicpm5-2b"

def manager(*args):
    return subprocess.run(["systemctl","--user",*args],check=True,timeout=25,
                          text=True,capture_output=True)

def owned(key):
    if OVERRIDE.is_symlink():return False
    try:return OVERRIDE.read_text().splitlines()[0]==f"# Music player comparison {key}"
    except (OSError,IndexError):return False

def restore(key):
    if not owned(key):
        if OVERRIDE.exists() or OVERRIDE.is_symlink():
            raise RuntimeError("Override ownership changed; not removing it")
        return False
    OVERRIDE.unlink()
    manager("daemon-reload")
    manager("restart",ops.SERVICE)
    return True

def deploy(key,alias,command):
    if OVERRIDE.is_symlink() or OVERRIDE.exists() and not owned(key):
        raise RuntimeError("Unrelated override exists")
    lines=(f"# Music player comparison {key}\n[Unit]\n"
           f"Description=Starlight llama-server 16K maximum-thinking test ({alias})\n"
           f"[Service]\nExecStart=\nExecStart={command}\n")
    with tempfile.NamedTemporaryFile(mode="w",prefix=".music-",dir=CONFIG,delete=False) as f:
        f.write(lines);f.flush();os.fsync(f.fileno());temp=Path(f.name)
    temp.replace(OVERRIDE)
    manager("daemon-reload")
    manager("restart",ops.SERVICE)
    if not ops.loop_until(40,lambda:ops.request(ops.LIVE,"/health").get("status")=="ok"):
        raise RuntimeError(f"{alias} did not become healthy")
    pid=ops.pid(ops.SERVICE)
    props=m.http(ops.LIVE,"/props",timeout=8)
    ctx=props["default_generation_settings"]["n_ctx"]
    assert ctx==16384,ctx
    assert alias in [x["id"] for x in m.http(ops.LIVE,"/v1/models")["data"]]
    print(f"Verified live port 8081: {alias}, {ctx} context, PID {pid}",flush=True)
    return pid

def ready_for_reload():
    try:
        slots=ops.request(ops.LIVE,"/slots",timeout=5)
        tts=ops.request("http://127.0.0.1:9880","/health",timeout=6)
        return bool(slots and not any(x.get("is_processing",True) for x in slots)
                    and not tts.get("playback",{}).get("busy",True))
    except (OSError,ValueError):return False

def benchmark(alias,who,sampling):
    body={"model":alias,"messages":[{"role":"user","content":m.PROMPT}],
          "chat_template_kwargs":{"enable_thinking":True},"seed":61703,
          "max_tokens":15872,"cache_prompt":False,"stream":False,**sampling}
    start=time.monotonic()
    j=m.http(ops.LIVE,"/v1/chat/completions",body,timeout=330)
    ch=j["choices"][0];msg=ch["message"]
    content=msg.get("content") or ""
    # Deliver only the visible answer. Never save or print the reasoning trace.
    if "<think>" in content:
        content=re.sub(r"<think>.*?</think>","",content,flags=re.S)
        if "<think>" in content:content=content.split("<think>",1)[0]
    if content:
        (OUT/f"{who}-final.txt").write_text(content,encoding="utf-8")
    matches=re.findall(r"<!doctype\s+html\b.*?</html\s*>",content,re.I|re.S)
    html=matches[0] if matches else ""
    if html:
        (OUT/f"{who}-music-player.html").write_text(html,encoding="utf-8")
    usage=j.get("usage",{})
    return dict(model=j["model"],finish=ch["finish_reason"],seconds=round(time.monotonic()-start,2),
                usage=usage,document_bytes=len(html.encode()),
                sha256=hashlib.sha256(html.encode()).hexdigest() if html else None,
                complete_documents=len(matches),sampling=sampling,
                visible_bytes=len(content.encode()))

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--restore",metavar="RUN_KEY")
    args=ap.parse_args()
    if args.restore:
        restore(args.restore);return
    if OVERRIDE.exists() or OVERRIDE.is_symlink():raise RuntimeError("Prior test override exists")
    if not ops.loop_until(35,ready_for_reload):raise RuntimeError("LLM or TTS is busy; service not changed")
    live=NORMAL.read_text()
    lines=[s.split("=",1)[1] for s in live.splitlines() if s.startswith("ExecStart=/usr/bin/llama-server ")]
    assert len(lines)==1 and "--reasoning-budget 32 " in lines[0]
    lf=(lines[0].replace("--reasoning auto ","--reasoning on ")
                .replace("--reasoning-budget 32 ","--reasoning-budget -1 ")
        +" -c 16384 --no-context-shift")
    model=ROOT/"models/MiniCPM5-2B-Q4_K_M.gguf"
    if not model.is_file():raise RuntimeError("MiniCPM weights missing")
    mini=(f'/usr/bin/llama-server -m "{model}" --host 127.0.0.1 --port 8081 '
          f'--alias {MINI},{LFM} -ngl 99 -c 16384 -np 1 -b 512 -ub 128 -fa on -ctk q8_0 -ctv q8_0 '
          '--no-context-shift --jinja --spec-type none --reasoning on --reasoning-format deepseek '
          '--reasoning-budget -1 --temp 1.0 --top-p 0.95 --min-p 0.0 --repeat-penalty 1.05 -t 2 -tb 4')
    # Check persisted service remains LFM3 and only the approved unit is restarted.
    assert LFM in [x["id"] for x in m.http(ops.LIVE,"/v1/models")["data"]]
    speech={u:ops.pid(u) for u in ops.KEEP}
    assert all(speech.values())
    OUT.mkdir(exist_ok=False)
    (OUT/"same-prompt.txt").write_text(m.PROMPT+"\n",encoding="utf-8")
    data=dict(done=False,restored=False,speech_before=speech,ctx=16384,thinking_budget=-1,total_tokens=15872,
              prompt_sha256=hashlib.sha256(m.PROMPT.encode()).hexdigest(),profiles={},endpoint=ops.LIVE)
    def save():
        temp=OUT/"status.tmp";temp.write_text(json.dumps(data,indent=2)+"\n");temp.replace(OUT/"status.json")
    key=uuid.uuid4().hex[:12]
    timer="starlight-live-test-restore-"+key
    save()
    subprocess.run(["systemd-run","--user",f"--unit={timer}","--on-active=13m",
                    sys.executable,str(Path(__file__).resolve()),"--restore",key],
                   check=True,timeout=16)
    def interrupted(*_):
        raise KeyboardInterrupt("Run interrupted; restoring existing LFM configuration")
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGINT,interrupted)
    try:
        for alias,who,cmd,opts in [
            (LFM,"lfm3-dspark",lf,dict(temperature=.1,top_k=50,top_p=1.,min_p=0.,repeat_penalty=1.1)),
            (MINI,"minicpm",mini,dict(temperature=1.,top_k=0,top_p=.95,min_p=0.,repeat_penalty=1.05)),
        ]:
            row={};data["profiles"][who]=row
            try:
                if not ops.loop_until(35,ready_for_reload):raise RuntimeError("Existing LLM or TTS is busy")
                row["pid"]=deploy(key,alias,cmd);save()
                row.update(benchmark(alias,who,opts))
                print(who,json.dumps(row),flush=True)
            except Exception as e:
                row["error"]=str(e);print(who,type(e).__name__,str(e),flush=True)
            finally:save()
    finally:
        try:
            restore(key)
            data["restored"]=ops.loop_until(40,lambda:
                ops.request(ops.LIVE,"/health").get("status")=="ok"
                and LFM in [x["id"] for x in m.http(ops.LIVE,"/v1/models")["data"]]
                and m.http(ops.LIVE,"/props")["default_generation_settings"]["n_ctx"]==8192)
            data["speech_after"]={u:ops.pid(u) for u in ops.KEEP}
            data["speech_unchanged"]=data["speech_after"]==speech
            if data["restored"]:
                subprocess.run(["systemctl","--user","stop",timer+".timer"],check=False,timeout=10)
        finally:
            data["done"]=True;save()
            print("Test complete; original LFM restored:",data["restored"],flush=True)

if __name__=="__main__":main()

