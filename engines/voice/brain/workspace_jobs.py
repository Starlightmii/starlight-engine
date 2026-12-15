"""Bounded asynchronous jobs using exactly the isolated workspace shell.

A start is an accepted job, not completion. Stopping speech doesn't cancel
an explicitly started job. Only explicit stop, its deadline or process
shutdown does. Job identities and terminal receipts survive in task_runtime;
the live stdout buffer is intentionally ephemeral.
"""
from __future__ import annotations
from dataclasses import dataclass,field
import secrets
import threading
import time
from . import task_runtime,workspace

_LOCK=threading.RLock()
_JOBS={}
_MAX_JOBS=12
_TTL=600

@dataclass
class Job:
    id:str
    scope:str
    store:object
    cancel:threading.Event=field(default_factory=threading.Event)
    done:threading.Event=field(default_factory=threading.Event)
    started:float=field(default_factory=time.monotonic)
    status:str="running"
    output:bytearray=field(default_factory=bytearray)
    result:dict=field(default_factory=dict)

def _purge():
    now=time.monotonic()
    for ident,j in list(_JOBS.items()):
        if j.done.is_set() and now-j.started>_TTL:_JOBS.pop(ident,None)
    while len(_JOBS)>=_MAX_JOBS:
        old=next((i for i,j in _JOBS.items() if j.done.is_set()),None)
        if old is None:break
        _JOBS.pop(old,None)

def busy():
    with _LOCK:return any(not j.done.is_set() for j in _JOBS.values())

def _snapshot(j):
    with _LOCK:
        return {"job_id":j.id,**j.result,"status":j.status,"running":not j.done.is_set(),
                "elapsed_s":round(time.monotonic()-j.started,2),
                "output":bytes(j.output[-workspace.MAX_RESULT:]).decode("utf-8","replace"),
                "sandbox":"workspace-write, no network"}

def start(command,cwd=".",timeout=60):
    turn=task_runtime.current()
    if not turn or turn.provider!="local" or not turn.opened:
        return {"error":"A managed job requires a local owner task"}
    if not isinstance(command,str) or not command.strip() or len(command)>4000:
        return {"error":"Provide a bounded shell command"}
    if type(timeout) is not int or not 1<=timeout<=120:return {"error":"Timeout must be 1–120 seconds"}
    with _LOCK:
        _purge()
        if busy():return {"error":"A workspace job is already running; inspect or stop it first"}
        if len(_JOBS)>=_MAX_JOBS:return {"error":"Workspace job limit reached"}
        try:reservation=workspace.reserve()
        except workspace.WorkspaceBusy as exc:return {"error":str(exc)}
        transferred=False
        try:
            if not workspace.path(cwd).is_dir():return {"error":"Workspace job cwd must be a directory"}
            ident=secrets.token_hex(6)
            j=Job(ident,turn.scope,turn.store)
            turn.store.start_job(turn,ident)
            _JOBS[ident]=j
            def capture(chunk):
                with _LOCK:
                    j.output.extend(chunk)
                    if len(j.output)>workspace.MAX_RESULT:del j.output[:-workspace.MAX_RESULT]
            def work():
                try:
                    with workspace.interruptible(j.cancel.is_set):
                        result=workspace.shell(command,timeout=timeout,cwd=cwd,on_output=capture,
                                               _reservation=reservation)
                    status=("cancelled" if result.get("cancelled") else
                            "completed" if result.get("returncode")==0 and not result.get("limited") else "error")
                except Exception as exc:
                    result={"error":type(exc).__name__};status="error"
                try:j.store.job_update(j.id,status,result)
                except Exception:
                    status="interrupted";result={"error":"Could not persist job result"}
                finally:
                    # Release even if the terminal receipt failed. Keep the
                    # observed live state conservative and never replay.
                    with _LOCK:
                        j.result={k:v for k,v in result.items() if k!="output"}
                        j.status=status
                        reservation.release()
                        j.done.set()
            try:
                threading.Thread(target=work,name="starlight-job-"+ident,daemon=True).start()
                transferred=True
            except Exception:
                _JOBS.pop(ident,None)
                turn.store.job_update(ident,"error",{"error":"Could not start worker"})
                raise
            return {"job_id":ident,"status":"running","running":True,
                    "message":"Job accepted. Inspect status for actual completion."}
        finally:
            # Only a successfully started worker inherits this reservation.
            if not transferred:reservation.release()

def context(path):
    """Bounded private job evidence, independent of the latest chat task."""
    turn=task_runtime.current()
    if not turn or turn.provider!="local":return []
    scope=task_runtime.scope_key(path)
    if turn.scope!=scope:return []
    try:
        file=task_runtime.state_path()
        if not file.exists():return []
        rows=(turn.store or task_runtime.Store(file,read_only=True)).job_context(scope)
    except (OSError,RuntimeError,ValueError,task_runtime.sqlite3.Error):
        rows=[]
    by_id={r["job_id"]:r for r in rows}
    with _LOCK:
        for ident,job in _JOBS.items():
            if job.scope!=scope:continue
            if ident not in by_id and job.done.is_set():continue
            row=by_id.setdefault(ident,{"job_id":ident})
            row.update(status=job.status,running=not job.done.is_set(),
                       elapsed_s=round(time.monotonic()-job.started,2))
            if job.done.is_set() and type(job.result.get("returncode")) is int:
                row["returncode"]=job.result["returncode"]
    ordered=sorted(by_id.values(),key=lambda r:r.get("status") not in ("running","stopping"))
    return ordered[:3]

def public_snapshot():
    """Only lifecycle metadata; no goals, paths, command text or stdout."""
    with _LOCK:
        return [{"job_id":j.id,"status":j.status,
                 "running":not j.done.is_set(),
                 "elapsed_s":round(time.monotonic()-j.started,2)}
                for j in list(_JOBS.values())[-3:]]

def _saved_projection(saved, scope):
    if saved.get("environment") == "host":
        from . import host_sessions
        observed = host_sessions.owned_state(saved["job_id"], scope)
        return {**saved, **(observed if observed is not None else {
            **task_runtime.archived_process_state(saved), "live_handle": False}),
            "output_available": False}
    return {**saved, "running": False, "output_available": False}


def control(action,job_id="",wait_ms=0):
    turn=task_runtime.current()
    if not turn or turn.provider!="local":return {"error":"Managed jobs require the local owner"}
    if action=="list":
        with _LOCK:live=[_snapshot(j) for j in _JOBS.values() if j.scope==turn.scope]
        known={j["job_id"] for j in live}
        saved=(turn.store or task_runtime.Store()).jobs(turn.scope,5)
        for row in saved:
            if row["job_id"] not in known:
                live.append(_saved_projection(row, turn.scope))
        return {"jobs":live[-12:]}
    if len(job_id)!=12 or any(c not in "0123456789abcdef" for c in job_id):
        return {"error":"Provide a job ID from a start or list result"}
    with _LOCK:j=_JOBS.get(job_id)
    if not j or j.scope!=turn.scope:
        if action=="stop":return {"error":"No live job with that ID; inspect the durable receipt"}
        saved=(turn.store or task_runtime.Store()).job(turn.scope,job_id)
        if saved:
            return _saved_projection(saved, turn.scope)
        return {"error":"Unknown job ID; use workspace_process action=list or inspect a task ID with task_state"}
    if action=="stop":
        j.cancel.set()
        with _LOCK:
            stopping=not j.done.is_set()
            if stopping:j.status="stopping"
        if stopping:
            try:j.store.job_update(j.id,"stopping",{})
            except (OSError,RuntimeError,task_runtime.sqlite3.Error):
                # Cancellation was delivered to the live worker. It owns
                # the terminal receipt; do not claim it has stopped yet.
                pass
    elif action!="status":return {"error":"Unknown job action"}
    j.done.wait(min(2,max(0,wait_ms/1000)))
    return _snapshot(j)
