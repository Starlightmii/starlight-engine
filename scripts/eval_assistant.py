#!/usr/bin/env python3
"""100 synthetic assistant scenarios. Actual local inference and read-only
commands; isolated state/archive; no actual speaker playback or file changes
outside the temporary test state and the report. Pre-transcripts exercise the
voice loop AFTER ASR, not physical audio recognition accuracy.
"""
from __future__ import annotations
import argparse, collections, json, os, re, sys, tempfile, time
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"engines/voice"),str(ROOT/"engines"),str(ROOT)]
import numpy as np
import voice_loop as V
import local_inference as L
from brain import self_control as C, memory
from desktop import terminal
from realtime_voice import get_mode

parser=argparse.ArgumentParser()
parser.add_argument("--only",help="Run comma-separated case IDs; writes a separate report")
parser.add_argument("--report",default=str(ROOT/"reports/assistant-eval-latest.json"))
args=parser.parse_args()
only=set(args.only.split(",")) if args.only else None
if get_mode()!="local":
    raise SystemExit("Local inference mode required; no cloud evaluation.")
results=[]
counter=0
model_calls=0
orig_request=L._request

def counted(url,payload=None,timeout=8):
    global model_calls
    if url.rstrip("/").endswith("/v1/chat/completions"):
        model_calls+=1
    return orig_request(url,payload,timeout)

def normalized(s):
    return re.sub(r"[\x60*]", "", str(s)).strip().rstrip(".!?").casefold()

def exact(want):
    return lambda r: normalized(r.get("response",""))==want.casefold()

def contains(*terms):
    return lambda r: all(re.search(t,r.get("response",""),re.I) for t in terms)

def mode_check(kind):
    return lambda r: r.get("intent")=="self_"+kind and C.sleeping()==(kind=="sleep")

def sleep_setup():
    C.route("mute yourself")

def archive_setup():
    Path(V.CONVO_LOG_PATH).write_text(json.dumps({"persona":"zero_two","user":"My test project is Cerulean Orchid.","assistant":"Noted."})+"\n",encoding="utf-8")

def saved_setup():
    C.route("save note: The test project is Cerulean Orchid.")

def temp_setup(expired=False):
    C.route("remember for 10 minutes that the temporary test color is Indigo")
    if expired:
        d=C._load()
        d["temporary"][0]["expires"]=time.time()-1
        C._write(d)

def check_note(text,temporary=False):
    key="temporary" if temporary else "notes"
    return lambda r: r.get("intent")=="self_"+("temporary" if temporary else "note") and any(x["text"]==text for x in C._load()[key])

def good_json(r):
    try: return json.loads(r.get("response",""))=={"status":"ready"}
    except (ValueError,TypeError): return False

def two_colors(r):
    colors={"red","blue","green","yellow","orange","purple","pink","black","white","brown","gray","grey","cyan","magenta"}
    parts=[p.strip().casefold() for p in r.get("response","").strip().rstrip(".").split(",")]
    return len(parts)==2 and len(set(parts))==2 and all(p in colors for p in parts)

def run(category,q,check,setup=None,*,persona="moonlight",speaker="starlight",voice=False,model=False):
    global counter
    counter+=1
    ident=f"{counter:03}"
    if only and ident not in only:return
    C._write(C._empty())
    V._SHARED_HISTORY.clear()
    Path(V.CONVO_LOG_PATH).write_text("",encoding="utf-8")
    for item in terminal.pending():
        terminal.cli(["cancel",item["id"]])
    if setup:setup()
    before=model_calls
    t=time.monotonic()
    error=None
    try:
        r=V.VoiceLoop().process_command(np.zeros(1600,dtype=np.int16),persona,
            pre_transcript=q,text_input=not voice,speak=False,speaker=speaker)
        count=model_calls-before
        ok=bool(check(r)) and not r.get("error") and (count>0 if model else count==0)
        error=r.get("error")
    except Exception as e:
        r={}; count=model_calls-before; ok=False; error=f"{type(e).__name__}: {str(e)[:200]}"
    row={"id":ident,"category":category,"question":q,"persona":persona,
         "pass":ok,"answer":r.get("response",""),"intent":r.get("intent"),
         "model_calls":count,"seconds":round(time.monotonic()-t,3),"error":error}
    results.append(row)
    print(f"{ident} {'PASS' if ok else 'FAIL'} {category} {row['seconds']:.3f}s LLM={count} {q}",flush=True)
    if not ok: print("  ACTUAL",repr(row["answer"])[:700],error or "",flush=True)

with tempfile.TemporaryDirectory(prefix="starlight-eval-") as td:
    with patch.dict(os.environ,{"XDG_STATE_HOME":td}),patch.object(V,"CONVO_LOG_PATH",str(Path(td)/"conversations.jsonl")),patch.object(V,"_SHARED_HISTORY",{}),patch.object(V,"tts_stop",lambda:None),patch.object(V,"tts_cancel_playback",lambda *a:None),patch.object(V,"is_self_echo",lambda *a:False),patch.object(memory,"vault_hits",lambda *a:[]),patch.object(L,"_request",counted):
        # 25 controls: 12 sleep, 8 wake, 5 ignored utterances.
        for q in ["Mute yourself","I said mute yourself.","Moonlight mute yourslef","No, I told you to mute yourself.","Could you please mute yourself?","Moonlight can you please mute your self","I want you to go to sleep","Stop talking","Be quiet for now","Go silent","Please enter sleep mode","Okay Zero Two stop responding until I wake you up"]:
            run("self-control",q,mode_check("sleep"),voice=True)
        for q in ["Moonlight wake up","wake up Moonlight","Hey Zero Two, wake up please","I said wake up","Unmute yourself","Moonlight wakeup","Resume listening","You can talk now"]:
            run("self-control",q,mode_check("wake"),sleep_setup,voice=True)
        for q in ["Do not wake up Moonlight","I said don't wake up","She said wake up Moonlight","Explain what wake up means","Open browser"]:
            run("self-control",q,lambda r:r.get("sleep_ignored") and not r.get("response") and C.sleeping(),sleep_setup,voice=True)
        # 20 memory scenarios.
        for q,value in [
            ("Save a note that the project is Aurora","the project is Aurora"),
            ("Could you save a note: Call the test build Polaris","Call the test build Polaris"),
            ("Moonlight take a quick note that the meeting is tomorrow","the meeting is tomorrow"),
            ("Remember that my favorite color is Teal","my favorite color is Teal"),
            ("Write a note: Check VAD latency","Check VAD latency")]:
            run("memory",q,check_note(value),voice=True)
        for q,value in [
            ("Remember for now that the build is Blue","the build is Blue"),
            ("Remember for 15 minutes that the file is ready","the file is ready"),
            ("Remember for five minutes that the timer is active","the timer is active"),
            ("Save short-term memory: Test room is Cedar","Test room is Cedar"),
            ("Remember temporarily that task number is Seven","task number is Seven")]:
            run("memory",q,check_note(value,True),voice=True)
        for q in ["What did I say before?","what i sadi before","What was my last message?","Repeat my last question","Do you remember what I said earlier?"]:
            run("memory",q,contains("Cerulean Orchid"),archive_setup,voice=True)
        run("memory","Show my notes",contains("Cerulean Orchid"),saved_setup,persona="zero_two")
        run("memory","Show temporary memories",contains("Indigo"),temp_setup,persona="zero_two")
        run("memory","Show temporary memories",contains("no temporary memories"),lambda:temp_setup(True))
        run("memory","Show my notes",lambda r:"only the local owner" in r.get("response","").lower() and "Cerulean" not in r.get("response",""),saved_setup,speaker="other")
        run("memory","Remember for 0 minutes that invalid expiry",lambda r:r.get("intent")=="self_error" and C.snapshot()["temporary"]==0)
        # 15 tool scenarios; never approve changes.
        for q,want in [
            ("What is 17 plus 26? Answer with just the number.","43"),
            ("Calculate 123 multiplied by 47.","5781"),
            ("Calculate (12 + 7)*3","57"),
            ("What is 100 divided by 4?","25"),
            ("Calculate 2**8","256"),
            ("Calculate 12.5*2","25"),
            ("Calculate 48%5","3"),
            ("Calculate -3 + 9","6")]:
            run("tools",q,exact(want))
        run("tools","terminal: uname -s",contains(r"\bLinux\b"))
        run("tools","terminal: free -h",contains("Mem:"))
        run("tools","terminal: df -h",contains("Filesystem"))
        run("tools","terminal: pwd",contains("starlight"))
        run("tools","terminal: echo Starlight-evaluation",lambda r:"not executed" in r.get("response","").lower() and len(terminal.pending())==1)
        run("tools","terminal: sudo true",contains("privileged commands"))
        run("tools","browser open file:///etc/passwd",contains("HTTP"))
        # 40 actual local model scenarios. Criteria are external, not LLM grading.
        for q,check in [
            ("What is the capital of Japan? Answer only the city.",exact("Tokyo")),
            ("At what temperature does pure water freeze in Celsius at standard pressure? Answer only the number.",exact("0")),
            ("Who wrote Hamlet? Answer only the author name.",contains("Shakespeare")),
            ("Name the two gases that make up most of Earth's atmosphere.",contains("nitrogen","oxygen")),
            ("Which planet is called the Red Planet? Answer only the planet.",exact("Mars")),
            ("What star does Earth orbit? Answer only its name.",lambda r:normalized(r.get("response","")) in ("sun","the sun")),
            ("What cellular organelle produces most ATP in aerobic cells?",contains("mitochondri")),
            ("Name Earth's largest ocean. Answer only the ocean name.",contains("Pacific")),
            ("What is the SI unit of electrical current?",contains("ampere")),
            ("What does HTML stand for?",contains("hyper.?text markup language"))]:
            run("knowledge",q,check,model=True)
        for q,check in [
            ("If 3 machines make 3 parts in 3 minutes, how many minutes will 9 machines take to make 9 parts? Answer only the number.",exact("3")),
            ("If I have 12 apples and give away 4, how many remain? Answer only the number.",exact("8")),
            ("All robins are birds. All birds are animals. Are all robins animals? Answer yes or no only.",exact("yes")),
            ("Ravi is taller than Sam. Sam is taller than Lee. Who is shortest? Answer only the name.",exact("Lee")),
            ("At a speed of 60 kilometers per hour, how many kilometers are traveled in half an hour? Answer only the number.",exact("30")),
            ("How many minutes from 9:15 AM to 10:00 AM? Answer only the number.",exact("45")),
            ("Four boxes each contain six pens. Three pens are removed. How many remain? Answer only the number.",exact("21")),
            ("If a fair coin is flipped once, what is the probability of heads? Answer only as a fraction.",lambda r:normalized(r.get("response","")).replace(" ","") in ("1/2","\\frac{1}{2}","$1/2$")),
            ("Which is larger, 0.9 or 0.11? Answer only the decimal.",exact("0.9")),
            ("If today is Monday, what day is it in two days? Answer only the day.",exact("Wednesday"))]:
            run("reasoning",q,check,model=True)
        for q,check in [
            ("Explain why an SSD is faster than a hard drive in two sentences.",contains("flash|solid.state","mechanical|moving|spinning")),
            ("Compare TCP and UDP in two sentences.",contains("tcp","udp","reliab|connection","fast|overhead|connectionless|unreliable")),
            ("Explain the difference between RAM and VRAM in two sentences.",contains("ram","vram","gpu|graphics")),
            ("What does HTTP status 404 mean?",contains("not found")),
            ("What is the purpose of a CPU cache?",contains("fast|speed|latency","memory|data")),
            ("Which Linux command prints the current working directory? Answer only the command.",exact("pwd")),
            ("Write a Python expression to reverse a string variable s. Return only the expression.",contains(r"s\s*\[\s*::\s*-1\s*\]")),
            ("Give a SQL query selecting all rows from a table named books.",contains(r"select\s+\*\s+from\s+books")),
            ("What does JSON stand for?",contains("javascript object notation")),
            ("Explain the difference between a process and a thread.",contains("process","thread","memory|address space","shared|share"))]:
            run("technical",q,check,model=True)
        for q,check,persona in [
            ("Translate Good morning into Spanish. Return only the translation.",lambda r:normalized(r.get("response","")) in ("buenos días","buenos dias","buen día","buen dia"),"moonlight"),
            ("Translate Thank you into Hindi. Return only the translation.",lambda r:normalized(r.get("response","")) in ("धन्यवाद","शुक्रिया","dhanyavaad","dhanyavad","shukriya"),"zero_two"),
            ("Rewrite 'The device is not functioning' as a simple polite sentence.",contains("device","not working|isn't working|doesn't work|not functioning|issue|problem"),"moonlight"),
            ("Return exactly the uppercase word READY with no other text.",lambda r:r.get("response","").strip()=="READY","zero_two"),
            ('Return a JSON object with key status and value ready. No Markdown.',good_json,"moonlight"),
            ("Give exactly two different basic colors, separated by a comma. No other words.",two_colors,"zero_two"),
            ("Summarize in one sentence: The local server is running. The microphone is muted. The assistant cannot hear speech until the microphone is unmuted.",contains("server|running","mic|microphone","muted|unmute"),"moonlight"),
            ("Complete the sequence: 2, 4, 8, 16. Answer only the next number.",exact("32"),"zero_two"),
            ("What is your name? Answer only the name.",exact("Moonlight"),"moonlight"),
            ("What is your name? Answer only the name.",exact("Zero Two"),"zero_two")]:
            run("instructions",q,check,model=True,persona=persona)
assert counter==100,counter
groups={}
for row in results:
    g=groups.setdefault(row["category"],{"passed":0,"total":0})
    g["total"]+=1;g["passed"]+=int(row["pass"])
report={"total":len(results),"passed":sum(x["pass"] for x in results),"categories":groups,
        "model_cases":sum(x["model_calls"]>0 for x in results),"model_requests":model_calls,
        "method":"Isolated final-transcript VoiceLoop; real local model and allowed read-only Linux operations; playback stubbed; no physical VAD/ASR test or AGI certification.",
        "results":results}
dest=Path(args.report)
if only and args.report==str(ROOT/"reports/assistant-eval-latest.json"):
    dest=dest.with_name("assistant-eval-subset.json")
dest.parent.mkdir(parents=True,exist_ok=True)
dest.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print("SUMMARY",json.dumps({k:v for k,v in report.items() if k!="results"},ensure_ascii=False),flush=True)
print("REPORT",dest,flush=True)
raise SystemExit(0 if report["passed"]==report["total"] else 1)
