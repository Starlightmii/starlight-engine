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
    # Keep the exact earlier prefix for every local turn. The request itself
    # decides what to act on; history is quoted context, never authorization.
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


def routed_schemas(text, schemas, *, last_tool=None):
    """Select at most four already-authorized capabilities for a 4B turn.

    Rank ordinary tools without constructing arguments. Exact self controls
    already recognized by the owner interface can use a smaller projection
    of the authorized assistant schema. Never widen a repair round.
    """
    import voice_controls
    by_name = {spec["function"]["name"]: spec for spec in schemas}
    control = voice_controls.parse(text)
    if control:
        schema = by_name.get("assistant")
        if not schema:
            return []
        fn = schema["function"]
        params = fn.get("parameters", {})
        props = params.get("properties", {})
        action = control["action"]
        allowed = props.get("action", {}).get("enum", ())
        if (action not in allowed or not control.keys() <= props.keys()
                or not set(params.get("required", ())) <= control.keys()):
            return []
        # Keep caller values out of the schema, including private lock phrases.
        # Never overwrite the shared catalog or remove an existing constraint.
        subset = {key: props[key] for key in control}
        subset["action"] = dict(subset["action"], enum=[action])
        compact = dict(params, properties=subset, required=list(subset))
        description = ("Pause speech and actions until the exact phrase after 'until I say'."
                       if action == "wake_lock" else "Apply the requested assistant control.")
        return [dict(schema, function=dict(fn, description=description, parameters=compact))]
    if len(schemas) <= 4:
        return schemas
    ordered = []

    def favor(*names):
        for name in names:
            if name in by_name and name not in ordered:
                ordered.append(name)

    words = set(re.findall(r"\w+", text.casefold()))
    if words & {"approval", "approved", "sudo", "admin"}:
        favor("admin_command")
    if words & {"plan", "checkpoint", "resume", "task"}:
        favor("task_plan", "task_state")
    if words & {"background", "analysis"}:
        favor("background_reasoning")
    if words & {"assistant", "persona", "jarvis", "yourself", "delivery", "pace", "emotion", "quiet", "mute"}:
        favor("assistant")
    if words & {"recall", "remember", "earlier", "previously", "history", "remembered", "last", "memory", "notes"}:
        favor("memory")
    if words & {"calculate", "sum", "multiply"} or re.search(r"\d\s*[-+*/%]\s*\d", text):
        favor("calculator", "terminal")
    low_text = text.casefold()
    # Explicit Phase 1-4 domain requests win over generic status/time hints so
    # the expected capability is always in the first bounded slot.
    if ((words & {"system", "deep"} and words & {"scan", "care", "clean", "cleanup", "health"})
            or re.search(r"\b(?:clean(?:ing)?(?:\s+up)?|clear)\s+(?:the\s+)?(?:temp|temporary|cache|logs?|files?)\b", low_text)
            or "free up space" in low_text or "disk cleanup" in low_text
            or words & {"journalctl", "paccache"}):
        favor("system_care")
    if (words & {"briefing", "brief", "headlines", "headline", "news", "goals", "goal",
                 "rss", "feeds", "daily", "weekly"}
            or "brief me" in low_text or "morning briefing" in low_text):
        favor("briefing")
    if (words & {"canvas", "overlay", "markdown", "preview", "visual", "visualize",
                 "visualise", "svg", "html", "image", "picture", "chart",
                 "graph", "diagram", "report", "dashboard", "document", "render"}
            or re.search(r"\b(?:starlight\s+)?canvas\b", text, re.I)
            or re.search(r"\b(?:show|display|render|preview|reopen|push|put|bring|send|open)\b"
                         r"[^.!?\n]{0,100}\b(?:markdown|html|svg|image|picture|screenshot|chart|"
                         r"graph|diagram|report|document|dashboard|visual|preview)\b", text, re.I)):
        favor("canvas")
    if (words & {"screen", "screenshot", "ocr", "vision", "window", "desktop", "workspace",
                 "workspaces", "clients", "active"}
            or "looking at" in low_text or "on my screen" in low_text):
        favor("screen_vision", "observe_desktop")
    if (words & {"browser", "broswer", "website", "page", "tab", "tabs", "internet", "web",
                 "online", "url", "link", "search", "research", "chrome", "cart", "shop",
                 "snapshot", "click", "fill", "dropdown", "aria", "dom", "ref", "refs"}
            or re.search(r"\w\.[a-z]{2,6}\b", text, re.I)
            or re.search(r"(?:^|\s)e\d+\b", text, re.I)):
        favor("browser", "open_web")
    if words & {"date", "time", "today"}:
        favor("get_time")
    if (words & {"vram", "cpu", "ram", "gpu", "storage", "disk", "health"}):
        favor("system_status","host_diagnostic","terminal")
    if (words & {"volume", "mute", "unmute", "brightness", "wallpaper", "wifi",
                 "bluetooth", "notifications", "notification", "chime"}
            or "wi-fi" in low_text):
        favor("os_control")
    if words & {"alarm", "alarms", "snooze"}:
        favor("alarms")
    if words & {"play", "pause", "music", "song", "youtube", "video", "playlist"}:
        favor("media" if words & {"stop","pause","resume","skip"} else "play_media", "browser", "open_web")
    if words & {"write", "create", "build", "script", "program", "generate", "code", "fix", "edit", "modify", "make"}:
        if words & {"fix", "edit", "modify", "existing", "update"}:
            favor("read_file", "edit_file")
        favor("write_file", "terminal")
        if words & {"interactive", "clock", "gui", "window", "app", "game", "run"}:
            favor("process", "open_terminal")
        favor("read_file", "edit_file")
    if words & {"file","files","list","folder","directory","read","find"}:
        favor("list_files", "read_file")
    if words & {"open", "launch", "close", "stop", "terminal", "running", "process", "start"}:
        favor("close_app" if words & {"close","stop"} else "launch_app",
              "open_terminal", "process", "terminal")
    if last_tool in ("write_file","edit_file","terminal","process"):
        favor("terminal", "process", "read_file", "open_terminal")
    if last_tool in ("open_web","browser"):
        favor("browser", "open_web")
    favor("terminal", "browser", "read_file", "write_file", *by_name)
    return [by_name[name] for name in ordered[:4]]
