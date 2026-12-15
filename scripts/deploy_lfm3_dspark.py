"""Select the locally provisioned LFM3+DSpark model; replace no user files."""
from __future__ import annotations
import hashlib, json, os, subprocess, tempfile, time, urllib.request
from pathlib import Path
import run_starlight_llm_candidates as ops

ROOT=Path(__file__).resolve().parents[1]
ALIAS="moonlight-lfm3-1.7b"
LEGACY="moonlight-minicpm5-2b"
MODEL_DIR=ROOT/"models/starlight-production"
REPORT=ROOT/"reports/starlight-lfm3-deployment-20261212.json"
TARGET=Path.home()/".config/systemd/user/starlight-llm.service.d/40-lfm3-dspark.conf"

def wait_idle():
    # The resident ASR WebSocket can stay open while listening for speech.
    # The approved cutover affects only LLM; never interrupt inference or playback.
    slots=ops.request(ops.LIVE,"/slots",timeout=10)
    if not slots or any(x.get("is_processing",True) for x in slots):
        raise RuntimeError("LLM is answering; cutover deferred")
    tts=ops.request("http://127.0.0.1:9880","/health",timeout=10)
    if tts.get("playback",{}).get("busy",True):
        raise RuntimeError("TTS is playing; cutover deferred")

def main():
    recs=json.loads((ROOT/"reports/starlight-llm-downloads-20261212.json").read_text())
    assert len(recs)==2
    local=[MODEL_DIR/Path(row["file"]).name for row in recs]
    end=time.monotonic()+150
    while not all(f.is_file() for f in local):
        if TARGET.exists() or time.monotonic()>=end:
            raise RuntimeError("Stable weights not ready; no services touched")
        time.sleep(2)
    for f,row in zip(local,recs):
        assert not f.is_symlink() and f.stat().st_size==row["size"]
        with f.open("rb") as fh:
            assert hashlib.file_digest(fh,"sha256").hexdigest()==row["sha256"]
    assert not TARGET.exists() and not TARGET.is_symlink()
    asr_tts={u:ops.pid(u) for u in ops.KEEP}
    assert all(asr_tts.values())
    wait_idle()
    model=MODEL_DIR/"LFM3-1.7B-QAD-Q4_0.gguf"
    draft=MODEL_DIR/"LFM3-1.7B-DSpark-Q8_0.gguf"
    opts=(f'/usr/bin/llama-server -m "{model}" -md "{draft}" --host 127.0.0.1 --port 8081 '
          f'--alias {ALIAS},{LEGACY} -ngl 99 -b 512 -ub 128 -fa on -np 1 --jinja --cache-prompt '
          '--spec-type draft-dspark --spec-draft-n-max 4 --spec-draft-n-min 0 --spec-draft-ngl 99 '
          '--reasoning auto --reasoning-format deepseek --reasoning-budget 32 '
          '--temp 0.1 --top-k 50 --repeat-penalty 1.1 -t 2 -tb 4')
    body=f"# Starlight LFM3 + DSpark; existing MiniCPM unit kept only for manual rollback.\n[Unit]\nDescription=LFM3 1.7B QAD + DSpark LLM Server (llama.cpp CUDA)\n[Service]\nExecStart=\nExecStart={opts}\n"
    base=Path.home()/".config/systemd/user/starlight-llm.service"
    with tempfile.TemporaryDirectory(prefix="starlight-lfm-verify-") as td:
        p=Path(td)/"starlight-llm.service"
        old=base.read_text()
        assert old.count("ExecStart=")==1
        src=old.splitlines(keepends=True)
        start=next(i for i,line in enumerate(src) if line.startswith("ExecStart="))
        stop=start
        while src[stop].rstrip().endswith(chr(92)): stop+=1
        src[start:stop+1]=[f"ExecStart={opts}\n"]
        p.write_text("".join(src))
        subprocess.run(["systemd-analyze","verify","--user","--man=no",p],check=True,timeout=22)
    wait_idle()
    with tempfile.NamedTemporaryFile(mode="w",dir=TARGET.parent,prefix=".lfm3-",delete=False) as staged:
        staged.write(body);staged.flush();os.fsync(staged.fileno())
        tmp=Path(staged.name)
    try: os.link(tmp,TARGET)
    finally: tmp.unlink()
    ops.manager("daemon-reload")
    print("Restarting the LLM service only",flush=True)
    ops.manager("restart",ops.SERVICE)
    if not ops.loop_until(35,lambda:ops.request(ops.LIVE,"/health").get("status")=="ok"):
        raise RuntimeError("LFM3 health did not become ready; MiniCPM not relaunched")
    models=[x["id"] for x in ops.request(ops.LIVE,"/v1/models")["data"]]
    props=ops.request(ops.LIVE,"/props")
    assert ALIAS in models, models
    ctx=props["default_generation_settings"]["n_ctx"]
    assert ctx==8192,ctx
    aliases={}
    for name in (ALIAS,LEGACY):
        payload=dict(model=name,messages=[dict(role="user",content="Reply with only the word READY.")],
                     temperature=0,max_tokens=96,chat_template_kwargs=dict(enable_thinking=False),stream=False)
        req=urllib.request.Request(ops.LIVE+"/v1/chat/completions",json.dumps(payload).encode(),{"Content-Type":"application/json"})
        reply=json.load(urllib.request.urlopen(req,timeout=15))
        msg=reply["choices"][0]["message"]
        assert msg["content"].strip().rstrip(".").upper()=="READY", msg.get("content")
        aliases[name]=reply.get("model")
        print("Local response OK via",name,"served by",reply["model"],flush=True)
    after={u:ops.pid(u) for u in ops.KEEP}
    assert asr_tts==after, (asr_tts,after)
    with REPORT.open("x") as out:
        json.dump(dict(model=ALIAS,aliases=aliases,n_ctx=ctx,speech=after,llm_pid=ops.pid(ops.SERVICE)),out,indent=2)
    print("LFM3 active. Speech processes unchanged.",flush=True)

if __name__=="__main__":
    main()

