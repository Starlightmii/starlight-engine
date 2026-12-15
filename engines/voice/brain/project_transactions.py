"""Durable multi-file apply/undo journal. Recovery observes; it never replays."""
from contextlib import contextmanager
import json,os,re,time
from pathlib import Path
from . import project_session as P

MAX_CHANGES=16
def check_root(state):
    root=Path(state["baseline"]["root"])
    if P.root_identity(root)!=state["baseline"]["root_identity"] or P.index_version(root)!=state["baseline"]["index"]:
        raise P.Conflict("Project root or Git index changed; checkpoint requires review")
    return root

@contextmanager
def project_lock(root,identity):
    # Serialize this agent's operations across independently opened sessions.
    # External editors are still checked by the inode/version fences.
    key=P.sha(P.json_bytes(identity))
    with P.file_lock(P.private_root()/("project-"+key+".lock")):
        if P.root_identity(root)!=identity:raise P.Conflict("Selected project root changed")
        yield

def observed(root,path):
    try:return P.read(root,path)[1]
    except (OSError,P.Blocked):return None

def result(state):
    tx=state["transaction"];rows=tx["files"]
    paths=[r["path"] for r in rows if r["state"] in ("applied","undone")]
    out={"checkpoint_id":state["id"],"status":state["state"],"paths":paths,
         "verified":state["state"] in ("applied","undone"),"file_count":len(rows)}
    if len(rows)==1:
        r=rows[0];out["path"]=r["path"]
        v=r.get("undo_after") if state["state"]=="undone" else r.get("after")
        if v:out["sha256"]=v["sha256"]
    return out

def apply(session):
    s=session;state=s.state
    if state["state"]!="ready":raise P.Blocked("Application already attempted; inspect checkpoint")
    if not s.verified():raise P.Blocked("No verified repair is ready")
    paths=s.changed()
    if not 1<=len(paths)<=MAX_CHANGES:raise P.Blocked("Apply supports 1-16 existing source files")
    s.grant.check("apply",".",s.cancelled)
    with project_lock(s.root,s.baseline["root_identity"]):
        s.recheck()
        entries=[];payload={}
        for n in paths:
            before=s.baseline["files"][n];old=P.read(s.area/"baseline",n)[0]
            if P.sha(old)!=before["sha256"]:raise P.Conflict("Inverse checkpoint does not match original file")
            payload[n]=s.current(n)
            # Preflight metadata for every target before first write.
            with P.dirfd(s.root,n) as fd:
                f=os.open(P.parts(n)[-1],os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
                try:
                    if os.listxattr(f):raise P.Blocked("Extended file metadata unsupported for host apply")
                finally:os.close(f)
            entries.append({"path":n,"before":before,"desired_sha256":P.sha(payload[n]),"state":"planned"})
        if s.cancelled():raise P.Blocked("Cancelled before transaction")
        if s.digest()!=state["last_test"]["snapshot_sha256"]:raise P.Conflict("Verified staged snapshot changed")
        state["transaction"]={"version":1,"kind":"apply","files":entries,"started":time.time()}
        state["state"]="apply_pending";s.save()
        try:
            for row in entries:
                if s.cancelled():raise P.Blocked("Cancelled before next file")
                check_root(state)
                n=row["path"]
                def pending(temp,replacement):
                    row.update(state="pending",temp=temp,after=replacement);s.save()
                row["after"]=P.replace_checked(s.root,n,row["before"],payload[n],journal=pending,cancelled=s.cancelled)
                row["state"]="applied";s.save()
            check_root(state)
            if any(observed(s.root,r["path"])!=r["after"] for r in entries):
                raise P.Conflict("Applied files changed before final verification")
            state["state"]="applied"
            if len(entries)==1:state["applied"]={k:entries[0][k] for k in ("path","before","after","temp")}
            s.save()
            return result(state)
        except BaseException:
            state["state"]="apply_uncertain";s.save()
            raise

def classify(root,row,undo=False):
    path=row["path"]
    current=observed(root,path)
    # Use exact recorded versions, not just matching contents.
    before=row.get("after") if undo else row["before"]
    after=row.get("undo_after") if undo else row.get("after")
    temp=row.get("undo_temp") if undo else row.get("temp")
    temp_state="absent"
    if temp:
        if not re.fullmatch(r"\.starlight-[0-9a-f]{20}",temp):return "conflict","invalid"
        name=str(Path(path).parent/temp)
        try:
            v=P.read(root,name)[1]
            temp_state="known" if v in (before,after) else "conflict"
        except FileNotFoundError:pass
        except (OSError,P.Blocked):temp_state="conflict"
    if temp_state=="conflict":return "conflict",temp_state
    if after is not None and current==after:return "undone" if undo else "applied",temp_state
    if before is not None and current==before:return "applied" if undo else "not_applied",temp_state
    return "conflict",temp_state

def recover(ident):
    """Reconcile durable pending receipts against current files, with zero mutations."""
    area=P.session_area(ident)
    with P.file_lock(area/"session.lock"):
        state=P.load_state(area,ident)
        tx=state.get("transaction")
        if not tx:raise P.Blocked("Legacy or absent transaction; manual review required")
        root=Path(state["baseline"]["root"])
        with project_lock(root,state["baseline"]["root_identity"]):
            check_root(state)
            if state["state"] not in ("apply_pending","apply_uncertain","undo_pending","undo_uncertain","partially_applied","applied","undone","not_applied"):
                raise P.Blocked("Checkpoint is not recoverable")
            is_undo=tx["kind"]=="undo";observations=[]
            for row in tx["files"]:
                if is_undo and row["state"]=="not_applied":
                    status,temp=classify(root,row,False)
                else:status,temp=classify(root,row,is_undo)
                observations.append({"path":row["path"],"state":status,"retained_temp":temp})
                # Retain both candidate versions in the journal on conflict.
                if status!="conflict":row["state"]=status
            states={r["state"] for r in observations}
            if "conflict" in states:state["state"]="undo_uncertain" if is_undo else "apply_uncertain"
            elif is_undo and states<= {"undone","not_applied"}:state["state"]="undone"
            elif not is_undo and states=={"applied"}:state["state"]="applied"
            elif not is_undo and states=={"not_applied"}:state["state"]="not_applied"
            else:state["state"]="partially_applied"
            tx["last_recovery"]={"at":time.time(),"observations":observations}
            P.atomic_json(area/"manifest.json",state)
            return {**result(state),"observations":observations,"replayed":False,
                    "message":"Only observed state was reconciled. Retained temporary files, if any, require review."}

def undo(ident,cancelled=lambda:False):
    area=P.session_area(ident)
    with P.file_lock(area/"session.lock"):
        state=P.load_state(area,ident);tx=state.get("transaction")
        if not tx:raise P.Blocked("Legacy checkpoint; use legacy undo path")
        if state["state"] not in ("applied","partially_applied"):raise P.Blocked("Inspect uncertain checkpoint before undo")
        root=check_root(state)
        with project_lock(root,state["baseline"]["root_identity"]):
            check_root(state)
            rows=tx["files"];payload={}
            for row in rows:
                n=row["path"];current=observed(root,n)
                if row["state"]=="applied":
                    if current!=row.get("after"):raise P.Conflict("Applied file changed; undo refused: "+n)
                    body=P.read(area/"baseline",n)[0]
                    if P.sha(body)!=row["before"]["sha256"]:raise P.Conflict("Inverse checkpoint invalid")
                    payload[n]=body
                elif row["state"]=="not_applied":
                    if current!=row["before"]:raise P.Conflict("Unapplied file changed; undo refused")
                elif row["state"]=="undone":
                    if current!=row.get("undo_after"):raise P.Conflict("Previously undone file changed")
                else:raise P.Blocked("Unknown file outcome; recover before undo")
            if not payload:raise P.Blocked("No applied files to undo")
            tx["kind"]="undo";state["state"]="undo_pending";P.atomic_json(area/"manifest.json",state)
            try:
                for row in reversed(rows):
                    n=row["path"]
                    if n not in payload:continue
                    if cancelled():raise P.Blocked("Cancelled before next undo")
                    check_root(state)
                    def pending(temp,replacement):
                        row.update(undo_temp=temp,undo_after=replacement);P.atomic_json(area/"manifest.json",state)
                    row["undo_after"]=P.replace_checked(root,n,row["after"],payload[n],journal=pending,cancelled=cancelled)
                    row["state"]="undone";P.atomic_json(area/"manifest.json",state)
                check_root(state)
                if any(observed(root,r["path"])!=(r["undo_after"] if r["state"]=="undone" else r["before"]) for r in rows):
                    raise P.Conflict("File changed during undo verification")
                state["state"]="undone";P.atomic_json(area/"manifest.json",state)
                return result(state)
            except BaseException:
                state["state"]="undo_uncertain";P.atomic_json(area/"manifest.json",state)
                raise
