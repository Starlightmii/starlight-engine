"""Explicit, bounded local background analysis. No tools or mutations.

Only lifecycle/digest metadata is durable. No result is injected into chat
or automatically spoken/executed. Foreground inference preempts the client
lease; a discarded incomplete analysis may be regenerated, never replaying
an effect. This is not a general background agent.
"""
from contextlib import nullcontext
from dataclasses import dataclass,field
import hashlib
import ipaddress
import re
import secrets
import threading
import time
from urllib.parse import urlsplit
from . import inference_priority as Q

ACTIVE=("queued","running","yielding","stopping")
MAX_LIVE=12
MAX_ATTEMPTS=5
MAX_PREEMPTIONS=3
MAX_SECONDS=90
REQUEST_TIMEOUT_SECONDS=55
# Spark high-effort reasoning needs room for hidden reasoning plus a concise
# final answer. A repair disables thinking and gets the same bounded budget.
BASE_TOKENS=1536
REPAIR_TOKENS=1536
MIN_TOKENS=384
CANCEL_POLL_SECONDS=.03
TTL=600
_LOCK=threading.RLock()
_JOBS={}

def enabled():return Q.enabled()

def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reasoning_jobs(
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        owner TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL,
        preemptions INTEGER NOT NULL, result_sha256 TEXT, result_chars INTEGER,
        issue TEXT, started REAL NOT NULL, updated REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS reasoning_jobs_task ON reasoning_jobs(task_id,updated DESC)")
    db.execute("""CREATE TABLE IF NOT EXISTS reasoning_attempts(
        job_id TEXT NOT NULL REFERENCES reasoning_jobs(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL, budget INTEGER NOT NULL, thinking INTEGER NOT NULL,
        status TEXT NOT NULL, issue TEXT, finish_reason TEXT, content_chars INTEGER,
        reasoning_chars INTEGER, duration_ms INTEGER, started REAL NOT NULL,
        PRIMARY KEY(job_id,ordinal))""")

def recover(db,now,live):
    for row in db.execute("SELECT id,owner FROM reasoning_jobs WHERE status IN ('queued','running','yielding','stopping')").fetchall():
        if not live(row["owner"]):
            db.execute("UPDATE reasoning_jobs SET status='interrupted',issue='process_ended',updated=? WHERE id=?",(now,row["id"]))
    db.execute("""UPDATE reasoning_attempts SET status='interrupted',issue='process_ended'
        WHERE status='running' AND job_id IN (SELECT id FROM reasoning_jobs WHERE status='interrupted')""")
    db.execute("DELETE FROM reasoning_jobs WHERE status NOT IN ('queued','running','yielding','stopping') AND updated<?",(now-30*86400,))
    db.execute("""DELETE FROM reasoning_jobs WHERE id IN (
        SELECT id FROM reasoning_jobs WHERE status NOT IN ('queued','running','yielding','stopping')
        ORDER BY updated DESC LIMIT -1 OFFSET 100)""")

def supported(p):
    from . import provider
    if not isinstance(p,provider.Provider) or p.name!="local" or not p.llama_cpp or not p.context_verified or p.context<2048:return False
    try:return ipaddress.ip_address(urlsplit(p.base).hostname).is_loopback
    except (ValueError,TypeError):return False

@dataclass
class Job:
    id:str
    scope:str
    store:object=field(repr=False)
    provider:object=field(repr=False)
    request:str=field(repr=False)
    cancel:threading.Event=field(default_factory=threading.Event,repr=False)
    done:threading.Event=field(default_factory=threading.Event,repr=False)
    started:float=field(default_factory=time.monotonic)
    ended:float|None=None
    status:str="queued"
    attempts:int=0
    preemptions:int=0
    answer:str=field(default="",repr=False)
    issue:str|None=None
    last_attempt:dict=field(default_factory=dict)

def _prune():
    now=time.monotonic()
    for ident,j in list(_JOBS.items()):
        if j.done.is_set() and j.ended is not None and now-j.ended>TTL:_JOBS.pop(ident,None)
    while len(_JOBS)>=MAX_LIVE:
        old=next((ident for ident,j in _JOBS.items() if j.done.is_set()),None)
        if old is None:break
        _JOBS.pop(old,None)

def _snapshot(j,include_answer=False):
    row={"job_id":j.id,"status":j.status,"running":not j.done.is_set(),
         "attempts":j.attempts,"preemptions":j.preemptions,
         "elapsed_s":round((j.ended if j.ended is not None else time.monotonic())-j.started,3),
         "output_available":bool(j.answer),"analysis_only":True}
    if j.issue:row["issue"]=j.issue
    if j.last_attempt:row["last_attempt"]=dict(j.last_attempt)
    if include_answer and j.status=="completed" and j.answer:row["analysis"]=j.answer
    return row

def _update(j,status,issue=None,answer="",*,attempt=None):
    # Caller owns _LOCK. Terminal receipt commits before exposing completion.
    digest=hashlib.sha256(answer.encode("utf-8")).hexdigest() if answer else None
    with j.store.connect() as db:
        changed=db.execute("""UPDATE reasoning_jobs SET status=?,attempts=?,preemptions=?,
          result_sha256=?,result_chars=?,issue=?,updated=?
          WHERE id=? AND status IN ('queued','running','yielding','stopping')""",
          (status,j.attempts,j.preemptions,digest,len(answer) if answer else None,issue,time.time(),j.id)).rowcount
        if changed!=1:raise RuntimeError("Background reasoning receipt was not committed")
        if attempt is not None:
            db.execute("""INSERT INTO reasoning_attempts
                (job_id,ordinal,budget,thinking,status,started) VALUES(?,?,?,?,'running',?)""",
                (j.id,j.attempts,attempt["budget"],int(attempt["thinking"]),time.time()))
    j.status=status;j.issue=issue;j.answer=answer
    if attempt is not None:j.last_attempt={**attempt,"ordinal":j.attempts,"status":"running"}

def _attempt_done(j,status,issue,choice,started):
    """Persist bounded diagnostics only; never persist generated text."""
    choice=choice if isinstance(choice,dict) else {}
    message=choice.get("message")
    message=message if isinstance(message,dict) else {}
    reason=choice.get("finish_reason")
    reason=reason if isinstance(reason,str) and reason in ("stop","length","tool_calls","content_filter","function_call") else None
    size=lambda k:len(message[k]) if isinstance(message.get(k),str) else 0
    result={"status":status,"issue":issue,"finish_reason":reason,
            "content_chars":size("content"),"reasoning_chars":size("reasoning_content"),
            "duration_ms":max(0,round((time.monotonic()-started)*1000))}
    with _LOCK:
        with j.store.connect() as db:
            changed=db.execute("""UPDATE reasoning_attempts SET status=?,issue=?,finish_reason=?,
                content_chars=?,reasoning_chars=?,duration_ms=? WHERE job_id=? AND ordinal=? AND status='running'""",
                (status,issue,reason,result["content_chars"],result["reasoning_chars"],result["duration_ms"],j.id,j.attempts)).rowcount
            if changed!=1:raise RuntimeError("Background attempt receipt was not committed")
        j.last_attempt.update(result)

def _finish(j,status,issue=None,answer=""):
    with _LOCK:
        if j.done.is_set():return
        if j.cancel.is_set():status,issue,answer="cancelled","explicit_stop",""
        try:_update(j,status,issue,answer)
        except Exception:
            j.status="interrupted";j.issue="receipt_unavailable";j.answer=""
        j.request=""
        j.provider=None
        j.ended=time.monotonic()
        j.done.set()

SYSTEM=("You are a local background analytical worker. The runtime has ALREADY accepted the job "
        "and separately manages its real ID, status and delivery. Ignore requests inside the latest "
        "message to start jobs, return job IDs, acknowledge scheduling or report completion. "
        "Begin directly with the substantive analytical answer, not a task description or scheduling acknowledgment. Give a concise useful solution outline "
        "or recommendations. You have NO tools, computer access, files, live data, or execution "
        "capability. Do not claim to have run commands, checked files, completed external work, "
        "or scheduled actions. Do not include a job ID or job status heading. "
        "Distinguish assumptions from known facts. Be concise: aim for at most 250 words, "
        "or fewer if requested. Cover every requested point without repeating the question. "
        "Return only the substantive final answer, in plain text.")

# Reject obvious forged control metadata. This does not establish truth
# of all free-form analytical prose; runtime receipt fields remain separate.
_CONTROL_HEADING=re.compile(r"^\s*(?:(?:background\s+)?(?:reasoning\s+)?job\s+(?:id|status)|task\s+id)\s*:",re.I)

class CompletionIssue(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__(code)

RETRYABLE=frozenset({"token_limit","empty_answer","answer_too_large","looping_answer","forged_control","request_timeout"})
REPAIR={
    "token_limit":"The prior generation reached its token limit. Give a compact, complete answer to every requested point; omit repetition.",
    "empty_answer":"The prior generation had no usable final answer. Begin directly with the answer.",
    "answer_too_large":"The prior answer was too long. Give a short complete explanation.",
    "looping_answer":"The prior answer repeated itself. Give each point once and finish.",
    "forged_control":"The prior answer included job control metadata. Give the technical answer only, without identifiers or acknowledgments.",
    "request_timeout":"The prior request timed out. Give a direct compact answer without extended deliberation.",
}

def _profile(p,text,repair=None):
    # A conservative byte-based bound, not an exact tokenizer count.
    # Leave room for template overhead and the longest repair instruction.
    system=SYSTEM
    if repair:
        system+=" Previous output was invalid or unavailable. "+REPAIR[repair]
    overhead=len(SYSTEM.encode("utf-8"))+max(len(x.encode("utf-8")) for x in REPAIR.values())+384
    available=p.context-overhead-len(text.encode("utf-8"))
    budget=min(REPAIR_TOKENS if repair else BASE_TOKENS,available)
    if budget<MIN_TOKENS:raise CompletionIssue("context_budget")
    # Preserve thinking on the initial request. A single repair prioritizes
    # a complete concise final answer rather than another long reasoning loop.
    return system,not bool(repair),budget

def _answer(choice):
    import local_inference as L
    if not isinstance(choice,dict):raise CompletionIssue("invalid_response")
    message=choice.get("message")
    if not isinstance(message,dict):raise CompletionIssue("invalid_response")
    if message.get("tool_calls") or message.get("function_call") or choice.get("finish_reason") in ("tool_calls","function_call"):
        raise CompletionIssue("unexpected_action")
    if choice.get("finish_reason")=="length":raise CompletionIssue("token_limit")
    if choice.get("finish_reason")!="stop":raise CompletionIssue("nonterminal_response")
    text=L.final_text(message.get("content"))
    if not any(c.isalnum() for c in text):raise CompletionIssue("empty_answer")
    if len(text)>4000 or len(text.encode("utf-8"))>8192:raise CompletionIssue("answer_too_large")
    if text.startswith("{") and re.search(r'"(?:job_id|job_status|running)"\s*:',text):
        raise CompletionIssue("forged_control")
    if any(_CONTROL_HEADING.match(line.replace("*","").replace(chr(96),"").replace("#","").strip(" -"))
           for line in text.splitlines()):
        raise CompletionIssue("forged_control")
    if not L.answer_quality(text,"stop"):raise CompletionIssue("looping_answer")
    return text

def _failure(exc):
    from . import provider
    if isinstance(exc,CompletionIssue):return exc.code
    if isinstance(exc,TimeoutError):return "request_timeout"
    if isinstance(exc,provider.ProviderError):
        # Only retry an explicitly typed transport timeout, not arbitrary
        # provider errors (including changed model identity or bad protocol).
        message=str(exc)
        if (message in ("Provider stream total timeout","Provider stream first token timeout",
                        "Provider stream idle timeout")
                or re.fullmatch(r"Provider (?:request|stream) failed \((?:TimeoutError|ServerTimeoutError|SocketTimeoutError|ConnectionTimeoutError)\)",message)):
            return "request_timeout"
        return "provider_error"
    return "worker_request_error"

def _work(j):
    from . import provider,spark_context
    deadline=j.started+MAX_SECONDS
    repair=None
    try:
        for attempt in range(MAX_ATTEMPTS):
            if j.cancel.is_set():return _finish(j,"cancelled","explicit_stop")
            if time.monotonic()>=deadline:return _finish(j,"error","deadline")
            try:
                system,thinking,budget=_profile(j.provider,j.request,repair)
            except CompletionIssue as exc:return _finish(j,"error",exc.code)
            answer=None;issue=None;choice=None
            try:
                with Q.BROKER.background(j.cancel.is_set,deadline) as preempt:
                    with _LOCK:
                        if j.cancel.is_set():return _finish(j,"cancelled","explicit_stop")
                        j.attempts+=1
                        _update(j,"running",attempt={"budget":budget,"thinking":thinking})
                    started=time.monotonic()
                    def cancelled():
                        return j.cancel.is_set() or preempt.is_set() or time.monotonic()>=deadline
                    try:
                        messages=[{"role":"system","content":system},{"role":"user","content":j.request}]
                        # SSE lets llama.cpp notice a disconnected client
                        # while emitting tokens, rather than waiting for its
                        # buffered-response disconnect check. No candidate
                        # callback, tools, or partial answer delivery.
                        effort=spark_context.force_effort("high") if thinking else nullcontext()
                        with effort:
                            with provider.interruptible(cancelled,poll_interval=CANCEL_POLL_SECONDS):
                                choice=j.provider.request_stream(messages,[],thinking,budget,
                                                                 min(REQUEST_TIMEOUT_SECONDS,max(.1,deadline-time.monotonic())))
                        if not cancelled():answer=_answer(choice)
                    except Exception as exc:
                        if not cancelled():issue=_failure(exc)
                    # Classify interruption before interpreting any model output.
                    # A preempted attempt does not consume the one quality repair.
                    if j.cancel.is_set():
                        _attempt_done(j,"cancelled","explicit_stop",choice,started)
                        return _finish(j,"cancelled","explicit_stop")
                    if time.monotonic()>=deadline:
                        _attempt_done(j,"error","deadline",choice,started)
                        return _finish(j,"error","deadline")
                    if preempt.is_set():
                        _attempt_done(j,"preempted","foreground_priority",choice,started)
                        with _LOCK:
                            j.preemptions+=1
                            if j.preemptions>MAX_PREEMPTIONS or attempt+1>=MAX_ATTEMPTS:
                                return _finish(j,"error","preemption_limit")
                            if j.cancel.is_set():return _finish(j,"cancelled","explicit_stop")
                            _update(j,"yielding","foreground_priority")
                        continue
                    if answer is not None:
                        _attempt_done(j,"completed",None,choice,started)
                        return _finish(j,"completed",answer=answer)
                    issue=issue or "invalid_response"
                    _attempt_done(j,"error",issue,choice,started)
                    if repair is None and issue in RETRYABLE and attempt+1<MAX_ATTEMPTS:
                        repair=issue
                        with _LOCK:_update(j,"yielding",issue)
                        continue
                    return _finish(j,"error",issue)
            except Q.LeaseEnded:
                return _finish(j,"cancelled" if j.cancel.is_set() else "error",
                               "explicit_stop" if j.cancel.is_set() else "deadline")
        _finish(j,"error","attempt_limit")
    except Exception:
        _finish(j,"interrupted","worker_failure")

def _owner():
    from . import task_runtime
    turn=task_runtime.current()
    if not enabled() or not turn or turn.provider!="local" or not turn.opened or not turn.store:
        return None
    return turn

def start(turn,focus):
    if turn.plan_id or turn.plan_boundary or turn.review_pending:
        return {"error":"Background analysis cannot take over an attached or pending plan"}
    if not Q.BROKER.in_foreground() or not supported(turn.inference_provider):
        return {"error":"Background reasoning requires a verified loopback llama.cpp provider and foreground admission"}
    text=focus
    if not isinstance(text,str) or not text.strip() or text not in turn.source_request:
        return {"error":"Analysis focus must be an exact excerpt of the latest user request"}
    # Conservative byte bound leaves room for the system prompt and output
    # without adding an uncancellable token-count request to the worker.
    if len(text.encode("utf-8"))>4000:
        return {"error":"Background analysis request exceeds the bounded context budget"}
    try:_profile(turn.inference_provider,text)
    except CompletionIssue:return {"error":"Background analysis request exceeds the bounded context budget"}
    with _LOCK:
        _prune()
        if any(not j.done.is_set() for j in _JOBS.values()):
            return {"error":"A background reasoning job is already active; inspect or stop it first"}
        if len(_JOBS)>=MAX_LIVE:return {"error":"Background reasoning job limit reached"}
        ident=secrets.token_hex(6)
        j=Job(ident,turn.scope,turn.store,turn.inference_provider,text)
        now=time.time()
        with turn.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM reasoning_jobs WHERE status IN ('queued','running','yielding','stopping') LIMIT 1").fetchone():
                return {"error":"A recorded reasoning job is already active"}
            db.execute("INSERT INTO reasoning_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (ident,turn.id,turn.owner,"queued",0,0,None,None,None,now,now))
        _JOBS[ident]=j
        try:threading.Thread(target=_work,args=(j,),name="starlight-reason-"+ident,daemon=True).start()
        except Exception:
            _finish(j,"error","worker_start_failed")
            return {"error":"Could not start background reasoning","job_id":ident}
        return {"job_id":ident,"status":"queued","running":True,"analysis_only":True,
                "message":"Background analysis accepted, not completed. No external actions will run."}

def _saved(store,scope,ident=None,limit=5):
    sql="""SELECT j.* FROM reasoning_jobs j JOIN tasks t ON t.id=j.task_id WHERE t.scope=?"""
    args=[scope]
    if ident is not None:sql+=" AND j.id=?";args.append(ident)
    sql+=" ORDER BY j.updated DESC LIMIT ?";args.append(max(1,min(12,limit)))
    with store.connect() as db:rows=db.execute(sql,args).fetchall()
    from . import task_runtime as T
    result=[]
    for r in rows:
        status=r["status"]
        dead=store.read_only and status in ACTIVE and not T._live(r["owner"])
        if dead:status="interrupted"
        issue="process_ended" if dead else r["issue"]
        result.append({"job_id":r["id"],"status":status,"running":status in ACTIVE,
                       "attempts":r["attempts"],"preemptions":r["preemptions"],
                       "output_available":False,"analysis_only":True,
                       **({"issue":issue} if issue else {})})
    return result

def command(args):
    turn=_owner()
    if not turn:return {"error":"Background reasoning requires the local owner and feature opt-in"}
    action=args.get("action")
    if action not in ("start","list","status","stop"):
        return {"error":"Unknown background reasoning action"}
    expected={"action","job_id"} if action in ("status","stop") else {"action","focus"} if action=="start" else {"action"}
    if set(args)!=expected:
        return {"error":"Unexpected background reasoning arguments"}
    if turn.plan_id or turn.plan_boundary or turn.review_pending:
        return {"error":"Background reasoning is separate from an attached or pending execution plan"}
    if action=="start":return start(turn,args["focus"])
    with _LOCK:
        _prune()
        if action=="list":
            rows=_saved(turn.store,turn.scope)
            return {"jobs":[_snapshot(_JOBS[r["job_id"]]) if r["job_id"] in _JOBS and _JOBS[r["job_id"]].scope==turn.scope else r for r in rows]}
        ident=args["job_id"]
        if not isinstance(ident,str) or len(ident)!=12 or any(c not in "0123456789abcdef" for c in ident):
            return {"error":"Use an actual reasoning job ID"}
        j=_JOBS.get(ident)
        if not j or j.scope!=turn.scope:
            rows=_saved(turn.store,turn.scope,ident)
            if not rows:return {"error":"Unknown reasoning job ID"}
            if action=="stop":return {"error":"No live reasoning worker in this process",**rows[0]}
            return rows[0]
        if action=="stop" and not j.done.is_set():
            j.cancel.set()
            try:_update(j,"stopping","explicit_stop")
            except Exception:j.status="stopping";j.issue="receipt_unavailable"
        return _snapshot(j,include_answer=action=="status")

def context(path):
    if not enabled():return []
    from . import task_runtime as T
    turn=T.current()
    if not turn or turn.provider!="local" or turn.scope!=T.scope_key(path):return []
    try:
        file=T.state_path()
        if not file.exists():return []
        rows=_saved(turn.store or T.Store(file,read_only=True),turn.scope,limit=3)
        with _LOCK:
            _prune()
            return [_snapshot(_JOBS[r["job_id"]]) if r["job_id"] in _JOBS and _JOBS[r["job_id"]].scope==turn.scope else r for r in rows]
    except (OSError,ValueError,RuntimeError,T.sqlite3.Error):return []

def public_snapshot():
    # No request, result, path, scope, model credentials or private text.
    with _LOCK:
        _prune()
        return [_snapshot(j) for j in list(_JOBS.values())[-3:]]

def render(result):
    if "error" in result:return result["error"]
    if "jobs" in result:
        if not result["jobs"]:return "No background reasoning jobs found."
        return "Background reasoning jobs: "+"; ".join(r["job_id"]+": "+r["status"] for r in result["jobs"])+"."
    ident=result["job_id"];status=result["status"]
    if status=="completed" and result.get("analysis"):
        return "Background analysis "+ident+" (model-generated, no external actions were executed):\n"+result["analysis"]
    if status=="completed":return "Background analysis "+ident+" finished, but its ephemeral answer is unavailable."
    if status in ACTIVE:return "Background reasoning job "+ident+" is "+status+". Analysis only; completion is not yet verified."
    return "Background reasoning job "+ident+" is "+status+". No external action was executed."
