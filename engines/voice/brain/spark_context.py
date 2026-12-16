"""Spark-specific effort selection and bounded, local-only exact transcript reuse."""
from __future__ import annotations
from contextlib import contextmanager
import re,threading,time
from urllib.parse import urlsplit

_COMPLEX=re.compile(r"\b(?:debug|troubleshoot|implement|refactor|optimi[sz]e|architecture|algorithms?|proof|derive|multi[- ]step|step[- ]by[- ]step|reason carefully|think deeply|coding|programming|write code|source code|compile|benchmark|fix all|repair|explain|why|compare|difference|analy[sz]e|recommend|design|plan)\b",re.I)
_BUILD=re.compile(r"\b(?:build|create|make|write|design|fix|test|install|deploy|update)\b[^.!?\n]{0,100}\b(?:code|script|program|application|app|server|engine|repository|project|system|model|website|file|pipeline|tests?)\b",re.I)
_MULTI=re.compile(r"\b(?:first|next|then|after that|finally)\b",re.I)
_TASK=re.compile(r"\b(?:open|close|launch|run|execute|delete|remove|move|copy|install|uninstall|change|set|save|upload|download|restart|start|stop|play)\b",re.I)
_MATH=re.compile(r"\b(?:percent(?:age)?|ratio|probability|equation|calculate|arithmetic|multiply|divide|fraction|how many.*remain)\b",re.I)
_LOCK=threading.RLock()
_LOCAL=threading.local()
_CACHE={}
_TTL=900
_MAX_PAIRS=3
_MAX_CHARS=18000

def supported(p):
    """Only the specifically selected local llama.cpp Spark route."""
    if getattr(p,"name",None)!="local" or not (getattr(p,"llama_cpp",False) or getattr(p,"bundled",False)):
        return False
    if not re.search(r"spark[-_ ]?x2[._-]6[-_ ]?4b",str(getattr(p,"model","")),re.I):
        return False
    try:return urlsplit(p.base).hostname in ("127.0.0.1","localhost","::1")
    except (AttributeError,ValueError):return False

@contextmanager
def force_effort(level):
    """Pin effort for the current worker thread (e.g. background analysis)."""
    if level not in ("low","high","off"):
        raise ValueError("Invalid reasoning effort")
    previous=getattr(_LOCAL,"forced_effort",None)
    _LOCAL.forced_effort=level
    try:yield
    finally:_LOCAL.forced_effort=previous

def effort(messages,enabled):
    if not enabled:return "off"
    forced=getattr(_LOCAL,"forced_effort",None)
    if forced in ("low","high","off"):return forced
    index=next((i for i in range(len(messages)-1,-1,-1) if messages[i].get("role")=="user"),-1)
    text=str(messages[index].get("content","")) if index>=0 else ""
    if (any(m.get("role")=="tool" for m in messages[index+1:])
            or _COMPLEX.search(text) or _BUILD.search(text) or _MATH.search(text)
            or len(_MULTI.findall(text))>=2 or len(text)>1200):
        return "high"
    return "low"

def template_fields(p,messages,enabled):
    if not supported(p):return {"chat_template_kwargs":{"enable_thinking":bool(enabled)}}
    level=effort(messages,enabled)
    if level=="off":return {"chat_template_kwargs":{"enable_thinking":False},"reasoning_effort":"none"}
    # GGUF Jinja reads reasoning_effort, not the prose label thinking_effort.
    return {"chat_template_kwargs":{"enable_thinking":True,"reasoning_effort":level},"reasoning_effort":level}

def route(p,path,persona):
    return (str(path),persona,p.base,p.model)

def _matched(key,history):
    now=time.monotonic()
    with _LOCK:
        item=_CACHE.get(key)
        if not item:return []
        stamp,records=item
        if now-stamp>_TTL:
            _CACHE.pop(key,None);return []
        tail=list(history or [])
        matched=[]
        for user,visible,assistant in reversed(records):
            if (len(tail)<2 or not isinstance(tail[-2],dict) or not isinstance(tail[-1],dict)
                    or tail[-2].get("role")!="user" or tail[-1].get("role")!="assistant"
                    or tail[-2].get("content")!=user or tail[-1].get("content")!=visible):
                break
            matched.insert(0,(user,visible,dict(assistant)));tail=tail[:-2]
        return matched

def prior(p,path,persona,history,text):
    if not supported(p):return []
    # Do not feed raw past dialogue into a fresh explicit computer task.
    # Existing memory and task evidence still handle its references.
    if effort([{"role":"user","content":text}],True)=="high" or _TASK.search(text):
        return []
    pairs=_matched(route(p,path,persona),history)
    return [m for user,visible,assistant in pairs for m in ({"role":"user","content":user},dict(assistant))]

def reset_pending():
    _LOCAL.pending=None

def stage(p,path,persona,user,message,visible):
    """Stage only a complete, plain final response; commit after turn success."""
    reset_pending()
    if not supported(p) or not isinstance(message,dict) or message.get("tool_calls"):return
    raw=message.get("content")
    reason=message.get("reasoning_content")
    if not isinstance(raw,str) or not raw.strip() or re.search(r"</?think>",raw,re.I):return
    if reason is not None and not isinstance(reason,str):return
    assistant={"role":"assistant","content":raw}
    if reason:assistant["reasoning_content"]=reason
    if len(user)+len(raw)+len(reason or "")>_MAX_CHARS:return
    _LOCAL.pending=(route(p,path,persona),user,visible,assistant)

def commit(path,persona,user,visible,history):
    """Exact replies only. Never save partial replies, tool traces or reasoning to disk."""
    pending=getattr(_LOCAL,"pending",None)
    reset_pending()
    if not pending:return False
    key,u,expected,assistant=pending
    if key[:2]!=(str(path),persona) or u!=user:return False
    try:
        from speech_behavior import extract_tags
        from emotion_lexicon import strip_emotion_tokens
        cleaned=strip_emotion_tokens(extract_tags(expected)[0]).strip()
    except Exception:cleaned=expected.strip()
    if visible.strip() not in (expected.strip(),cleaned):return False
    rows=_matched(key,history)+[(user,visible,assistant)]
    rows=rows[-_MAX_PAIRS:]
    while len(rows)>1 and sum(len(u)+len(a.get("content",""))+len(a.get("reasoning_content","")) for u,v,a in rows)>_MAX_CHARS:
        rows.pop(0)
    with _LOCK:
        _CACHE[key]=(time.monotonic(),rows)
        while len(_CACHE)>8:_CACHE.pop(next(iter(_CACHE)))
    return True

def clear(path=None,persona=None):
    reset_pending()
    with _LOCK:
        for k in list(_CACHE):
            if (path is None or k[0]==str(path)) and (persona is None or k[1]==persona):
                _CACHE.pop(k,None)
