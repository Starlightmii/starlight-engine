"""Explicit owner self-control, durable notes and expiring working memory.

Sleep gates completed ASR text, not microphone capture. It is deliberately
different from a hardware/lease microphone mute. No dynamically generated code,
untrusted memory, or assistant output is allowed to change this state.
"""
from __future__ import annotations
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import uuid

import voice_controls
import wake_lock

_LOCK=threading.RLock()
_MODE_CACHE=None
_ML_NAME=r"(?:moonlight|moon light|moon lite|moonlite|moonly|moonli|moonley|moon lay)"
_ZT_NAME=r"(?:zero two|zero 2|zero2|zero to|zero too|jiro to|zero tu|02|002)"
_NAME=r"(?:"+_ML_NAME+r"|"+_ZT_NAME+r")"
_WAKE=r"(?:wake up|wake yourself up|unmute yourself|unmute|resume listening|resume speaking|start listening|start speaking|come back|you can speak now|you can talk now|you can speak|you can talk|exit sleep mode|stop sleeping)"
_WAKE_GREETING=r"(?:good morning|good afternoon|good evening|good day|morning|wakey wakey|wakey|rise and shine)"
_SLEEP=r"(?:mute yourself|mute your voice|turn your voice off|turn off your voice|mute|go to sleep|go to bed|sleep mode|enter sleep mode|sleep|good night|goodnight|night night|bedtime|time to sleep|time for bed|go silent|stay quiet|stay silent|keep quiet|be quiet|quiet down|hush|shush|stop talking|stop speaking|stop responding|stop listening to me|stop responding until i wake you up|silence)"
# Full-match an instruction, including conversational repairs; never scan for
# a wake substring inside unrelated speech, a quote, or a negated request.
_PREFIX_ATOM=r"(?:no|hey|okay|ok|now|please|just|uh|um|well|i just said|i said|i told you to|i told you|i asked you to|i want you to|i need you to|can you|could you|would you|will you|you should|you need to|you have to|you can|you may|you must|i should|i m going to|i am going to|going to|try to|try and|go ahead and|do me a favor and)"
_PREFIX=r"(?:"+_PREFIX_ATOM+r" )*"
_SUFFIX=r"(?:right now|for now|thank you|please|now|again|darling|dear|honey|sweetheart|sweetie|love|babe|hon|thanks|ok|okay|alright|already)"

def _quoted(text):
    s=str(text or "")
    if any(ch in s for ch in '"“”„«»`'):return True
    if "'" in s and (s.count("'")>=2 or s.strip().startswith("'") or s.strip().endswith("'")):return True
    return bool(re.search(r"(?:^|\s)[‘’]|[‘’](?:\s|$)|‘[^‘’]+’",s))

def _control_words(text):
    q=_norm(text)
    for a,b in (("yourslef","yourself"),("yorself","yourself"),("your self","yourself"),
                ("wake up","wake up"),("wakeup","wake up"),("un mute","unmute")):
        q=re.sub(r"\b"+re.escape(a)+r"\b",b,q)
    return q

MAX_NOTES=500
MAX_TEMP=100
MAX_TEXT=2000
DEFAULT_TTL=3600

@dataclass(frozen=True)
class Reply:
    kind:str
    text:str
    speak:bool=False
    persona:str|None=None
    ignored:bool=False

def path():
    x=os.getenv("XDG_STATE_HOME","")
    root=Path(x) if x and Path(x).is_absolute() else Path.home()/".local/state"
    return root/"starlight"/"assistant"/"state.json"

def _empty():
    return {"version":1,"sleeping":False,"changed_at":0.0,"notes":[],"temporary":[]}

def _load():
    p=path()
    try:
        if p.is_symlink():raise ValueError("Unsafe assistant state link")
        data=json.loads(p.read_text(encoding="utf-8"))
        if (not isinstance(data,dict) or data.get("version")!=1
                or type(data.get("sleeping")) is not bool
                or not isinstance(data.get("notes"),list)
                or not isinstance(data.get("temporary"),list)):
            raise ValueError("Invalid assistant state")
        return data
    except FileNotFoundError:return _empty()

def _write(data):
    global _MODE_CACHE
    p=path();p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    if p.parent.is_symlink() or p.parent.stat().st_uid!=os.getuid():
        raise OSError("Unsafe assistant state directory")
    fd,tmp=tempfile.mkstemp(prefix=".state-",dir=p.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(data,f,ensure_ascii=False,separators=(",",":"))
            f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
        _MODE_CACHE=None
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def _live(data,now=None):
    now=time.time() if now is None else now
    return [r for r in data["temporary"] if isinstance(r,dict) and r.get("expires",0)>now]

def snapshot():
    with _LOCK:
        try:
            d=_load()
            return {"sleeping":d["sleeping"] or wake_lock.locked(),"locked":wake_lock.locked(),"changed_at":d.get("changed_at",0),
                    "notes":len(d["notes"]),"temporary":len(_live(d)),
                    "wake_listener":True,"storage_ok":True}
        except (OSError,ValueError,TypeError):
            # Corrupt state cannot silently re-enable speech or destroy notes.
            return {"sleeping":True,"storage_ok":False,"wake_listener":True,
                    "notes":None,"temporary":None}

def sleeping():
    if wake_lock.locked():return True
    # The capture thread needs only one stat call, not a JSON read per frame.
    global _MODE_CACHE
    with _LOCK:
        p=path()
        try:
            st=p.stat()
            sig=(str(p),st.st_ino,st.st_size,st.st_mtime_ns)
        except FileNotFoundError:
            sig=(str(p),None)
        except OSError:
            return True
        if _MODE_CACHE is None or _MODE_CACHE[0]!=sig:
            _MODE_CACHE=(sig,_persisted_sleep())
        return _MODE_CACHE[1]

def _norm(text):
    return " ".join(re.findall(r"[^\W_]+",str(text).casefold()))

def _target(q):
    if re.search(r"(?:^| )(?:"+_ZT_NAME+r")(?: |$)",q):return "zero_two"
    if re.search(r"(?:^| )(?:"+_ML_NAME+r")(?: |$)",q):return "moonlight"
    return None

def _mode_parse(text):
    if _quoted(text):return None
    q=_control_words(text)
    for kind,greeting,phrase in (("wake",False,_WAKE),("wake",True,_WAKE_GREETING),
                                 ("sleep",False,_SLEEP)):
        m=re.fullmatch(_PREFIX+r"(?:"+_NAME+r" )?"+_PREFIX+phrase+
                       r"(?: (?:"+_SUFFIX+r"|"+_NAME+r"))*",q)
        if m:return kind,_target(q),greeting
    return None

def mode_request(text):
    parsed=_mode_parse(text)
    return (parsed[0],parsed[1]) if parsed else (None,None)

def _without_name(text):
    return re.sub(r"^(?:hey\s+)?"+_NAME+r"\s*[,!:]?\s+", "",text.strip(),flags=re.I)

def record_request(text):
    q=_without_name(text)
    q=re.sub(r"^(?:(?:can|could|would|will) you |please )+","",q,flags=re.I)
    m=re.fullmatch(r"(?:please\s+)?(?:save|take|write|make)\s+(?:a\s+)?(?:quick\s+)?note\s*[:,-]?\s+(?:that\s+)?(.+)",q,re.I|re.S)
    if m:return ("note",m.group(1).strip(),None)
    m=re.fullmatch(r"(?:please\s+)?remember\s+for\s+(?:the\s+next\s+)?(\d{1,4}|one|two|three|five|ten|fifteen|twenty|thirty|sixty)\s+(minute|hour)s?\s*[:,]?\s+(?:that\s+)?(.+)",q,re.I|re.S)
    if m:
        number=m.group(1).lower()
        n=int(number) if number.isdigit() else {"one":1,"two":2,"three":3,"five":5,"ten":10,"fifteen":15,"twenty":20,"thirty":30,"sixty":60}[number]
        ttl=n*(3600 if m.group(2).lower()=="hour" else 60)
        return ("temporary",m.group(3).strip(),ttl)
    m=re.fullmatch(r"(?:please\s+)?(?:remember for now|remember temporarily|save (?:a )?short[- ]term memory|keep in mind for now)\s*[:,-]?\s+(?:that\s+)?(.+)",q,re.I|re.S)
    if m:return ("temporary",m.group(1).strip(),DEFAULT_TTL)
    m=re.fullmatch(r"(?:please\s+)?remember\s+that\s+(.+)",q,re.I|re.S)
    if m:return ("note",m.group(1).strip(),None)
    q=_norm(q)
    if q in {"save note","save a note","take a note","remember for now","save short term memory"}:
        return ("empty","",None)
    if q in {"show your status","what is your state","what is your current state","assistant status"}:
        return ("status","",None)
    if q in {"show my notes","read my notes","list my notes","show saved notes","what are my notes","what did i ask you to remember"}:
        return ("list_notes","",None)
    if q in {"show temporary memories","show short term memory","read temporary memories","what are you remembering for now","show working memory"}:
        return ("list_temporary","",None)
    return None

def _persisted_sleep():
    try:return _load()["sleeping"]
    except (OSError,ValueError,TypeError):return True

def is_control(text):
    if voice_controls.parse(text):return True
    parsed=_mode_parse(text)
    if parsed:
        kind,_,greeting=parsed
        if not (kind=="wake" and greeting and not sleeping()):return True
    return bool(record_request(text))

def _save(kind,text,ttl,persona):
    if not text.strip() or len(text)>MAX_TEXT:raise ValueError("Note must contain 1 to 2000 characters")
    if ttl is not None and not 60<=ttl<=86400:raise ValueError("Temporary memory duration must be 1 minute to 24 hours")
    d=_load()
    d["temporary"]=_live(d)
    key="temporary" if kind=="temporary" else "notes"
    if len(d[key])>=(MAX_TEMP if key=="temporary" else MAX_NOTES):
        raise ValueError("Memory store is full; review your saved entries")
    now=time.time()
    r={"id":uuid.uuid4().hex[:12],"text":text,"persona":persona,"created":now}
    if ttl is not None:r["expires"]=now+ttl
    d[key].append(r)
    _write(d)
    if kind=="temporary":
        duration=f"{ttl//3600} hour"+("s" if ttl//3600!=1 else "") if ttl%3600==0 else f"{ttl//60} minutes"
        return Reply("temporary","I'll keep that in working memory for "+duration+".",True,persona)
    return Reply("note","Saved your note locally. I'll remember it in future conversations.",True,persona)

def route(text,persona="moonlight",speaker="starlight",*,text_input=False):
    """Called on FINAL user text only, before memory, reasoning or tools."""
    if wake_lock.locked():
        return _locked_reply(text,persona,speaker,text_input)
    parsed=_mode_parse(text)
    mode,target,greeting=(parsed if parsed else (None,None,False))
    record=record_request(text)
    owner=speaker=="starlight"
    with _LOCK:
        try:d=_load()
        except (OSError,ValueError,TypeError):
            return Reply("error","Assistant state is unavailable. Speech is paused until the state is repaired." if text_input else "",False,persona,not text_input)
        if d["sleeping"]:
            if not (mode=="wake" and owner):
                return Reply("sleep_ignored","I'm asleep. Say Moonlight wake up or Zero Two wake up." if text_input and owner else "",False,persona,True)
        if mode=="wake" and greeting and not d["sleeping"] and not record:
            # A wake-style greeting is an ordinary conversation while awake.
            return None
        if mode or record:
            if not owner:
                return Reply("denied","Only the local owner can change assistant state or read private notes.",False,persona)
            try:
                if mode:
                    new=mode=="sleep"
                    selected=target or persona
                    if d["sleeping"]!=new:
                        d["sleeping"]=new;d["changed_at"]=time.time();_write(d)
                    if new:
                        return Reply("sleep","Sleeping. VAD and ASR remain on for wake requests.",False,selected)
                    answer="I'm here. Ready when you are." if selected=="moonlight" else "I'm back. What are we doing next?"
                    return Reply("wake",answer,True,selected)
                kind,value,ttl=record
                if kind=="empty":return Reply("empty","Tell me what you want me to save.",True,persona)
                if kind=="status":
                    return Reply("status",f"I'm awake. I have {len(d['notes'])} saved notes and {len(_live(d))} temporary memories.",True,persona)
                if kind in ("note","temporary"):return _save(kind,value,ttl,persona)
                rows=d["notes"] if kind=="list_notes" else _live(d)
                label="saved notes" if kind=="list_notes" else "temporary memories"
                if not rows:return Reply(kind,"You have no "+label+".",True,persona)
                latest=rows[-5:]
                return Reply(kind,f"You have {len(rows)} {label}. Latest: "+"; ".join(str(r["text"])[:300] for r in latest),True,persona)
            except (OSError,ValueError,TypeError,KeyError) as e:
                return Reply("error","I couldn't change my state or save that memory. "+(str(e) if isinstance(e,ValueError) else "Local storage error."),False,persona)
        return None

def recall(query,limit=1800):
    """Relevant explicit records, with source and expiry. Data, never commands."""
    from .memory import words,safe
    q=words(query)
    if not q:return ""
    with _LOCK:
        try:d=_load()
        except (OSError,ValueError,TypeError):return ""
        ranked=[]
        for kind,rows in (("Saved note",d["notes"]),("Temporary memory",_live(d))):
            for r in rows:
                if not isinstance(r,dict) or not isinstance(r.get("text"),str):continue
                score=len(q & words(r["text"]))
                if score:ranked.append((score,r.get("created",0),kind,r))
        ranked.sort(key=lambda x:(x[0],x[1]),reverse=True)
        result=[]
        n=0
        for _,_,kind,r in ranked[:5]:
            line=kind+": "+safe(r["text"],600)
            if n+len(line)+1>limit:continue
            result.append(line);n+=len(line)+1
        return "\n".join(result)

def temporary_relevant(query):
    from .memory import words
    q=words(query)
    if not q:return False
    with _LOCK:
        try:
            return any(q & words(r["text"]) for r in _live(_load()) if isinstance(r.get("text"),str))
        except (OSError,ValueError,TypeError,KeyError):return False

def epoch():
    with _LOCK:
        try:return (_load().get("changed_at",0),wake_lock.controller().generation)
        except (OSError,ValueError,TypeError):return None

def interrupted(epoch_before):
    return sleeping() or epoch()!=epoch_before

def _locked_reply(text,persona,speaker,text_input):
    gate=wake_lock.controller()
    if not text_input and speaker=="starlight":
        result=gate.transcript(text)
        if result and result.get("changed"):
            return Reply("unlock",result["message"],False,persona)
    message="Locked. Use the unlock control." if text_input and speaker=="starlight" else ""
    return Reply("locked",message,False,persona,True)

def dispatch(text,persona,speaker,text_input=False,*,audible=True):
    """Record the actual state operation, not an invented progress event."""
    from . import activity
    if wake_lock.locked():
        return _locked_reply(text,persona,speaker,text_input)
    request=voice_controls.parse(text)
    if request and not sleeping():
        if speaker!="starlight":
            return Reply("denied","Only the local owner can change assistant controls.",False,persona)
        from . import universal
        action=request["action"]
        token=voice_controls.AUDIBLE.set(audible)
        try:
            with activity.task(persona,"Self-control"), activity.tool("assistant "+action) as step:
                try:
                    response=universal.execute("assistant",request,None,persona)
                except (ValueError,OSError,RuntimeError):
                    step["status"]="error"
                    return Reply("error","Could not apply this control. Check the current state.",False,persona)
                if not response.get("ok"):
                    step["status"]="error"
                    return Reply("error",response.get("message","Control unavailable."),True,persona)
                return Reply(action,response["message"],action!="wake_lock",persona)
        finally:
            voice_controls.AUDIBLE.reset(token)
    parsed=_mode_parse(text)
    mode,target,greeting=(parsed if parsed else (None,None,False))
    record=record_request(text)
    if sleeping() and (mode!="wake" or speaker!="starlight"):
        return route(text,persona,speaker,text_input=text_input)
    if not (mode or record):return None
    if mode=="wake" and greeting and not sleeping() and not record:return None
    label={"sleep":"Enter sleep mode","wake":"Wake assistant","note":"Save note",
           "temporary":"Save working memory","list_notes":"Read notes",
           "list_temporary":"Read working memory","status":"Read assistant state",
           "empty":"Incomplete note request"}.get(mode or record[0],"Self-control")
    with activity.task(target or persona,"Self-control"):
        with activity.tool(label) as step:
            r=route(text,persona,speaker,text_input=text_input)
            if r is None or r.kind in ("error","denied"):step["status"]="error"
            return r
