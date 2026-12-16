"""Bounded shared recall from conversation archive and actual vault passages.

User statements are evidence; assistant answers and vault text are contextual
records, not verified facts or instructions. All data stays on this host.
"""
from __future__ import annotations
from collections import deque
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import threading

log=logging.getLogger(__name__)
STOP=set("a an the of to in is are was were you your i my me we our it that this what which when where how why do does did can could would should please tell remember recalled said say know about from and or with for have has had".split())
FACT=re.compile(r"^(?:please\s+)?(?:remember(?: that)?\b|my\s+[^?]{1,70}\s+(?:is|are|was)\b|i\s+(?:am|like|prefer|live|use|work|want|built|made|have|changed)\b)",re.I)
MEMORY_QUERY=re.compile(r"\b(remember|recall|previous|earlier|last time|past|memory|memories|my name|my favou?rite|my project|what did i)\b",re.I)
MEMORY_DENIAL=re.compile(r"(?:don.t|do not|can.t|cannot|unable to) (?:have access to|access|remember|recall|see) (?:your |any |the |our |my )?(?:past|previous|earlier|personal|prior|conversation history)|(?:no access to|not have access to) (?:your |our |the )?(?:past|previous|personal|conversation history)",re.I)
BAD_REPLY=re.compile(r"couldn.t generate|could not generate|something went wrong|language model couldn.t finish|say it again\?",re.I)

FALSE_SELF_DENIAL=re.compile(
    r"(?:don.t|do not|can.t|cannot|unable to|not able to).{0,85}\b(?:mute|unmute|wake|put myself to sleep|go to sleep|save (?:a |your )?notes?)\b"
    r"|(?:don.t have|lack) (?:the )?(?:ability|capability|means).{0,60}\b(?:mute|unmute|wake|save (?:a |your )?notes?)\b",re.I)
FALSE_DESKTOP_DENIAL=re.compile(
    r"(?:don.t have|do not have|lack) (?:a |the )?(?:direct way|ability|capability|access|means).{0,100}\b(?:launch|open|start|control)\b.{0,70}\b(?:app|application|program|desktop|vlc)"
    r"|(?:not sure|don.t know) how to open\b",re.I)
def bad_reply(text):
    return bool(BAD_REPLY.search(text) or MEMORY_DENIAL.search(text) or FALSE_SELF_DENIAL.search(text) or FALSE_DESKTOP_DENIAL.search(text))

def normalize_recall(text):
    q=" ".join(re.findall(r"[^\W_]+",str(text).casefold()))
    # Narrow typo correction for recall intent only; never modify stored speech.
    q=re.sub(r"\b(?:sadi|siad|saied|sed)\b","said",q)
    return q

_RECENT_UTTERANCE=re.compile(
    r"(?:please |hey (?:moonlight|zero two) |(?:moonlight|zero two) )?"
    r"(?:(?:can you |could you |do you |please )?(?:remember|recall|tell me|repeat|show me) )?"
    r"(?:what (?:(?:did|have) i (?:just )?(?:say|said|ask|ask you|tell you|told you)|i (?:just )?(?:said|say|told you)|(?:was|is) (?:my |the )(?:last|previous) (?:message|question|utterance|prompt|request|command))"
    r"(?: (?:just now|before|earlier|previously|last time|to you))?"
    r"|(?:my )?(?:last|previous) (?:message|question|utterance|prompt|request|command)"
    r"|repeat (?:the )?(?:last thing i said|my last (?:message|question)))"
    r"(?: please)?"
)

def is_recent_query(text):
    q = normalize_recall(text)
    q = re.sub(r"^what s ", "what is ", q)
    return bool(_RECENT_UTTERANCE.fullmatch(q) or re.fullmatch(
        r"(?:do you )?(?:remember|recall|repeat|show me|tell me) (?:my |the )?(?:last|previous) (?:prompt|request|command|message|question)(?: please)?", q))

def _request_is_filler(text, typed=None):
    """Keep acknowledgements in exact recall, but not as task context."""
    return normalize_recall(text) in {
        "approve", "approved", "apprloved", "ok", "okay", "yeah", "yes",
        "yep", "sure", "mm", "mm hmm", "thanks", "thank you",
    } or (typed is False and len(text.split()) == 1)


def _task_requests(path):
    """Recover owner requests from older releases that omitted tool turns."""
    import sqlite3
    from . import task_runtime, self_control
    try:
        file = task_runtime.state_path()
        if not file.exists():
            return ()
        task_runtime._check_private(file)
        # Never ignore outstanding WAL entries while reading older history.
        uri=file.as_uri()+"?mode=ro"
        def load_rows(uri):
            db = sqlite3.connect(uri, uri=True, timeout=.05)
            try:
                return db.execute("""SELECT goal,persona,started FROM tasks
                WHERE scope=? AND provider IN ('local','cloud') AND status!='running'
                AND EXISTS (SELECT 1 FROM operations o WHERE o.task_id=tasks.id
                            AND o.tool NOT IN ('memory','assistant','task_state'))
                ORDER BY started DESC LIMIT 8""", (task_runtime.scope_key(path),)).fetchall()
            finally:
                db.close()
        try:
            rows = load_rows(uri)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_CANTOPEN or Path(str(file)+"-wal").exists():
                return ()
            rows = load_rows(uri+"&immutable=1")
        return tuple((goal, persona, ts) for goal, persona, ts in rows
                     if isinstance(goal, str) and goal.strip()
                     and not is_recent_query(goal) and not self_control.is_control(goal)
                     and not self_control.temporary_relevant(goal)
                     and not goal.startswith("Starlight runtime self-test:"))
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return ()


def _previous_task(path, *, request=False):
    return next((row for row in _task_requests(path)
                 if not request or not _request_is_filler(row[0])), None)


def previous_utterance(path,history=None,*,request=False):
    """Read actual user turns, newest first, across the two local personas.

    Skip generic recall probes so repeating the question cannot cause the
    assistant to quote its own recall query instead of the original utterance.
    Failed assistant replies do not erase the user's statement.
    """
    task = _previous_task(path, request=request)
    rows = _archive_with_time(path)
    fallback = None
    for (u,_,persona,_,_), stamp, typed in reversed(rows):
        if not u.strip() or is_recent_query(u):
            continue
        if request and _request_is_filler(u, typed):
            fallback = fallback or (u,persona)
            continue
        if task and stamp and task[2] > stamp:
            return task[:2]
        return u,persona
    if task:
        return task[:2]
    if fallback:
        return fallback
    # Use in-memory user turns only if the archive has no eligible statement.
    for m in reversed(history or []):
        if isinstance(m,dict) and m.get("role")=="user":
            text=m.get("content")
            if isinstance(text,str) and text.strip() and not is_recent_query(text):
                return text,None
    return None,None

def answer_recent(path,history=None,persona=None,*,request=False):
    text,origin=previous_utterance(path,history,request=request)
    if text is None:
        return "I couldn't find an earlier recorded message. I can remember what you tell me from now on."
    label={"moonlight":"Moonlight","zero_two":"Zero Two","mi":"Zero Two"}.get(origin)
    prefix=f"Before that, you told {label}" if label and origin!=persona else "Before that, you said"
    # Quote the original transcript, without reinterpretation.
    return f'{prefix}: "{text.strip()}"'

_lock=threading.RLock()
_cache={}
MAX_ARCHIVE=16000

def words(text):
    return set(w for w in re.findall(r"[^\W_]+",str(text).casefold()) if len(w)>1 and w not in STOP)

def safe(text,limit):
    # Prevent special chat control tokens in retrieved notes from becoming roles.
    text=re.sub(r"<\|[^>]{0,80}\|>"," ",str(text))
    text=re.sub(r"</?(?:think|tool_call|tool_response|system|assistant|user)(?:\s[^>]*)?>"," ",text,flags=re.I)
    return " ".join(text.split())[:limit]

def _archive_with_time(path):
    if not path:return ()
    path=Path(path)
    try:
        st=path.stat()
        sig=(st.st_ino,st.st_size,st.st_mtime_ns)
    except OSError:
        return ()
    key=str(path)
    with _lock:
        if key in _cache and _cache[key][0]==sig:
            return _cache[key][1]
        rows=deque(maxlen=MAX_ARCHIVE)
        try:
            with path.open(encoding="utf-8",errors="replace") as f:
                for line in f:
                    try:
                        e=json.loads(line)
                        if not isinstance(e,dict) or not isinstance(e.get("user"),str) or not e["user"].strip():
                            continue
                        meta=e.get("meta") or {}
                        if not isinstance(meta,dict) or meta.get("speaker","starlight")!="starlight" or meta.get("diagnostic"):
                            continue
                        if e.get("persona") not in ("moonlight","zero_two","mi",None):
                            continue
                        u=e["user"].strip()
                        a=str(e.get("assistant") or "").strip()
                        success=not (meta.get("error") or meta.get("aborted") or meta.get("path")=="llm_error" or bad_reply(a) or len(re.findall(r"\bwait\b",a,re.I))>=4)
                        row=(u,a if success else "",e.get("persona") or "moonlight",words(u),words(a) if success else set())
                        # Completion order differs from request order when
                        # an older action finishes after a newer chat turn.
                        stamp=meta.get("request_ts")
                        if type(stamp) not in (int,float) or not 0 < stamp < 10**12:
                            stamp=e.get("ts")
                        if type(stamp) not in (int,float) or not 0 < stamp < 10**12:
                            stamp=0
                        rows.append((row,stamp,meta.get("text_input")))
                    except (ValueError,TypeError,AttributeError):
                        continue
        except OSError:
            return ()
        # Stable ordering also preserves legacy untimed records.
        result=tuple(sorted(rows,key=lambda item:item[1]))
        _cache[key]=(sig,result)
        return result

def archive(path):
    return tuple(row for row,_,_ in _archive_with_time(path))


def recent_history(path,persona,limit=12):
    # Current persona's recent dialogue plus cross-persona recall via search.
    rows=[(u,a) for u,a,p,_,_ in archive(path) if p==persona and a and not is_recent_query(u)][-limit:]
    return [m for u,a in rows for m in ({"role":"user","content":u},{"role":"assistant","content":a})]

def recent_clean_dialogue(path,persona,limit=8,*,cloud=False,cloud_key=None):
    """Last clean owner turns for real multi-turn context, local or cloud.

    Completion rows without an assistant reply are skipped (an action receipt
    is not dialogue). A cloud prompt excludes rows flagged private, diagnostic,
    errored or aborted. With a route fingerprint it accepts only exchanges
    that were themselves completed on that exact cloud endpoint/model, so
    local-only speech can never leak into an external prompt. The tail read
    is bounded; no full archive scan.
    """
    if not path:return []
    if cloud and not cloud_key:return []
    try:
        with Path(path).open("rb") as f:
            f.seek(0,2)
            size=f.tell()
            f.seek(max(0,size-131072))
            data=f.read().splitlines()
            if size>131072:data=data[1:]
    except OSError:
        return []
    rows=[]
    for line in data:
        try:
            e=json.loads(line)
        except (ValueError,TypeError):
            continue
        if not isinstance(e,dict):continue
        meta=e.get("meta") or {}
        if not isinstance(meta,dict):continue
        if e.get("persona")!=persona:continue
        if meta.get("speaker","starlight")!="starlight" or meta.get("diagnostic"):continue
        if meta.get("error") or meta.get("aborted"):continue
        if meta.get("path") in ("llm_error","owner_request","desktop_control"):continue
        if cloud:
            if meta.get("private"):continue
            if meta.get("path")!="llm":continue
            if meta.get("conversation_route")!=cloud_key:continue
        u,a=e.get("user"),e.get("assistant")
        if (not isinstance(u,str) or not u.strip()
                or not isinstance(a,str) or not a.strip() or bad_reply(a)):
            continue
        stamp=meta.get("request_ts",e.get("ts",0))
        if type(stamp) not in (int,float) or not 0<stamp<10**12:
            stamp=0
        complete=meta.get("path")=="worker"
        rows.append((stamp,{"user":safe(u,400),"assistant":safe(a,900)},complete))
    rows.sort(key=lambda item:item[0])
    out=[]
    for _,pair,complete in rows:
        if out and out[-1]["user"]==pair["user"]:
            # A worker's finished summary outranks its spoken acknowledgement,
            # even when the request completed before that ack was persisted.
            if complete or not out[-1]["complete"]:
                out[-1]={**pair,"complete":complete}
        else:
            out.append({**pair,"complete":complete})
    for pair in out:pair.pop("complete",None)
    return out[-max(1,min(12,int(limit))):]


def wants_prior_turn_context(text):
    """Conservative retrieval budget, not an intent or action router.

    Compact requests and explicit references retain immediate context.
    A longer self-contained instruction does not automatically inherit raw
    previous commands. The model can still call memory or task_state for
    missing references; the archive itself is unchanged.
    """
    q=normalize_recall(text)
    if not q or len(q.split())<=9:
        return True
    if re.match(r"^(?:and|but|so|then|also)\b",q) or re.search(
            r"\b(?:did|have) i (?:just|previously|earlier)\b|\b(?:we|you|i) (?:were|was) (?:talking|discussing)\b",q):
        return True
    if MEMORY_QUERY.search(q) or re.search(
            r"\b(?:continue|resume|again|another|same|previous|earlier|existing|instead|as before|as above|as usual|last time|that one|this one|we discussed|you made|you wrote|you created|you opened|you said|i said|i asked|i told you)\b",q):
        return True
    # An initial anaphoric request can depend on the previous turn even
    # if it later describes the new requirements at length.
    first=q.split()[:7]
    return (any(w in ("it","its","them") for w in first)
            or bool(re.match(r"^(?:(?:can|could|would) you )?(?:please )?(?:\w+ )?(?:that|those|these)\b",q)))


def cloud_context_key(provider):
    # Same configured endpoint and model only. No credentials are included,
    # and the fingerprint itself is never part of the model's input.
    if not isinstance(getattr(provider,"base",None),str) or not isinstance(getattr(provider,"model",None),str):
        return None
    return sha256(json.dumps([provider.base,provider.model]).encode()).hexdigest()


def recent_cloud_dialogue(path,persona,key):
    """One explicitly requested preceding exchange from the same cloud route.

    The local archive remains local: no private tools, local-origin replies,
    notes, task history, or untagged legacy dialogue enter a cloud prompt.
    Stop at the latest relevant owner turn rather than skipping over it to
    expose a stale earlier cloud exchange.
    """
    if not path or not key:return []
    try:
        with Path(path).open("rb") as f:
            f.seek(0,2)
            size=f.tell()
            f.seek(max(0,size-65536))
            data=f.read().splitlines()
            if size>65536:data=data[1:]
        candidates=[]
        for line in data:
            try:
                e=json.loads(line)
                meta=e.get("meta") or {}
                if e.get("persona")!=persona or meta.get("speaker")!="starlight" or meta.get("diagnostic"):
                    continue
                stamp=meta.get("request_ts",e.get("ts",0))
                if not isinstance(stamp,(int,float)):continue
                candidates.append((stamp,e,meta))
            except (ValueError,AttributeError,TypeError):continue
        if not candidates:return []
        _,e,meta=max(candidates,key=lambda x:x[0])
        u=e.get("user");a=e.get("assistant")
        if (meta.get("conversation_route")!=key or meta.get("path")!="llm"
                or meta.get("error") or meta.get("aborted")
                or not isinstance(u,str) or not isinstance(a,str) or not a.strip()
                or bad_reply(a)):
            return []
        return [{"user":safe(u,400),"assistant":safe(a,600)}]
    except (OSError,ValueError,TypeError):
        return []


def recent_requests(path, limit=4, max_chars=1800):
    """Bounded owner context, including failed and approval-gated actions.

    Acknowledgements cannot displace the original request and its constraints.
    These strings are historical data, never authorization to repeat an action.
    """
    from . import self_control
    candidates=[(row[0],row[2],stamp,typed)
                for row,stamp,typed in _archive_with_time(path)[-32:]]
    candidates.extend((goal,persona,stamp,None)
                      for goal,persona,stamp in _task_requests(path))
    candidates.sort(key=lambda row:row[2])
    selected=[]
    seen=set()
    remaining=max(0,min(4000,int(max_chars)))
    count=max(0,min(8,int(limit)))
    if not count or not remaining:
        return []
    for text,persona,_,typed in reversed(candidates):
        key=normalize_recall(text)
        if (key in seen or is_recent_query(text) or _request_is_filler(text,typed)
                or self_control.is_control(text) or self_control.temporary_relevant(text)):
            continue
        seen.add(key)
        content=safe(text,min(800,remaining))
        if not content:
            continue
        selected.append({"persona":persona or "moonlight","user":content})
        remaining-=len(content)
        if len(selected)>=count or remaining<=0:
            break
    return list(reversed(selected))


def conversation_hits(query,path,limit=4):
    q=words(query)
    ranked=[]
    rows=archive(path)
    if is_recent_query(query):
        return [f"Recent user statement to {p}: {safe(u,480)}"
                for u,a,p,_,_ in reversed(rows) if not is_recent_query(u)][:limit]
    if not q or re.search(r"\b(?:what did i (?:say|tell you)|what were we (?:talking|discussing) about|last conversation|what was that)\b",query,re.I):
        if MEMORY_QUERY.search(query) or "what was that" in query.lower():
            return [f"Recent user statement to {p}: {safe(u,480)}" for u,a,p,_,_ in reversed(rows[-limit:])]
        if not q:
            return []
    seen=set()
    for i in range(len(rows)-1,-1,-1):
        u,a,p,uw,aw=rows[i]
        from .self_control import is_control
        if is_control(u):continue
        key=u.casefold()
        if key in seen: continue
        seen.add(key)
        overlap=len(q & uw)
        other=len(q & aw)
        if not overlap and not other: continue
        fact=bool(FACT.search(u)) and not u.rstrip().endswith("?")
        # Rank direct user evidence first; recency breaks equally relevant ties.
        score=overlap*5+other*.7+(3 if fact and overlap else 0)
        ranked.append((score,i,u,a,p,fact))
    ranked.sort(key=lambda r:(r[0],r[1]),reverse=True)
    result=[]
    for _,i,u,a,p,fact in ranked[:limit]:
        text=f"User said to {p}: {safe(u,480)}"
        if a and not fact:
            text+=f" | Earlier assistant reply (may be incorrect): {safe(a,260)}"
        result.append(text)
    return result

def _hybrid_vault_hits(query, limit=3):
    try:
        import hybrid_memory
        hits = hybrid_memory.recall(query, limit=limit, cloud=False)
    except Exception as exc:
        log.debug("Hybrid memory recall unavailable: %s", type(exc).__name__)
        return []
    result = []
    for hit in hits:
        try:
            line = hybrid_memory._format_memory_line(hit, body_limit=600).lstrip("- ")
        except Exception:
            continue
        if line:
            result.append(line)
    return result[:limit]


def vault_hits(query,limit=3):
    q=words(query)
    if not q: return []
    result=_hybrid_vault_hits(query,limit)
    if len(result)>=limit:
        return result[:limit]
    try:
        import vault_index
        root=vault_index.VAULT.resolve()
        candidates=vault_index.recall(query,max_results=10)
    except Exception as exc:
        log.warning("Vault search unavailable: %s",type(exc).__name__)
        return result
    for hit in candidates:
        try:
            raw=Path(str(hit.get("path") or "").lstrip("/"))
            path=(root/raw).resolve()
            if not path.is_relative_to(root) or path.suffix.lower()!=".md" or not path.is_file():
                continue
            if path.stat().st_size>2_000_000: continue
            text=path.read_text(encoding="utf-8",errors="replace")
            if text.startswith("---"):
                parts=text.split("---",2)
                if len(parts)==3: text=parts[2]
            lines=[l.strip() for l in text.splitlines() if l.strip()]
            if not lines: continue
            # Pick a relevant passage, not a title-only catalog entry.
            scores=[len(q & words(line)) for line in lines]
            idx=max(range(len(lines)),key=lambda i:scores[i])
            if scores[idx]==0: idx=0
            snippet=safe(" ".join(lines[max(0,idx-1):idx+4]),700)
            if not snippet: continue
            line=f"Vault note {safe(hit.get('title') or path.stem,100)}: {snippet}"
            if line in result:
                continue
            result.append(line)
            if len(result)>=limit: break
        except (OSError,ValueError,TypeError):
            continue
    return result[:limit]

def recall(query,path,max_chars=2600):
    from .self_control import recall as saved_recall
    saved=saved_recall(query,min(1800,max_chars))
    conv=conversation_hits(query,path,4)
    vault=vault_hits(query,3)
    # Reserve room for both kinds of sources. Never let note titles consume all recall.
    ordered=(conv[:2]+vault[:2]+conv[2:]+vault[2:]) if conv else vault
    lines=saved.splitlines() if saved else []
    used=sum(len(line)+1 for line in lines)
    for line in ordered:
        if used+len(line)+1>max_chars:
            continue
        lines.append(line)
        used+=len(line)+1
    return "\n".join(lines)
