"""Thread-safe, bounded public activity telemetry. No prompts or chain-of-thought."""
from __future__ import annotations
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
import threading
import time
import uuid

_lock=threading.RLock()
_active={}
_history=deque(maxlen=40)
_counts={"tasks":0,"tools":0,"completed":0,"errors":0,"approvals":0,"partial":0}
_current=ContextVar("starlight_activity",default=None)

def _clean(value,limit=100):
    return " ".join(str(value).split())[:limit]

def _record(task,phase,label,status="running",elapsed_ms=None):
    row={"id":task["id"],"persona":task["persona"],"phase":phase,
         "label":_clean(label),"status":status,"at":time.time()}
    if elapsed_ms is not None:row["ms"]=round(elapsed_ms)
    for key in ("provider","model","display_model"):
        if task.get(key):row[key]=task[key]
    with _lock:
        _history.append(row)
        if task["id"] in _active:
            _active[task["id"]].update(phase=phase,label=row["label"],status=status,updated=row["at"])
    return row

def bind_provider(p):
    """Label the in-flight task, independently from the live catalog."""
    task=_current.get()
    if not task:return
    labels={"provider":_clean(p.name,32),"model":_clean(p.model,200),
            "display_model":_clean(getattr(p,"display_model",None) or p.model,200)}
    with _lock:
        task.update(labels)
        if task["id"] in _active:_active[task["id"]].update(labels)

def stage(phase,label,status="running"):
    task=_current.get()
    if task: _record(task,phase,label,status)

def mark(status,label):
    task=_current.get()
    if task:
        task["outcome"]=status
        _record(task,"task",label,status)

@contextmanager
def task(persona,label="Local assistant"):
    prior=_current.get()
    if prior:
        yield prior
        return
    t={"id":uuid.uuid4().hex[:12],"persona":_clean(persona or "moonlight",20),
       "phase":"task","label":_clean(label),"status":"running",
       "started":time.time(),"updated":time.time(),"outcome":"completed"}
    tok=_current.set(t)
    with _lock:
        _active[t["id"]]=dict(t)
        _counts["tasks"]+=1
    _record(t,"task",label)
    try:
        yield t
    except GeneratorExit:
        t["outcome"]="cancelled"
        raise
    except BaseException:
        t["outcome"]="error"
        raise
    finally:
        outcome=t["outcome"]
        _record(t,"task",{"error":"Task failed","approval":"Awaiting terminal approval",
                          "completed":"Task finished","partial":"Task partially completed","cancelled":"Task cancelled"}.get(outcome,"Task ended"),
                outcome,(time.time()-t["started"])*1000)
        with _lock:
            _active.pop(t["id"],None)
            key={"error":"errors","approval":"approvals","completed":"completed","partial":"partial"}.get(outcome)
            if key:_counts[key]+=1
        _current.reset(tok)

@contextmanager
def tool(name):
    t=_current.get()
    start=time.monotonic()
    result={"status":"completed"}
    if t:
        with _lock:_counts["tools"]+=1
        _record(t,"tool",name)
    try:
        yield result
    except BaseException:
        result["status"]="error"
        raise
    finally:
        if t:
            status=result["status"]
            if status in ("approval","error"):t["outcome"]=status
            _record(t,"tool",name,status,(time.monotonic()-start)*1000)

def active_tasks():
    """Copy only public in-flight labels. No job, provider or disk reads."""
    with _lock:
        return [{k:v for k,v in a.items() if k!="outcome"} for a in _active.values()]


def snapshot():
    with _lock:
        active=active_tasks()
        data={"active":active,"recent":list(_history)[-24:],"counts":dict(_counts),
              "at":time.time()}
    # Don't take the job lock while holding the activity lock.
    from . import workspace_jobs
    data["background_jobs"]=workspace_jobs.public_snapshot()
    from . import background_reasoning,inference_priority
    if background_reasoning.enabled():
        data["reasoning_jobs"]=background_reasoning.public_snapshot()
        data["inference_priority"]=inference_priority.BROKER.snapshot()
    return data
