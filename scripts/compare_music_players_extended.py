"""16K-context, unlimited-thinking run without disturbing the live LFM3 service."""
from __future__ import annotations
import json,subprocess,time
from pathlib import Path
import compare_music_player_models as m

ROOT=m.ROOT
FIRST=m.OUT
m.OUT=ROOT/"reports/music-player-models-16k-20261212"
m.CONTEXT=16384
m.CONFIG={**m.CONFIG,"n_predict":15872}
BASE="http://127.0.0.1:18084"

def main():
    m.OUT.mkdir(exist_ok=False)
    (m.OUT/"same-prompt.txt").write_text(m.PROMPT+"\n",encoding="utf-8")
    def read_first():
        return json.loads((FIRST/"status.json").read_text()).get("profiles",{})
    deadline=time.monotonic()+480
    while set(read_first())!={"lfm3-dspark","minicpm"}:
        if time.monotonic()>deadline: raise RuntimeError("Waiting for earlier isolated MiniCPM to exit")
        time.sleep(3)
    rows={}
    m.write_status(rows)
    weights=ROOT/"models/starlight-production"
    for name,model,extras in (
        ("lfm3-dspark",weights/"LFM3-1.7B-QAD-Q4_0.gguf",
         ["-md",str(weights/"LFM3-1.7B-DSpark-Q8_0.gguf"),"--spec-draft-device","none",
          "--spec-type","draft-dspark","--spec-draft-ngl","0","--spec-draft-n-max","4","--spec-draft-n-min","0"]),
        ("minicpm",ROOT/"models/MiniCPM5-2B-Q4_K_M.gguf",["--spec-type","none"]),
    ):
        avail=next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:"))
        assert avail>=4*1024**2,"Less than 4 GiB RAM available; wider test not started"
        alias=f"{name}-16k"
        argv=["nice","-n","7","/usr/bin/llama-server","-m",str(model),"--device","none","-ngl","0",
              "--alias",alias,"--host","127.0.0.1","--port","18084","--jinja",
              "--reasoning","on","--reasoning-budget","-1","-c","16384","-np","1","--no-context-shift",
              "-b","512","-ub","128","-t","6","-tb","6","--no-warmup",*extras]
        with (m.OUT/f"{name}-server.log").open("x") as log:
            print("Starting isolated 16K CPU server:",name,flush=True)
            server=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT)
            try:
                deadline=time.monotonic()+120
                while True:
                    if server.poll() is not None or time.monotonic()>=deadline:
                        raise RuntimeError(f"Isolated {name} server did not start; see log")
                    try:
                        if m.http(BASE,"/health",timeout=2).get("status")=="ok":break
                    except (OSError,ValueError):pass
                    time.sleep(1)
                rows[name]=m.run(BASE,name,alias)
                if name=="lfm3-dspark" and not rows[name].get("draft_n"):
                    rows[name]["dspark_verification"]="No draft timings; do not treat as verified DSpark"
            except Exception as e:
                rows[name]={"error":str(e)}
                print(name,type(e).__name__,str(e),flush=True)
            finally:
                server.terminate()
                try:server.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    server.kill();server.wait(timeout=10)
        m.write_status(rows)
    print("Extended comparison complete.",flush=True)

if __name__=="__main__":main()

