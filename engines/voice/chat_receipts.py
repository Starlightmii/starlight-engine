"""Bounded typed-chat receipts; never a command queue or replay mechanism.

The optional private disk index retains only admission and final outcome
metadata across service restarts. Full answers remain process-local.
An interrupted record does not establish whether an action took effect.
"""
from collections import OrderedDict
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

_ID=re.compile(r"[0-9a-f]{32}")
_TASK=re.compile(r"[0-9a-f]{12}")
TTL=900
MAX_RESULTS=64
MAX_RESULT_BYTES=256*1024
MAX_INDEX_BYTES=65536
_OUTCOMES={"completed","complete","success","partial","approval","cancelled",
           "interrupted","error","failed","unknown","uncertain"}

def valid(ident):
    return isinstance(ident,str) and _ID.fullmatch(ident) is not None

def default_index():
    base=Path(os.environ.get("XDG_STATE_HOME") or Path.home()/".local/state")
    return base/"starlight"/"chat-receipts-index.json"

def _summary(code,payload):
    meta=payload.get("agent") if isinstance(payload.get("agent"),dict) else {}
    result={}
    if type(code) is int and 100<=code<=599:result["http_status"]=code
    outcome=meta.get("outcome") or payload.get("outcome")
    if isinstance(outcome,str) and outcome in _OUTCOMES:result["outcome"]=outcome
    elif code>=400 or payload.get("status")=="error":result["outcome"]="error"
    task=meta.get("task_id") or payload.get("task_id")
    if isinstance(task,str) and _TASK.fullmatch(task):result["task_id"]=task
    return result

class Receipts:
    def __init__(self,clock=time.monotonic,*,index=None,wall_clock=time.time):
        self.clock=clock
        self.wall_clock=wall_clock
        self.lock=threading.Lock()
        self.rows=OrderedDict()
        self.index=Path(index) if index is not None else None
        self.index_ok=True
        self._restore()

    def _restore(self):
        if self.index is None:return
        try:
            with self.index.open("rb") as f:
                raw=f.read(MAX_INDEX_BYTES+1)
            if len(raw)>MAX_INDEX_BYTES:raise ValueError("oversize receipt index")
            doc=json.loads(raw)
            if not isinstance(doc,dict) or doc.get("version")!=1 or not isinstance(doc.get("rows"),dict):
                raise ValueError("invalid receipt index")
            records=doc["rows"]
            if len(records)>MAX_RESULTS:raise ValueError("receipt index limit")
            now=self.clock()
            wall=self.wall_clock()
            for ident,row in records.items():
                if not valid(ident) or not isinstance(row,dict):raise ValueError("bad receipt")
                stamp=row.get("updated")
                if type(stamp) not in (int,float) or not 0<stamp<=wall+60:raise ValueError("bad timestamp")
                state=row.get("state")
                if state not in ("running","interrupted","finished_metadata","unavailable"):raise ValueError("bad state")
                age=max(0,wall-stamp)
                if age>=TTL:continue
                self.rows[ident]={"state":"interrupted" if state=="running" else state,
                                  "updated":now-age,"summary":_summary(row.get("http_status",0),row)}
        except FileNotFoundError:
            return
        except (OSError,ValueError,TypeError,RecursionError):
            # Do not discard a damaged admission fence and admit the same
            # ID again. The original file is left untouched for diagnosis.
            self.rows.clear()
            self.index_ok=False

    def _persist(self):
        if self.index is None:return True
        if not self.index_ok:return False
        now=self.clock();wall=self.wall_clock()
        records={}
        for ident,row in self.rows.items():
            state=row["state"]
            if state=="finished":state="finished_metadata"
            # No prompt, response, raw arguments, command output, provider
            # credential or error detail is written to this index.
            records[ident]={"state":state,"updated":wall-max(0,now-row["updated"]),
                            **row.get("summary",{})}
        tmp=None
        try:
            self.index.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            fd,tmp=tempfile.mkstemp(prefix=".chat-receipts-",dir=self.index.parent)
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                json.dump({"version":1,"rows":records},f,separators=(",",":"))
                f.flush()
                # Atomic replacement protects readers across service restart.
                # This is a restart fence, not a power-loss transaction.
            os.replace(tmp,self.index)
            return True
        except (OSError,ValueError,TypeError):
            return False
        finally:
            if tmp is not None:
                try:os.unlink(tmp)
                except FileNotFoundError:pass
                except OSError:pass

    def _prune(self,now):
        for ident,row in list(self.rows.items()):
            if row["state"]!="running" and now-row["updated"]>=TTL:
                del self.rows[ident]

    def reserve(self,ident):
        if not valid(ident):return "invalid"
        with self.lock:
            now=self.clock()
            self._prune(now)
            if ident in self.rows:return "duplicate"
            if len(self.rows)>=MAX_RESULTS:return "full"
            self.rows[ident]={"state":"running","updated":now}
            if not self._persist():
                del self.rows[ident]
                return "unavailable"
            return "accepted"

    def finish(self,ident,code,payload):
        # Full answers are bounded and held only in process memory.
        summary=_summary(code,payload) if isinstance(payload,dict) else {}
        try:
            raw=json.dumps(payload,ensure_ascii=False,default=str).encode()
            if len(raw)>MAX_RESULT_BYTES:raise ValueError("receipt too large")
            row={"state":"finished","code":code,"data":raw,"summary":summary}
        except (ValueError,TypeError,RecursionError):
            row={"state":"unavailable","summary":summary}
        with self.lock:
            current=self.rows.get(ident)
            if current is not None and current["state"]=="running":
                self.rows[ident]={**row,"updated":self.clock()}
                # Even if disk is temporarily full, return the actual answer
                # in this process. The old durable admission remains fenced.
                self._persist()

    def lookup(self,ident):
        if not valid(ident):return None
        with self.lock:
            self._prune(self.clock())
            row=self.rows.get(ident)
            if row is None:return None
            view={"request_id":ident,"request_state":row["state"]}
            if row["state"]=="finished":
                view["http_status"]=row["code"]
                view["result"]=json.loads(row["data"])
            elif row["state"]=="finished_metadata":
                view["receipt"]=dict(row.get("summary",{}))
            return view
