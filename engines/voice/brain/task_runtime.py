"""Private, durable task/operation ledger for the local owner.

This is evidence, not an execution queue. A crash leaves an uncertain
operation that must be observed again, never blindly replayed. Raw tool
arguments, stdout, model prompts, credentials and reasoning are not stored.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time
from . import plans, background_reasoning, program_preview

MAX_TASKS=500
MAX_AGE=30*86400
_CURRENT=ContextVar("starlight_durable_task", default=None)
TERMINAL={"completed","partial","error","cancelled","approval","interrupted"}


def archived_process_state(receipt):
    """A lost live handle conveys no authority and does not prove an OS exit."""
    exited = type(receipt.get("returncode")) is int
    return {"running": False if exited else None,
            "process_state": "exited" if exited else "unknown"}

RECEIPT_FIELDS={
    "path","written","edited","sha256","bytes","verified","returncode",
    "observed_ms","output_samples","distinct_rgb","checks",
    "limited","cancelled","cwd","window_verified","focused","closed",
    "playback_verified","player_state","status","tool_status","kind","id",
    "job_id","running","application","desktop_id","output_check",
    "format_check","artifact_check","duration_ms","total_matches",
    "artifact","url","browser","page_title_verified","environment","window_class","window_address","launched",
    "child_state","command_finished",
    "pid","session_id","output_file","output_bytes","retained_bytes","log_truncated",
    "output_incomplete","timed_out","signal","persistence_error","input_bytes","input_complete",
    "execution_uncertain","retry_original","cleanup_complete","output_expired",
    "error_code","error_type","stage","execution_started",
    "execution_state","verification_state","stdout_complete","stdout_bytes","stderr_bytes",
    "inference_provider","inference_model","admin_review",
    "semantic_check","semantic_review","semantic_path","semantic_sha256",
}

def _bounded(value,limit=240):
    return " ".join(str(value).split())[:limit]

def scope_key(path):
    return hashlib.sha256(str(Path(path).expanduser().absolute()).encode()).hexdigest()

def _process_identity(pid):
    try:
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        fields=Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()
        if fields[0]=="Z":return None
        return f"{boot}:{pid}:{fields[19]}"
    except (OSError,IndexError,ValueError):
        return None

def _live(identity):
    try:pid=int(identity.split(":")[1])
    except (AttributeError,IndexError,ValueError):return False
    return _process_identity(pid)==identity

def state_path():
    x=Path(os.environ.get("XDG_STATE_HOME",""))
    if not x.is_absolute():x=Path.home()/".local/state"
    folder=x/"starlight"/"tasks"
    folder.mkdir(parents=True,mode=0o700,exist_ok=True)
    info=folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise RuntimeError("Task ledger directory must be private and owner-only")
    return folder/"ledger.sqlite3"

def _check_private(path,create=False):
    if create:
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        os.close(fd)
    info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1:
        raise RuntimeError("Unsafe task ledger file")

def _receipt(result):
    if not isinstance(result,dict):return {}
    # Nested checks contain excerpts; retain booleans only, not private text.
    out={}
    for key in RECEIPT_FIELDS.intersection(result):
        v=result[key]
        if key in ("error_code","error_type","stage"):
            if isinstance(v,str):out[key]=_bounded(v,80)
            continue
        if key=="execution_started":
            if type(v) is bool:out[key]=v
            continue
        if key=="checks" and isinstance(v,dict):
            out[key]={k:x for k,x in v.items() if k in (*program_preview.CHECKS,*program_preview.NUMERIC) and type(x) is bool}
        elif isinstance(v,dict):
            out[key]={k:x for k,x in v.items() if k in ("matched","verified") and type(x) is bool}
        elif type(v) in (bool,int,float) or v is None:
            out[key]=v
        elif isinstance(v,str):out[key]=_bounded(v,240)
    if "error" in result:out["error_present"]=True
    return out

class Store:
    def __init__(self,path=None,*,read_only=False):
        self.path=Path(path) if path else state_path()
        self.read_only=read_only
        if read_only:
            # History projection must not create tables, obtain a writer
            # lock, recover crashed tasks or prune unrelated receipts.
            _check_private(self.path)
            return
        try:_check_private(self.path)
        except FileNotFoundError:
            try:_check_private(self.path,create=True)
            except FileExistsError:_check_private(self.path)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks(
              id TEXT PRIMARY KEY, scope TEXT NOT NULL, persona TEXT NOT NULL,
              goal TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
              owner TEXT NOT NULL, status TEXT NOT NULL, started REAL NOT NULL, updated REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS tasks_scope ON tasks(scope,updated DESC);
            CREATE TABLE IF NOT EXISTS operations(
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
              tool TEXT NOT NULL, args_hash TEXT NOT NULL, status TEXT NOT NULL,
              receipt TEXT NOT NULL DEFAULT '{}', started REAL NOT NULL, updated REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS operations_task ON operations(task_id,started);
            CREATE TABLE IF NOT EXISTS jobs(
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
              owner TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT NOT NULL DEFAULT '{}',
              started REAL NOT NULL, updated REAL NOT NULL);
            """)
            plans.install(db)
            background_reasoning.install(db)
        self.recover()

    @contextmanager
    def connect(self):
        _check_private(self.path)
        for suffix in ("-wal","-shm","-journal"):
            candidate=Path(str(self.path)+suffix)
            if candidate.exists() or candidate.is_symlink():_check_private(candidate)
        if self.read_only:
            db=sqlite3.connect(self.path.absolute().as_uri()+"?mode=ro",uri=True,timeout=.25)
        else:
            # Concurrent UI turns serialize on the WAL writer lock; a 2 s
            # busy timeout spuriously failed whole turns with "database
            # is locked". 15 s absorbs recover()/begin() contention.
            db=sqlite3.connect(self.path,timeout=15)
        db.row_factory=sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if self.read_only:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
            else:
                db.execute("PRAGMA synchronous=FULL")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:db.close()

    def recover(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now=time.time()
            for row in db.execute("SELECT id,owner FROM tasks WHERE status='running'").fetchall():
                if not _live(row["owner"]):
                    db.execute("UPDATE tasks SET status='interrupted',updated=? WHERE id=?",(now,row["id"]))
                    db.execute("UPDATE operations SET status='uncertain',updated=? WHERE task_id=? AND status='running'",(now,row["id"]))
            for row in db.execute("SELECT id,owner FROM jobs WHERE status IN ('running','stopping')").fetchall():
                if not _live(row["owner"]):
                    db.execute("UPDATE jobs SET status='interrupted',updated=? WHERE id=?",(now,row["id"]))
            plans.recover(db,now)
            background_reasoning.recover(db,now,_live)
            # Keep operation evidence referenced by any retained plan.
            # Do not prune tasks with an active job.
            db.execute("""DELETE FROM tasks WHERE status<>'running' AND updated<?
              AND NOT EXISTS(SELECT 1 FROM jobs WHERE task_id=tasks.id AND status IN ('running','stopping'))
              AND NOT EXISTS(SELECT 1 FROM reasoning_jobs WHERE task_id=tasks.id AND status IN ('queued','running','yielding','stopping'))
              AND NOT EXISTS(SELECT 1 FROM operations o JOIN plan_operations p ON p.operation_id=o.id WHERE o.task_id=tasks.id)""",(now-MAX_AGE,))
            db.execute("""DELETE FROM tasks WHERE id IN (
              SELECT id FROM tasks WHERE status<>'running' AND NOT EXISTS(
              SELECT 1 FROM jobs WHERE task_id=tasks.id AND status IN ('running','stopping'))
              AND NOT EXISTS(SELECT 1 FROM reasoning_jobs WHERE task_id=tasks.id AND status IN ('queued','running','yielding','stopping'))
              AND NOT EXISTS(SELECT 1 FROM operations o JOIN plan_operations p ON p.operation_id=o.id WHERE o.task_id=tasks.id)
              ORDER BY updated DESC LIMIT -1 OFFSET ?)""",(MAX_TASKS,))

    def begin(self,turn,tool,args,*,read_only=False):
        ident=secrets.token_hex(12)
        now=time.time()
        digest=hashlib.sha256(json.dumps(args,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT OR IGNORE INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)""",
                       (turn.id,turn.scope,turn.persona,turn.goal,turn.provider,turn.model,turn.owner,"running",now,now))
            db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,?)",
                       (ident,turn.id,tool,digest,"running","{}",now,now))
            linked=plans.link(db,turn,tool,args,ident,read_only)
            db.execute("UPDATE tasks SET updated=? WHERE id=?",(now,turn.id))
        turn.evidence_id=ident if linked else None
        return ident

    def finish(self,ident,status,result,*,continue_contract=False):
        if status not in {"completed","error","observed","approval","cancelled","uncertain"}:status="uncertain"
        now=time.time()
        with self.connect() as db:
            changed=db.execute("UPDATE operations SET status=?,receipt=?,updated=? WHERE id=? AND status='running'",
                              (status,json.dumps(_receipt(result),ensure_ascii=False),now,ident)).rowcount
            if changed!=1:raise RuntimeError("Task operation receipt could not be committed")
            db.execute("UPDATE tasks SET updated=? WHERE id=(SELECT task_id FROM operations WHERE id=?)",(now,ident))
            return plans.finish_contract(db,ident,status,result,continue_contract=continue_contract)

    def close_task(self,ident,status):
        if status not in TERMINAL:status="interrupted"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            uncertain=db.execute("SELECT COUNT(*) FROM operations WHERE task_id=? AND status IN ('running','uncertain')",(ident,)).fetchone()[0]
            if uncertain:status="interrupted"
            db.execute("UPDATE operations SET status='uncertain',updated=? WHERE task_id=? AND status='running'",(time.time(),ident))
            db.execute("UPDATE tasks SET status=?,updated=? WHERE id=? AND status='running'",(status,time.time(),ident))
            plans.release_task(db,ident,time.time())

    def start_job(self,turn,ident):
        now=time.time()
        with self.connect() as db:
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?)",(ident,turn.id,turn.owner,"running","{}",now,now))

    def job_update(self,ident,status,result):
        if status not in ("running","stopping","completed","error","cancelled","interrupted"):
            raise ValueError("Invalid job status")
        with self.connect() as db:
            db.execute("UPDATE jobs SET status=?,receipt=?,updated=? WHERE id=? AND status IN ('running','stopping')",
                       (status,json.dumps(_receipt(result),ensure_ascii=False),time.time(),ident))

    def job(self,scope,ident):
        with self.connect() as db:
            row=db.execute("SELECT j.id,j.status,j.receipt FROM jobs j JOIN tasks t ON t.id=j.task_id WHERE t.scope=? AND j.id=?",(scope,ident)).fetchone()
            if not row:return None
            return {"job_id":row["id"],"status":row["status"],**json.loads(row["receipt"])}

    def jobs(self,scope,limit=5):
        with self.connect() as db:
            rows=db.execute("""SELECT j.id,j.status,j.receipt FROM jobs j JOIN tasks t ON t.id=j.task_id
                WHERE t.scope=? ORDER BY j.updated DESC LIMIT ?""",
                (scope,max(1,min(12,int(limit))))).fetchall()
            return [{"job_id":r["id"],"status":r["status"],**json.loads(r["receipt"])} for r in rows]

    def job_context(self,scope,limit=3):
        """Active jobs first; recent terminal receipts remain discoverable
        even after unrelated tasks have completed. No arguments or stdout."""
        with self.connect() as db:
            rows=db.execute("""SELECT j.id,j.status,j.receipt,j.updated,j.owner,
                      t.id AS task_id,t.goal,t.persona
                FROM jobs j JOIN tasks t ON t.id=j.task_id
                WHERE t.scope=? AND (j.status IN ('running','stopping') OR j.updated>?)
                ORDER BY CASE WHEN j.status IN ('running','stopping') THEN 0 ELSE 1 END,
                         j.updated DESC LIMIT ?""",
                (scope,time.time()-86400,max(1,min(3,int(limit))))).fetchall()
        result=[]
        for r in rows:
            receipt=json.loads(r["receipt"])
            status=r["status"]
            if self.read_only and status in ("running","stopping") and not _live(r["owner"]):
                status="interrupted"
            row={"job_id":r["id"],"task_id":r["task_id"],"persona":r["persona"],
                 "goal":_bounded(r["goal"],140),"status":status,
                 "running":status in ("running","stopping")}
            if receipt.get("environment")=="host":
                from . import host_sessions
                observed = host_sessions.owned_state(r["id"], scope)
                row.update(observed if observed is not None else {
                    **archived_process_state(receipt), "live_handle": False})
                row["environment"] = "host"
            if type(receipt.get("returncode")) is int:row["returncode"]=receipt["returncode"]
            result.append(row)
        return result

    def recent(self,scope,limit=3,ident=None,exclude=None):
        with self.connect() as db:
            if ident:
                rows=db.execute("SELECT id,goal,persona,model,status,updated,owner FROM tasks WHERE scope=? AND id=?",(scope,ident)).fetchall()
            else:
                rows=db.execute("""SELECT id,goal,persona,model,status,updated,owner FROM tasks
                  WHERE scope=? AND id<>? ORDER BY updated DESC LIMIT ?""",
                  (scope,exclude or "",max(1,min(5,int(limit))))).fetchall()
            results=[]
            for r in rows:
                item=dict(r)
                owner=item.pop("owner")
                dead=self.read_only and item["status"]=="running" and not _live(owner)
                if dead:item["status"]="interrupted"
                item["operations"]=[{"tool":x["tool"],"status":"uncertain" if dead and x["status"]=="running" else x["status"],"receipt":json.loads(x["receipt"])}
                    for x in reversed(db.execute("SELECT tool,status,receipt FROM operations WHERE task_id=? ORDER BY started DESC LIMIT 8",(r["id"],)).fetchall())]
                item["jobs"]=[{"job_id":x["id"],"status":x["status"],"receipt":json.loads(x["receipt"])}
                    for x in db.execute("SELECT id,status,receipt FROM jobs WHERE task_id=? ORDER BY started DESC LIMIT 4",(r["id"],))]
                results.append(item)
            return results

@dataclass
class Turn:
    id:str
    scope:str
    persona:str
    goal:str
    owner:str
    provider:str=""
    model:str=""
    store:Store|None=None
    opened:bool=False
    outcome:str="interrupted"
    closed:bool=False
    plan_id:str|None=None
    evidence_id:str|None=None
    plan_budget:int=1
    plan_checkpoints:int=0
    plan_boundary:bool=False
    contract_arguments:list|None=None
    review_pending:bool=False
    review_ticket:object|None=None
    recovery_selection:object|None=None
    inference_provider:object|None=field(default=None,repr=False)
    provider_handoff:bool=False
    source_request:str=field(default="",repr=False)
    opened_pages:set=field(default_factory=set,repr=False)
    previews:program_preview.PreviewBook=field(default_factory=program_preview.PreviewBook,repr=False)

    def bind(self,p):
        if self.opened and self.provider and self.provider!=p.name:
            self.provider_handoff=True
        self.provider=p.name
        self.model=_bounded(p.model,200)
        self.inference_provider=p

    def begin(self,tool,args,*,read_only=False):
        if not self.provider:return None
        if self.provider!="local":
            from desktop import access
            if access.mode()!="system":return None
        if self.store is None:self.store=Store()
        self.evidence_id=None
        ident=self.store.begin(self,tool,args,read_only=read_only)
        self.opened=True
        return ident

    def finish(self,ident,status,result):
        if ident is None:return None
        more=bool(plans.batch_enabled() and self.contract_arguments
                  and self.plan_budget>self.plan_checkpoints+1)
        if self.provider_handoff:
            result={**result,"inference_provider":self.provider,"inference_model":self.model}
        checkpoint=self.store.finish(ident,status,result,continue_contract=more)
        if checkpoint:
            self.plan_boundary=checkpoint["progress"]["status"]!="active"
            if checkpoint["matched"]:self.plan_checkpoints+=1
        return checkpoint

def current():
    return _CURRENT.get()

@contextmanager
def turn(task_id,text,persona,path,owner=True):
    if not owner:
        token=_CURRENT.set(None)
        try:yield None
        finally:_CURRENT.reset(token)
        return
    identity=_process_identity(os.getpid())
    if identity is None:raise RuntimeError("Cannot identify local task owner")
    task=Turn(task_id,scope_key(path),_bounded(persona,20),_bounded(text,1000),identity)
    if background_reasoning.enabled():task.source_request=text
    token=_CURRENT.set(task)
    try:
        yield task
    finally:
        try:
            if task.opened and not task.closed:
                # If an earlier commit failed, leave running/uncertain rows
                # for recovery rather than masking the originating failure.
                try:task.store.close_task(task.id,task.outcome)
                except (OSError,sqlite3.Error,RuntimeError):pass
        finally:_CURRENT.reset(token)

def bind(p):
    task=current()
    if task:task.bind(p)

def begin(tool,args,*,read_only=False):
    task=current()
    return task.begin(tool,args,read_only=read_only) if task else None

def finish(ident,status,result):
    task=current()
    return task.finish(ident,status,result) if task else None

def complete(outcome):
    task=current()
    if task:
        task.outcome=outcome
        if task.opened:
            task.store.close_task(task.id,outcome)
            task.closed=True

def recent_context(path):
    # Read only if a ledger exists. No SQLite writes on an ordinary first chat.
    try:
        file=state_path()
        if not file.exists():return None
        task=current()
        if task and task.provider!="local":return None
        rows=Store(file,read_only=True).recent(scope_key(path),1,exclude=task.id if task else None)
        if not rows:return None
        row=rows[0]
        if time.time()-row["updated"]>86400:return None
        if row["status"]=="completed" and not any(j["status"] in ("running","stopping","interrupted") for j in row["jobs"]):
            return None
        if len(json.dumps(row,ensure_ascii=False))>2300:
            row["operations"]=row["operations"][-3:]
            row["jobs"]=row["jobs"][-2:]
        return row
    except (OSError,sqlite3.Error,RuntimeError,ValueError):return None

def inspect(path,action="recent",task_id=""):
    task=current()
    if not task or task.provider!="local":return {"error":"Task ledger is available only to the local owner"}
    if action=="inspect" and (len(task_id)!=12 or any(c not in "0123456789abcdef" for c in task_id)):
        return {"error":"Provide a task ID from recent results"}
    store=task.store or Store()
    scope=scope_key(path)
    if task_id:
        # A reference is resolved by stored identity, not by keywords in a
        # user's utterance. Read-only job inspection is safe here as well.
        known_job=store.job(scope,task_id)
        if known_job:
            if known_job.get("environment") == "host":
                from . import host_sessions
                observed = host_sessions.control("status", task_id, wait_ms=0)
                kind = "host_job"
            else:
                from . import workspace_jobs
                observed = workspace_jobs.control("status", task_id)
                kind = "workspace_job"
            return {"job": observed, "kind": kind,
                    "policy":"Observed job state; this did not rerun the command."}
        plan=plans.inspect_id(store,scope,task_id)
        if plan:
            return {"plan":plan,"kind":"saved_plan","policy":"Read-only plan evidence. Use task_plan resume only when the latest user authorizes continuation."}
        rows=store.recent(scope,1,ident=task_id,exclude=task.id)
        if not rows:return {"error":"Unknown task, plan or job ID in this owner's history"}
        return {"tasks":rows,"policy":"Historical evidence only. Re-observe uncertain actions before repeating them."}
    rows=store.recent(scope,3,exclude=task.id)
    from . import workspace_jobs
    # A short live job projection prevents a small model from reading the
    # task history repeatedly while looking for the process's actual output.
    jobs=[]
    for saved in store.jobs(scope,2):
        if saved.get("environment") == "host":
            from . import host_sessions
            info = host_sessions.control("status", saved["job_id"], wait_ms=0)
        else:
            info=workspace_jobs.control("status",saved["job_id"])
        if isinstance(info.get("output"),str) and len(info["output"])>500:
            info["output"]=info["output"][:500];info["output_truncated"]=True
        jobs.append(info)
    compact=[{k:r[k] for k in ("id","goal","status","updated","persona")} for r in rows]
    for row in compact:row["goal"]=row["goal"][:140]
    return {"jobs":jobs,"tasks":compact,"policy":"Use workspace_process status with job_id for live output; inspect task_id for operation receipts. Never replay uncertain actions automatically."}
