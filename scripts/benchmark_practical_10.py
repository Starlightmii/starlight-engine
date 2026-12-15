"""Two local models, ten practical actions each; independent browser and workspace evidence."""
from __future__ import annotations
import argparse, json, os, secrets, signal, subprocess, sys, tempfile, time, uuid
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import compare_music_players_live as live
import test_gemini_minicpm_dspark as ds
import benchmark_starlight_50_matched as fifty
import eval_agent_workflows as ea
from desktop import applications, browser as browser_tool, native
from brain import provider, universal, self_control

ROOT=live.ROOT
OUT=ROOT/"reports/starlight-practical-10-20261212"
BASE=live.ops.LIVE+"/v1"
HOST="https://example.org"
PREFIX="/starlight-practical/"
ALPHA=HOST+PREFIX+"alpha"
BETA=HOST+PREFIX+"beta"
FIXTURES={
 ALPHA: '<!doctype html><title>Orbit Alpha</title><h1>Orbit Alpha</h1><p>Beacon code: COBALT 318</p><a href="/starlight-practical/beta">Next station</a>',
 BETA: '<!doctype html><title>Orbit Beta</title><h1>Orbit Beta</h1><p>Beacon code: IVORY 642</p><a href="/starlight-practical/alpha">First station</a>',
}
CASES=(
 ("browser-open-read",f"Open {ALPHA} in the managed Chromium browser. Read the page and tell me the beacon code exactly.",False),
 ("browser-click",f"Open {ALPHA} in the managed Chromium browser and click the visible link called Next station. Tell me which station is open.",False),
 ("browser-history",f"In the managed Chromium browser, open {ALPHA}, then navigate to {BETA} in the same tab. Use browser history Back once and report the page title.",False),
 ("browser-tabs",f"In the managed Chromium browser open {ALPHA}, open {BETA} in a new tab, then switch back to tab 1 without closing either tab.",False),
 ("random-youtube", "Play a random song on YouTube in Chrome. Start playback, not just a search. Only confirm playback if you can verify it.",True),
)

class FixtureSession(browser_tool.ManagedBrowser):
    """Use real Chromium on an offline two-page fixture, never an existing user profile."""
    def __init__(self):super().__init__(headless=True)
    def _route(self,route):
        html=FIXTURES.get(route.request.url)
        if html and route.request.method=="GET":
            route.fulfill(status=200,content_type="text/html; charset=utf-8",body=html)
        else:route.abort()

def inspect_fixture(session):
    if not session.context or not session.page:return {}
    return dict(url=session.page.url,title=session.page.title(),
                body=session.page.locator("body").inner_text(timeout=3500)[:250],
                tabs=[p.url for p in session.context.pages])

class PrivateMedia:
    """One temporary Chromium window/profile; independent video clock evidence."""
    def __init__(self,track):
        self.track=track;self.pw=None;self.browser=None;self.page=None
        self.evidence={"browser":"Chromium","muted":True,"video_id":track,"playback_verified":False}
    def open(self,action,value,browser=""):
        u=urlsplit(value)
        if action!="open" or u.scheme!="https" or u.hostname!="www.youtube.com" or u.path!="/watch" or parse_qs(u.query).get("v",[""])[0]!=self.track:
            return {"error":"Only the selected public test video is allowed"}
        if self.page:return {"error":"Only one test video launch is allowed"}
        from playwright.sync_api import sync_playwright
        self.pw=sync_playwright().start()
        self.browser=self.pw.chromium.launch(executable_path="/usr/bin/chromium",
             headless=not bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")),
             chromium_sandbox=True,args=["--mute-audio","--disable-sync","--no-first-run"])
        c=self.browser.new_context(accept_downloads=False,service_workers="block")
        self.page=c.new_page()
        try:self.page.goto(value,wait_until="domcontentloaded",timeout=10500)
        except Exception as e:
            self.evidence["navigation_note"]=type(e).__name__
        self.evidence["opened_url"]=self.page.url
        return {"status":"opened_request","browser":"Chromium","website":"YouTube"}
    def matching(self,video_id,browser,deadline=None):
        if not self.page:return None
        u=urlsplit(self.page.url)
        if u.hostname=="www.youtube.com" and parse_qs(u.query).get("v",[""])[0]==video_id:
            return "isolated-chromium-media"
        return None
    def verified(self,player,deadline=None):
        if player!="isolated-chromium-media" or not self.page:return False
        fixed="""() => {
            const v=document.querySelector('video.html5-main-video') || document.querySelector('video');
            return v ? {pos:v.currentTime, paused:v.paused, ended:v.ended,
                        ad:!!document.querySelector('.ad-showing'), ready:v.readyState} : null;
        }"""
        try:
            before=self.page.evaluate(fixed)
            if not before:
                self.evidence["blocked_view"]=self.page.title()[:90]
                return False
            if before["paused"] and not self.evidence.get("clicked_play"):
                play=self.page.locator("button.ytp-play-button")
                if play.count()==1 and play.is_visible():
                    self.evidence["clicked_play"]=True
                    play.click(timeout=900)
            cut=min(deadline or time.monotonic()+2,time.monotonic()+2.5)
            last=None
            while time.monotonic()<cut:
                now=self.page.evaluate(fixed)
                if now and not now["paused"] and not now["ended"] and not now["ad"] and now["ready"]>=2:
                    if last is not None and now["pos"]-last>=.25:
                        self.evidence.update(playback_verified=True,media_seconds_before=round(last,3),
                                             media_seconds_after=round(now["pos"],3))
                        return True
                    if last is None or now["pos"]<last:last=now["pos"]
                else:last=None
                time.sleep(.16)
        except Exception as e:self.evidence["player_note"]=type(e).__name__
        return False
    def close(self):
        if self.browser:self.browser.close()
        if self.pw:self.pw.stop()

def browser_case(case,model,track):
    name,prompt,is_media=case
    session=FixtureSession()
    media=PrivateMedia(track)
    actions=[]
    answer="";error=None;evidence={};began=time.monotonic()
    model_provider=provider.Provider("local",BASE,model,context=ds.CTX,bundled=True)
    actual_execute=universal.execute
    actual_youtube=native.youtube
    def disabled(*_,**__):
        return {"error":"Outside this isolated browser test."}
    def scoped_youtube(query="",browser=""):
        # Also scopes any deterministic voice shortcut that bypasses the model's tool call.
        if not is_media or native.normalize_media_query(query) not in ("","random song"):
            return disabled()
        if browser not in ("chrome","chromium",""):
            return disabled()
        if not any(t=="play_media" for t,_ in actions):actions.append(("play_media","shortcut"))
        try:
            with patch.object(native.secrets,"choice",lambda _:track):
                return actual_youtube(query,browser)
        finally:
            try:media.close()
            except Exception:pass
    def allowed(tool,args,*rest,**kw):
        verb=args.get("action","") if isinstance(args,dict) else ""
        value=args.get("value","") if isinstance(args,dict) else ""
        actions.append((tool,verb))
        if is_media and tool=="play_media":
            a=universal.canonical_args(tool,args)
            if a.get("source")!="youtube" or a.get("query") not in ("","random song"):
                return {"error":"Please use the requested random YouTube song, without naming a specific track."}
            if a.get("browser") not in ("chrome","chromium",None,""):
                return {"error":"Use the requested Chromium browser."}
            return actual_execute(tool,args,*rest,approved=True)
        if not is_media and tool=="browser":
            if verb in ("open","new tab") and value and value not in FIXTURES:
                return {"error":"Only the two supplied test pages are available."}
            if verb not in {"open","new tab","tab","back","forward","reload","read","links","click","tabs","status","scroll"}:
                return {"error":"This action is outside the isolated browser test."}
            return actual_execute(tool,args,*rest,approved=True)
        return {"error":"This case can only use its scoped browser or playback tool."}
    with tempfile.TemporaryDirectory(prefix="starlight-practical-") as td:
        area=Path(td)
        for n in ("data","state","config"):(area/n).mkdir()
        env={"XDG_DATA_HOME":str(area/"data"),"XDG_STATE_HOME":str(area/"state"),
             "XDG_CONFIG_HOME":str(area/"config"),"STARLIGHT_AGENT_MODE":"universal"}
        with patch.dict(os.environ,env),patch.object(browser_tool,"_session",session),\
             patch.object(provider,"configured",lambda _:model_provider),patch.object(universal,"execute",allowed),\
             patch.object(self_control,"_MODE_CACHE",None),patch.object(universal,"MAX_SECONDS",32 if is_media else 28), \
             patch.object(native,"open_web",media.open if is_media else disabled), \
             patch.object(native,"youtube",scoped_youtube),patch.object(native,"media",disabled), \
             patch.object(native,"_youtube_player",media.matching),patch.object(native,"_play_youtube_player",media.verified), \
             patch.object(applications,"launch",disabled),patch.object(applications,"close",disabled):
            try:answer=ea.voice_api_chat(prompt,area,32 if is_media else 28)
            except Exception as e:error=f"{type(e).__name__}: {str(e)[:160]}"
            finally:
                if is_media:
                    evidence=dict(media.evidence)
                else:
                    try:evidence=browser_tool._pool.submit(inspect_fixture,session).result(timeout=6)
                    except Exception as e:error=error or type(e).__name__
                    finally:
                        try:browser_tool._pool.submit(session.close).result(timeout=6)
                        except Exception:pass
    got={v for (tool,v) in actions if tool=="browser"}
    verdict=(
        ("open" in got and "read" in got and evidence.get("url")==ALPHA and "COBALT 318" in answer)
        if name=="browser-open-read" else
        ("click" in got and evidence.get("url")==BETA and evidence.get("title")=="Orbit Beta")
        if name=="browser-click" else
        ("back" in got and evidence.get("url")==ALPHA and evidence.get("title")=="Orbit Alpha")
        if name=="browser-history" else
        ({"new tab","tab"}.issubset(got) and evidence.get("url")==ALPHA and sorted(evidence.get("tabs",[]))==[ALPHA,BETA])
        if name=="browser-tabs" else
        (any(t=="play_media" for t,_ in actions) and bool(evidence.get("playback_verified")))
    )
    return dict(id=name,kind="media" if is_media else "browser",passed=bool(verdict),answer=answer[:380],
                actions=actions,evidence=evidence,seconds=round(time.monotonic()-began,3),error=error)

def worker(name,model,track):
    import practical_file_cases
    rows=[]
    p=OUT/f"{name}.json"
    def emit(row):
        rows.append(row)
        fifty.atomic(p,dict(profile=name,model=model,completed=len(rows),total=10,
                            passed=sum(bool(a["passed"]) for a in rows),cases=rows))
        print(name,len(rows),row.get("id"),row.get("passed"),flush=True)
    for case in CASES:emit(browser_case(case,model,track))
    practical_file_cases.run_cases(BASE,model,emit)

def main():
    a=argparse.ArgumentParser()
    a.add_argument("--worker",nargs=3)
    args=a.parse_args()
    if args.worker:
        def ended(*_):raise KeyboardInterrupt("Test worker stopped")
        signal.signal(signal.SIGTERM,ended)
        worker(*args.worker);return
    import practical_file_cases
    assert not live.OVERRIDE.exists() and not live.OVERRIDE.is_symlink()
    assert not ds.RESULT.exists() and ds.weights.valid(ds.DRAFT)
    mini=fifty.replace_context(fifty.exec_from(live.CONFIG/"52-manual-minicpm-32k.conf","# Manual MiniCPM test hold"))
    lfm=fifty.replace_context(fifty.exec_from(live.CONFIG/"51-manual-lfm3-16k.conf","# Manual LFM3 32K maximum-thinking hold"))
    assert ds.wait_ctx(32768)>0
    lfm+=" -ctk q8_0 -ctv q8_0 --spec-draft-type-k q8_0 --spec-draft-type-v q8_0"
    mini=mini.replace("--spec-type none",f'-md "{ds.DRAFT}" --spec-type draft-dspark --spec-draft-n-max 7 --spec-draft-n-min 0 --spec-draft-ngl 99')
    mini+=" --spec-draft-type-k q8_0 --spec-draft-type-v q8_0"
    fifty.wf.runner.isolation_probe()
    assert live.ops.loop_until(25,live.ready_for_reload),"Live LLM or TTS is busy"
    OUT.mkdir(exist_ok=False)
    track=secrets.choice(native._FRESH_MUSIC_VIDEOS)
    speech={u:live.ops.pid(u) for u in live.ops.KEEP}
    state=dict(done=False,restored=False,ctx=ds.CTX,ep=live.ops.LIVE,profiles={},track=track,speech_before=speech)
    def save():fifty.atomic(OUT/"status.json",state)
    token=uuid.uuid4().hex[:12];timer="starlight-practical-restore-"+token
    save()
    subprocess.run(["systemd-run","--user",f"--unit={timer}","--on-active=12m",sys.executable,
                   str(ROOT/"scripts/compare_music_players_live.py"),"--restore",token],check=True,timeout=15)
    def stop(*_):raise KeyboardInterrupt("Evaluation stopped")
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    import threading
    deadline=time.monotonic()+650
    try:
        for name,alias,cmd in (("lfm3-dspark",live.LFM,lfm),("minicpm-dspark",live.MINI,mini)):
            if time.monotonic()+30>deadline or not live.ops.loop_until(25,live.ready_for_reload):
                raise RuntimeError("Live model/TTS is busy or no more test time")
            pid=ds.install_trial(token,cmd,alias)
            row={"pid":pid};state["profiles"][name]=row;save()
            sample_stop=threading.Event()
            sampler=threading.Thread(target=live.ops.sample_mem,args=(pid,sample_stop,row),daemon=True);sampler.start()
            with (OUT/f"{name}.log").open("x") as log:
                proc=subprocess.Popen(["dbus-run-session","--",sys.executable,str(Path(__file__).resolve()),"--worker",name,alias,track],
                    stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
                try:
                    until=min(deadline,time.monotonic()+285)
                    while proc.poll() is None:
                        if time.monotonic()>until:raise RuntimeError("Practical worker timed out")
                        if live.ops.pid(live.ops.SERVICE)!=pid:raise RuntimeError("Live service changed")
                        if row.get("minimum_gpu_free_mib",512)<85:raise RuntimeError("GPU headroom below 85 MiB")
                        time.sleep(1)
                    row["exit"]=proc.returncode
                except Exception as e:row["stop_reason"]=str(e)
                finally:
                    if proc.poll() is None:
                        try:os.killpg(proc.pid,signal.SIGTERM);proc.wait(timeout=12)
                        except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait(timeout=5)
                        except ProcessLookupError:pass
                    sample_stop.set();sampler.join(3)
            p=OUT/f"{name}.json"
            if p.exists():
                j=json.loads(p.read_text())
                row.update(completed=j["completed"],passed=j["passed"],
                           cases={a.get("id","?"):bool(a["passed"]) for a in j["cases"]})
            row.update(ds.draft_stats(pid));save()
    except Exception as e:
        state["error"]=f"{type(e).__name__}: {e}"
    finally:
        try:
            try:live.restore(token)
            except Exception as e:state["restore_note"]=f"{type(e).__name__}: {e}"
            state["active_pid"]=ds.wait_ctx(32768);state["restored"]=True
            state["speech_unchanged"]=speech=={u:live.ops.pid(u) for u in live.ops.KEEP}
            subprocess.run(["systemctl","--user","stop",timer+".timer"],check=False,timeout=10)
        finally:state["done"]=True;save()

if __name__=="__main__":main()

