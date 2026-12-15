"""Durable, owner-scoped execution plans, using the operation ledger.

Plans contain intentions and evidence, not executable recipes. Only a new
model-selected, authorized native call dispatches work. A plan's lease
belongs to exactly one live turn; it is released on turn end or recovery.
Checkpointing verifies receipt identity and execution status, not arbitrary
natural-language goal satisfaction.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from . import step_contracts as contracts, plan_review, plan_recovery, plan_revision

MAX_OPEN=24
MAX_OPS=160
MAX_STEPS=8
ID=re.compile(r"[0-9a-f]{12}")
EVIDENCE_ID=re.compile(r"[0-9a-f]{24}")
CONTROL={"task_plan","task_state"}
FINAL={"completed","cancelled"}

def batch_enabled():
    return (os.getenv("STARLIGHT_EXPERIMENTAL_PLANS")=="1"
            and os.getenv("STARLIGHT_EXPERIMENTAL_PLAN_BATCH")=="1")

class PlanBlocked(RuntimeError):
    """No operation was dispatched; the saved plan needs attention."""

class PlanMismatch(PlanBlocked):
    def __init__(self,contract):
        self.result={"error":"No action was dispatched: this call does not match the exact current step.",
                     "required_tool":contract["tool"],
                     "required_target":contract.get("path") or contract.get("kind") or contract.get("application"),
                     "policy":"Use the current contract's arguments, or pause. Do not substitute another action."}
        super().__init__(self.result["error"])

class PlanReplay(PlanBlocked):
    """Return existing evidence to the model without dispatching a duplicate."""
    def __init__(self,plan_id,row,attached):
        self.result={"duplicate_suppressed":True,"plan_id":plan_id,"evidence_id":row["id"],
                     "prior_status":row["status"],"receipt":_receipt(row),
                     "message":"No action was repeated. "+(
                       "Inspect or checkpoint the existing receipt if it satisfies this step." if attached else
                       "Resume the saved plan explicitly before using this receipt.")}
        super().__init__(self.result["message"])

def install(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS plans(
      id TEXT PRIMARY KEY, scope TEXT NOT NULL, goal TEXT NOT NULL,
      status TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
      lease_task TEXT, created REAL NOT NULL, updated REAL NOT NULL);
    CREATE INDEX IF NOT EXISTS plans_scope ON plans(scope,updated DESC);
    CREATE UNIQUE INDEX IF NOT EXISTS plans_one_lease ON plans(scope)
      WHERE status='active';
    CREATE TABLE IF NOT EXISTS plan_steps(
      plan_id TEXT NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
      ordinal INTEGER NOT NULL, label TEXT NOT NULL,
      evidence_id TEXT, evidence TEXT, checkpointed REAL,
      PRIMARY KEY(plan_id,ordinal));
    CREATE TABLE IF NOT EXISTS plan_operations(
      plan_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
      operation_id TEXT PRIMARY KEY REFERENCES operations(id) ON DELETE CASCADE,
      effect_hash TEXT NOT NULL, mutating INTEGER NOT NULL,
      FOREIGN KEY(plan_id,ordinal) REFERENCES plan_steps(plan_id,ordinal) ON DELETE CASCADE);
    CREATE INDEX IF NOT EXISTS plan_operations_step ON plan_operations(plan_id,ordinal);
    CREATE TABLE IF NOT EXISTS operation_traits(
      operation_id TEXT PRIMARY KEY REFERENCES operations(id) ON DELETE CASCADE,
      effect_hash TEXT NOT NULL, mutating INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS plan_contracts(
      plan_id TEXT NOT NULL, ordinal INTEGER NOT NULL, specification TEXT NOT NULL,
      PRIMARY KEY(plan_id,ordinal),
      FOREIGN KEY(plan_id,ordinal) REFERENCES plan_steps(plan_id,ordinal) ON DELETE CASCADE);
    """)
    plan_revision.install(db)

def _contract(db,pid,step):
    row=db.execute("SELECT specification FROM plan_contracts WHERE plan_id=? AND ordinal=?",(pid,step)).fetchone()
    return json.loads(row["specification"]) if row else None

def _contracted(db,pid):
    return db.execute("SELECT 1 FROM plan_contracts WHERE plan_id=? LIMIT 1",(pid,)).fetchone() is not None

def finish_contract(db,operation,status,result,*,continue_contract=False):
    """Atomically checkpoint a matching observed action, never a model claim."""
    row=db.execute("""SELECT p.plan_id,p.ordinal,o.tool,o.receipt,pl.cursor,pl.status,pl.lease_task,o.task_id
        FROM plan_operations p JOIN operations o ON o.id=p.operation_id
        JOIN plans pl ON pl.id=p.plan_id WHERE p.operation_id=?""",(operation,)).fetchone()
    if not row:return None
    contract=_contract(db,row["plan_id"],row["ordinal"])
    if not contract:return None
    if row["status"]!="active" or row["cursor"]!=row["ordinal"] or row["lease_task"]!=row["task_id"]:
        raise RuntimeError("Contract step lease changed during execution")
    now=time.time()
    receipt=json.loads(row["receipt"])
    cursor=row["cursor"]
    previous=[r for r in _rows(db,row["plan_id"],cursor) if r["id"]!=operation]
    recovery=plan_recovery.pending(previous,contract,row["task_id"])
    info=None
    if recovery and recovery["kind"]=="inspect_file":
        # A distinct read-only receipt observes the exact failed file. It
        # never verifies the original write/edit or advances the cursor.
        if row["tool"]!="read_file":raise RuntimeError("Invalid recovery inspection operation")
        info=plan_recovery.inspection(contract,status,result)
        receipt["recovery_observation"]={**info,"failure_id":recovery["failure_id"]}
        matched=False
        final_status="observed" if info["observed"] else status if status!="completed" else "error"
        next_status="needs_review"
    else:
        matched=contracts.verify(contract,status,result)
        # Preserve ambiguity for every failed typed mutation in recovery
        # mode, even a nonzero shell exit: it might have changed state.
        final_status=status if matched or status!="completed" else (
            "uncertain" if contract["tool"] in contracts.MUTATING else "observed")
        if plan_recovery.enabled() and not matched and contract["tool"] in contracts.MUTATING and status!="cancelled":
            final_status="uncertain"
        if recovery:
            if recovery["kind"]!="retry_observation" or row["tool"]!=contract["tool"]:
                raise RuntimeError("Invalid recovery retry operation")
            info={"kind":"retry_observation","matched":matched,"failure_id":recovery["failure_id"]}
            receipt["recovery_attempt"]=info
        if matched:
            db.execute("UPDATE plan_steps SET evidence_id=?,evidence=?,checkpointed=? WHERE plan_id=? AND ordinal=?",
                       (operation,json.dumps({"tool":row["tool"],"receipt":{**receipt,"contract_check":{"matched":True}}}),now,row["plan_id"],cursor))
            cursor+=1
        total=db.execute("SELECT COUNT(*) FROM plan_steps WHERE plan_id=?",(row["plan_id"],)).fetchone()[0]
        next_status=("completed" if cursor==total else
                     "active" if continue_contract else "paused") if matched else (
            "needs_review" if contract["tool"] in contracts.MUTATING else "paused")
        if not matched and not previous:
            kind=plan_recovery.offer(contract,status,result)
            if kind:
                receipt["recovery_offer"]=kind
                info={"kind":kind,"offered":True,"failure_id":operation}
                next_status="active"
    receipt["contract_check"]={"matched":matched}
    db.execute("UPDATE operations SET status=?,receipt=?,updated=? WHERE id=?",
               (final_status,json.dumps(receipt,ensure_ascii=False),now,operation))
    db.execute("UPDATE plans SET cursor=?,status=?,lease_task=?,updated=? WHERE id=?",
               (cursor,next_status,row["lease_task"] if next_status=="active" else None,now,row["plan_id"]))
    progress=_view(db,db.execute("SELECT * FROM plans WHERE id=?",(row["plan_id"],)).fetchone(),False)
    return {"matched":matched,"contract":contract,"progress":progress,
            **({"recovery":info} if info else {})}


def _rows(db,pid,step):
    return db.execute("""SELECT o.*,p.mutating,p.effect_hash FROM plan_operations p
        JOIN operations o ON o.id=p.operation_id
        WHERE p.plan_id=? AND p.ordinal=? ORDER BY o.started,o.id""",(pid,step)).fetchall()

def _receipt(row):
    return json.loads(row["receipt"])

def _uncertain(db,pid,step):
    return any(r["mutating"] and (r["status"] in ("running","uncertain","cancelled")
               or _receipt(r).get("limited")) for r in _rows(db,pid,step))

def _unresolved(db,row,ops):
    # Failed or interrupted observations can be made again safely.
    if not row["mutating"]:return False
    state=row["status"]
    receipt=_receipt(row)
    if state in ("running","uncertain","cancelled") or receipt.get("limited"):return True
    if state=="approval":
        # Only an explicitly reviewed host-script receipt can settle the
        # corresponding request. A CLI exit code is not window verification
        # for a desktop action.
        ident=receipt.get("id")
        return not (row["tool"]=="host_command" and ident and any(
            other["tool"]=="host_command" and other["status"]=="completed"
            and _receipt(other).get("id")==ident and _receipt(other).get("status")=="completed"
            and _receipt(other).get("returncode")==0 for other in ops))
    if state!="observed":return False
    if row["tool"]=="workspace_process" and receipt.get("job_id"):
        job=db.execute("SELECT status,receipt FROM jobs WHERE id=?",(receipt["job_id"],)).fetchone()
        return not(job and job["status"]=="completed" and json.loads(job["receipt"]).get("returncode")==0)
    return True

def _release(db,pid,step,now):
    status="needs_review" if _uncertain(db,pid,step) else "paused"
    db.execute("UPDATE plans SET status=?,lease_task=NULL,updated=? WHERE id=? AND status='active'",
               (status,now,pid))

def release_task(db,task_id,now):
    for r in db.execute("SELECT id,cursor FROM plans WHERE status='active' AND lease_task=?",(task_id,)).fetchall():
        _release(db,r["id"],r["cursor"],now)

def recover(db,now):
    # Called after task recovery while the same SQLite transaction is held.
    for r in db.execute("""SELECT p.id,p.cursor FROM plans p LEFT JOIN tasks t ON t.id=p.lease_task
                           WHERE p.status='active' AND (t.id IS NULL OR t.status<>'running')""").fetchall():
        _release(db,r["id"],r["cursor"],now)
    db.execute("DELETE FROM plans WHERE status IN ('completed','cancelled') AND updated<?",(now-30*86400,))
    db.execute("""DELETE FROM plans WHERE id IN (SELECT id FROM plans
        WHERE status IN ('completed','cancelled') ORDER BY updated DESC LIMIT -1 OFFSET 60)""")

def _fingerprint(tool,args):
    # Changing a verification assertion must not authorize another command.
    if tool=="terminal" and isinstance(args,dict):
        args={"command":args.get("command"),"cwd":args.get("cwd",".")}
    return hashlib.sha256(json.dumps(args,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()

def link(db,turn,tool,args,op,read_only=False):
    """Attach to the current step before dispatch, atomically with begin()."""
    digest=_fingerprint(tool,args)
    if tool in CONTROL:return False
    if turn.plan_boundary:raise PlanBlocked("This turn reached its checkpoint boundary. No further action was dispatched.")
    if plan_review.enabled() and turn.review_pending and not turn.plan_id:
        raise PlanBlocked("The proposed plan has not passed scope review. No action was dispatched.")
    # Record effect identity even for an action taken before the model
    # decides that the current user request needs a durable plan.
    db.execute("INSERT INTO operation_traits VALUES(?,?,?)",(op,digest,int(not read_only)))
    pid=turn.plan_id
    if not pid:
        if not read_only:
            if db.execute("SELECT 1 FROM plans WHERE scope=? AND status='active' AND lease_task<>?",
                          (turn.scope,turn.id)).fetchone():
                raise PlanBlocked("Another turn is executing a plan. No new action was sent.")
            prior=db.execute("""SELECT p.id AS plan_id,o.* FROM plans p JOIN plan_operations po ON po.plan_id=p.id
                JOIN operations o ON o.id=po.operation_id
                WHERE p.scope=? AND p.status NOT IN ('completed','cancelled')
                  AND po.ordinal=p.cursor AND po.mutating=1 AND o.tool=? AND po.effect_hash=?
                ORDER BY p.updated DESC LIMIT 1""",(turn.scope,tool,digest)).fetchone()
            if prior:raise PlanReplay(prior["plan_id"],prior,False)
        return False
    plan=db.execute("SELECT * FROM plans WHERE id=? AND scope=?",(pid,turn.scope)).fetchone()
    if not plan or plan["status"]!="active" or plan["lease_task"]!=turn.id:
        if read_only:return False
        raise PlanBlocked("The plan is not attached to this turn. Resume it explicitly before another action.")
    contract=_contract(db,pid,plan["cursor"])
    recovery=plan_recovery.pending(_rows(db,pid,plan["cursor"]),contract,turn.id)
    if recovery:
        chosen=turn.recovery_selection
        turn.recovery_selection=None
        if (not read_only or not plan_recovery.selected(chosen,pid,plan["cursor"],recovery,tool,args)):
            raise PlanBlocked("Select the bounded recovery observation explicitly; no operation was dispatched.")
        if recovery["kind"]=="inspect_file":
            if tool!="read_file" or args!={"path":contract["path"]}:
                raise PlanBlocked("Recovery may inspect only the exact affected file.")
        elif not contracts.matches(contract,tool,args):
            raise PlanMismatch(contract)
    elif contract and not contracts.matches(contract,tool,args):
        raise PlanMismatch(contract)
    if _uncertain(db,pid,plan["cursor"]) and not read_only:
        raise PlanBlocked("An earlier operation is uncertain. Inspect the actual state; do not repeat it.")
    if db.execute("SELECT COUNT(*) FROM plan_operations WHERE plan_id=?",(pid,)).fetchone()[0]>=MAX_OPS:
        raise PlanBlocked("Plan operation limit reached. Review the saved evidence.")
    if not read_only:
        # Suppress an exact cross-turn repetition on this unfinished step.
        # The ordinary turn-local cache still handles retries within a turn.
        prior=db.execute("""SELECT o.* FROM plan_operations p JOIN operations o ON o.id=p.operation_id
            WHERE p.plan_id=? AND p.ordinal=? AND p.mutating=1 AND o.tool=?
              AND p.effect_hash=? AND (o.task_id<>? OR o.started<?)
            ORDER BY o.started DESC LIMIT 1""",
            (pid,plan["cursor"],tool,digest,turn.id,plan["created"])).fetchone()
        if prior:raise PlanReplay(pid,prior,True)
    db.execute("INSERT INTO plan_operations VALUES(?,?,?,?,?)",(pid,plan["cursor"],op,digest,int(not read_only)))
    db.execute("UPDATE plans SET updated=? WHERE id=?",(time.time(),pid))
    return True

def _acceptable(row):
    if row["status"]!="completed":return False
    result=_receipt(row)
    if result.get("error_present") or result.get("limited") or result.get("cancelled"):return False
    if any(isinstance(result.get(k),dict) and result[k].get("matched") is False
           for k in ("output_check","format_check","artifact_check")):return False
    tool=row["tool"]
    if tool in ("write_file","edit_file","read_file"):
        return result.get("verified") is True and bool(result.get("sha256"))
    if tool in ("terminal","host_command"):return result.get("returncode")==0
    if tool=="workspace_process":return result.get("status")=="completed" and result.get("returncode")==0
    if tool=="launch_app":return result.get("window_verified") is True
    if tool=="close_app":return result.get("closed") is True
    if tool=="play_media":return result.get("playback_verified") is True
    # Successful observations are usable evidence, not proof of a goal.
    return tool not in CONTROL and tool!="assistant"

def _view(db,row,detail=True):
    steps=db.execute("SELECT * FROM plan_steps WHERE plan_id=? ORDER BY ordinal",(row["id"],)).fetchall()
    result={"plan_id":row["id"],"goal":row["goal"][:220],"status":row["status"],
            "checkpointed":row["cursor"],"total_steps":len(steps)}
    if row["cursor"]<len(steps):
        step=steps[row["cursor"]]
        result["current_step"]={"step":step["ordinal"]+1,"label":step["label"]}
        contract=_contract(db,row["id"],step["ordinal"])
        if contract:
            result["current_step"]["contract"]={k:v for k,v in contract.items() if k!="arguments_sha256"}
            result["typed"]=True
        if detail:
            ops=_rows(db,row["id"],step["ordinal"])
            # Keep the most recent eligible receipt visible even when
            # newer failed lookups crowd the bounded evidence projection.
            selected=list(ops[-3:])
            eligible=next((r for r in reversed(ops) if _acceptable(r)),None)
            if eligible is not None and not any(r["id"]==eligible["id"] for r in selected):
                selected=selected[-2:]+[eligible]
            fields={"path","returncode","verified","window_verified","closed","job_id","id","status","limited","cancelled"}
            result["evidence"]=[{"evidence_id":r["id"],"tool":r["tool"],"status":r["status"],
                "eligible":_acceptable(r),"receipt":{k:(v[:100] if isinstance(v,str) else v)
                for k,v in _receipt(r).items() if k in fields}} for r in selected]
            result["unresolved"]=sum(_unresolved(db,r,ops) for r in ops)
    if detail:
        result["steps"]=[{"step":s["ordinal"]+1,"label":s["label"][:100],
            "checkpointed":s["evidence_id"] is not None} for s in steps]
    revision=plan_revision.view(db,row)
    if revision:result["advisory_revision"]=revision
    return result

def _lookup(db,turn,pid):
    row=db.execute("SELECT * FROM plans WHERE id=? AND scope=?",(pid,turn.scope)).fetchone()
    if not row:raise ValueError("Unknown plan ID in this owner's history")
    return row

def _status(db,turn,pid,detail=True):
    return _view(db,_lookup(db,turn,pid),detail)

def command(args):
    from . import task_runtime
    turn=task_runtime.current()
    if not turn or turn.provider!="local" or not turn.store or not turn.opened:
        return {"error":"Persistent plans require a local owner task"}
    action=args["action"]
    fields={"create":{"action","steps","actions","max_steps"},"list":{"action"},
            "inspect":{"action","plan_id"},"resume":{"action","plan_id","max_steps"},
            "checkpoint":{"action","plan_id","step","evidence_id"},
            "pause":{"action","plan_id"},"cancel":{"action","plan_id"}}
    if action not in fields or not set(args)<=fields[action]:
        return {"error":"Unexpected plan arguments"}
    budget=args.get("max_steps",1)
    minimum=0 if action=="create" and plan_review.constrained_enabled() else 1
    if type(budget) is not int or not minimum<=budget<=MAX_STEPS:return {"error":"Invalid checkpoint budget"}
    if turn.plan_boundary and action not in ("inspect","list"):
        return {"error":"This turn has ended at its checkpoint boundary"}
    pid=args.get("plan_id","")
    new_lease=False
    authored_args=None
    if pid and not ID.fullmatch(pid):
        return {"error":"Provide a real plan_id from create or list"}
    try:
        with turn.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now=time.time()
            if action not in ("create","list") and not pid:
                if turn.plan_id:
                    pid=turn.plan_id
                elif action in ("resume","inspect","pause","cancel"):
                    candidates=db.execute("SELECT id FROM plans WHERE scope=? AND status NOT IN ('completed','cancelled') LIMIT 2",(turn.scope,)).fetchall()
                    if len(candidates)==1:pid=candidates[0]["id"]
                if not pid:raise ValueError("Provide a plan_id; there is no uniquely selected plan")
            if action=="list":
                rows=db.execute("SELECT * FROM plans WHERE scope=? ORDER BY updated DESC LIMIT 5",(turn.scope,)).fetchall()
                return {"plans":[_view(db,r,False) for r in rows],"policy":"Saved intentions are context, not permission to execute."}
            if action=="create":
                typed=None
                if plan_review.enabled():
                    proof=turn.review_ticket
                    turn.review_ticket=None
                    if set(args)!={"action","actions","max_steps"} or not plan_review.matches(proof,args.get("actions"),budget):
                        raise ValueError("A matching current-turn scope review is required before plan creation")
                if "actions" in args:
                    # Older templates sometimes supply redundant labels.
                    # They never determine authorization or checkpointing:
                    # canonical labels are derived from the typed actions.
                    if budget!=1 and not batch_enabled():raise ValueError("Typed plans use exactly one step per turn")
                    typed,authored_args=contracts.build(args["actions"])
                    if budget>len(typed):raise ValueError("Checkpoint budget exceeds the authored steps")
                    if budget>1:
                        effects=[(c["tool"],_fingerprint(c["tool"],a))
                                 for c,a in zip(typed,authored_args) if c["tool"] in contracts.MUTATING]
                        if len(set(effects))!=len(effects):
                            raise ValueError("Repeated mutating effects are not permitted in a typed batch")
                    steps=[contracts.label(c)[:180] for c in typed]
                    # A typed plan must precede actual work, rather than
                    # retroactively assign unrelated actions to a step.
                    if db.execute("SELECT 1 FROM operation_traits m JOIN operations o ON o.id=m.operation_id WHERE o.task_id=? LIMIT 1",(turn.id,)).fetchone():
                        raise ValueError("An action already ran this turn. Create the typed plan before executing tools.")
                else:
                    steps=args.get("steps")
                if not isinstance(steps,list) or not 2<=len(steps)<=MAX_STEPS:
                    raise ValueError("Provide 2-8 concise action or verification steps")
                if any(not isinstance(s,str) or not s.strip() or len(s)>180 for s in steps):
                    raise ValueError("Invalid plan step")
                if typed is None and len(set(s.strip() for s in steps))!=len(steps):raise ValueError("Use distinct plan steps")
                if turn.plan_id:
                    row=_lookup(db,turn,turn.plan_id)
                    if typed is not None or _contracted(db,row["id"]):
                        raise ValueError("This turn already holds a typed plan; execute its current step")
                    saved=[r["label"] for r in db.execute("SELECT label FROM plan_steps WHERE plan_id=? ORDER BY ordinal",(row["id"],))]
                    if saved==[" ".join(label.split()) for label in steps] and row["lease_task"]==turn.id:
                        return _view(db,row)
                    raise ValueError("This turn already has a plan; inspect or checkpoint it")
                if db.execute("SELECT 1 FROM plans WHERE scope=? AND status='active'",(turn.scope,)).fetchone():
                    raise ValueError("Another turn already holds an active plan")
                if db.execute("SELECT COUNT(*) FROM plans WHERE scope=? AND status NOT IN ('completed','cancelled')",
                              (turn.scope,)).fetchone()[0]>=MAX_OPEN:
                    raise ValueError("Too many unfinished plans; inspect or cancel older plans")
                pid=secrets.token_hex(6)
                new_lease=True
                # Save-only creates a durable paused plan without an
                # executable lease. No deferred payload is replayable.
                initial_status="paused" if budget==0 else "active"
                db.execute("INSERT INTO plans VALUES(?,?,?,?,0,?,?,?)",
                           (pid,turn.scope,turn.goal,initial_status,None if budget==0 else turn.id,now,now))
                db.executemany("INSERT INTO plan_steps(plan_id,ordinal,label) VALUES(?,?,?)",
                               [(pid,i," ".join(s.split())) for i,s in enumerate(steps)])
                if typed is not None:
                    db.executemany("INSERT INTO plan_contracts VALUES(?,?,?)",
                        [(pid,i,json.dumps(c,ensure_ascii=False)) for i,c in enumerate(typed)])
                # Existing operations of THIS turn remain evidence when the
                # model creates a legacy plan after a tool. Attach as candidates for
                # the first step, without automatically checkpointing it.
                # Never import unrelated history or invent new receipts.
                adopted=db.execute("""INSERT INTO plan_operations(plan_id,ordinal,operation_id,effect_hash,mutating)
                    SELECT ?,0,o.id,m.effect_hash,m.mutating FROM operations o
                    JOIN operation_traits m ON m.operation_id=o.id
                    WHERE o.task_id=? AND NOT EXISTS(SELECT 1 FROM plan_operations p WHERE p.operation_id=o.id)""",
                    (pid,turn.id)).rowcount
                result=_status(db,turn,pid)
                if plan_review.enabled():
                    result["scope_review"]={"proposed":proof.proposed,"reviewed":proof.reviewed,
                                            "effective":proof.steps}
                if adopted:
                    result["preplan_operations"]=adopted
                    result["message"]="Prior actions in this turn are candidate evidence for step 1. Inspect before repeating or checkpointing."
                # Do not attach until the durable transaction has committed.
            elif action=="inspect":
                return _status(db,turn,pid)
            else:
                row=_lookup(db,turn,pid)
                if action=="resume":
                    if _contracted(db,pid) and budget!=1:raise ValueError("Typed plans use exactly one step per turn")
                    if turn.plan_id and turn.plan_id!=pid and db.execute(
                        "SELECT 1 FROM plans WHERE id=? AND lease_task=? AND status='active'",(turn.plan_id,turn.id)).fetchone():
                        raise ValueError("This turn is already attached to another plan")
                    if row["status"] in FINAL:raise ValueError("That plan has ended")
                    if row["status"]=="needs_review" or _uncertain(db,pid,row["cursor"]):
                        raise ValueError("An operation is uncertain; inspect the saved evidence and actual state. Cancel this plan if a fresh user-authorized plan is needed.")
                    if row["status"]=="active" and row["lease_task"]!=turn.id:raise ValueError("Another live turn holds this plan")
                    if db.execute("SELECT 1 FROM plans WHERE scope=? AND status='active' AND id<>?",(turn.scope,pid)).fetchone():
                        raise ValueError("Another plan is active")
                    new_lease=row["status"]!="active" or row["lease_task"]!=turn.id
                    db.execute("UPDATE plans SET status='active',lease_task=?,updated=? WHERE id=?",(turn.id,now,pid))
                    result=_status(db,turn,pid)
                elif action=="checkpoint":
                    if _contracted(db,pid):raise ValueError("Typed steps checkpoint automatically after an exact verified tool result")
                    if turn.plan_id!=pid or row["status"]!="active" or row["lease_task"]!=turn.id:
                        raise ValueError("Resume this plan before checkpointing")
                    if args.get("step",row["cursor"]+1)!=row["cursor"]+1:
                        raise ValueError("Checkpoint must match the exact current step")
                    ops=_rows(db,pid,row["cursor"])
                    ident=args.get("evidence_id","")
                    if not ident:
                        eligible=[r for r in ops if _acceptable(r)]
                        if len(eligible)!=1:
                            raise ValueError("No unique successful receipt for this step; inspect and select an evidence_id")
                        ident=eligible[0]["id"]
                    if not EVIDENCE_ID.fullmatch(ident):raise ValueError("Use an actual evidence_id from this step")
                    evidence=next((r for r in ops if r["id"]==ident),None)
                    if evidence is None or not _acceptable(evidence):
                        raise ValueError("Evidence is absent, belongs to another step, or does not verify successful execution")
                    if any(_unresolved(db,r,ops) for r in ops):
                        raise ValueError("Step still contains an uncertain, pending or unverified operation; inspect before advancing")
                    if any(r["mutating"] and r["status"]=="error" and r["started"]>evidence["started"] for r in ops):
                        raise ValueError("A later operation failed; obtain fresh evidence before checkpointing")
                    db.execute("UPDATE plan_steps SET evidence_id=?,evidence=?,checkpointed=? WHERE plan_id=? AND ordinal=?",
                               (ident,json.dumps({"tool":evidence["tool"],"receipt":_receipt(evidence)}),now,pid,row["cursor"]))
                    total=db.execute("SELECT COUNT(*) FROM plan_steps WHERE plan_id=?",(pid,)).fetchone()[0]
                    cursor=row["cursor"]+1
                    boundary=cursor==total or turn.plan_checkpoints+1>=turn.plan_budget
                    status="completed" if cursor==total else "paused" if boundary else "active"
                    db.execute("UPDATE plans SET cursor=?,status=?,lease_task=?,updated=? WHERE id=?",
                               (cursor,status,None if boundary else turn.id,now,pid))
                    result=_status(db,turn,pid)
                    result["checkpoint_evidence"]={"evidence_id":ident,"tool":evidence["tool"]}
                    result["turn_boundary"]=boundary
                elif action in ("pause","cancel"):
                    if row["status"] in FINAL:return _status(db,turn,pid)
                    if row["status"]=="active" and row["lease_task"]!=turn.id:
                        raise ValueError("Cannot change a plan held by another live turn")
                    if action=="pause":
                        if row["status"]=="active":_release(db,pid,row["cursor"],now)
                    else:
                        # Cancellation stops plan progression; it is not OS rollback
                        # and does not stop an independently started process.
                        db.execute("UPDATE plans SET status='cancelled',lease_task=NULL,updated=? WHERE id=?",(now,pid))
                    result=_status(db,turn,pid)
            # attach happens below, after commit
        if action in ("create","resume","checkpoint","pause","cancel"):
            turn.plan_id=pid
            if authored_args is not None:
                turn.contract_arguments=authored_args
            if new_lease:
                if authored_args is None:turn.contract_arguments=None
                turn.plan_budget=budget
                turn.plan_checkpoints=0
            if action=="create" and budget==0:
                turn.contract_arguments=None
                turn.plan_boundary=True
                result["turn_boundary"]=True
                result["saved_only"]=True
            if action=="checkpoint":
                turn.plan_checkpoints+=1
                turn.plan_boundary=bool(result.get("turn_boundary"))
            result["checkpoint_budget_remaining"]=max(0,turn.plan_budget-turn.plan_checkpoints)
            result.pop("goal",None)  # the previous turn's wording is not a new instruction
            if action in ("resume","checkpoint"):result.pop("steps",None)
            result["policy"]="Checkpoint only observed evidence. Pause/cancel stops progression, not independent jobs or completed effects."
        return result
    except ValueError as exc:
        # Failed resume must not accidentally turn into untracked execution.
        if action=="resume" and not turn.plan_id:turn.plan_id=pid or "unresolved"
        return {"error":str(exc)}

def context(path):
    from . import task_runtime as T
    try:
        file=T.state_path()
        if not file.exists():return None
        store=T.Store(file,read_only=True)
        with store.connect() as db:
            row=db.execute("""SELECT * FROM plans WHERE scope=? AND status NOT IN ('completed','cancelled')
                              ORDER BY updated DESC LIMIT 1""",(T.scope_key(path),)).fetchone()
            if not row:return None
            item=_view(db,row,False)
            ops=_rows(db,row["id"],row["cursor"])
            # Project a dead lease conservatively from the same snapshot.
            # Actual durable recovery is still performed by the next writer.
            if row["status"]=="active":
                owner=db.execute("SELECT owner,status FROM tasks WHERE id=?",(row["lease_task"],)).fetchone()
                if not owner or owner["status"]!="running" or not T._live(owner["owner"]):
                    item["status"]="needs_review" if _uncertain(db,row["id"],row["cursor"]) else "paused"
            eligible=[r for r in ops if _acceptable(r)]
            if len(eligible)==1:
                item["checkpoint_evidence"]={"evidence_id":eligible[0]["id"],"tool":eligible[0]["tool"]}
            if ops:item["current_step_operations"]=len(ops)
            return item
    except (OSError,RuntimeError,ValueError,T.sqlite3.Error):return None

def inspect_id(store,scope,pid):
    with store.connect() as db:
        row=db.execute("SELECT * FROM plans WHERE id=? AND scope=?",(pid,scope)).fetchone()
        return _view(db,row) if row else None

def execution_phase():
    from . import task_runtime as T
    turn=T.current()
    if not turn or not turn.plan_id or not turn.store:return None
    with turn.store.connect() as db:
        row=db.execute("SELECT * FROM plans WHERE id=? AND scope=? AND status='active' AND lease_task=?",
                       (turn.plan_id,turn.scope,turn.id)).fetchone()
        if not row:return None
        current=_view(db,row,False)
        ops=_rows(db,row["id"],row["cursor"])
        eligible=[r for r in ops if _acceptable(r)]
        phase={"plan_id":row["id"],"step":current["current_step"],"eligible":len(eligible),
                "unresolved":sum(_unresolved(db,r,ops) for r in ops)}
        contract=_contract(db,row["id"],row["cursor"])
        if contract:
            phase["typed"]=True
            phase["tool"]=contract["tool"]
            phase["remaining"]=max(0,turn.plan_budget-turn.plan_checkpoints)
            recovery=plan_recovery.pending(ops,contract,turn.id)
            if recovery:
                # Do not expose raw mutation arguments during recovery.
                phase["recovery"]=recovery
                return phase
            if turn.contract_arguments and row["cursor"]<len(turn.contract_arguments):
                phase["arguments"]=turn.contract_arguments[row["cursor"]]
            elif "read_arguments" in contract:phase["arguments"]=contract["read_arguments"]
            # Future mutation payloads must be supplied anew, not recovered
            # from an executable recipe stored in the ledger.
        return phase

def turn_summary():
    from . import task_runtime as T
    turn=T.current()
    if not turn or not turn.plan_id or not turn.store:return None
    with turn.store.connect() as db:
        row=db.execute("SELECT * FROM plans WHERE id=? AND scope=?",(turn.plan_id,turn.scope)).fetchone()
        if not row:return None
        result=_view(db,row,False)
        if result["status"]=="active" and row["lease_task"]==turn.id:
            result["status"]="needs_review" if _uncertain(db,row["id"],row["cursor"]) else "paused"
        return result


def select_current_step(args):
    """Resolve the model's explicit empty-argument step selection."""
    if not batch_enabled() or args!={}:
        raise ValueError("execute_current_step requires an empty argument object")
    phase=execution_phase()
    if not phase or not phase.get("typed") or phase.get("recovery") or not phase.get("remaining") or "arguments" not in phase:
        raise ValueError("No exact executable step is attached to this turn")
    from . import task_runtime as T
    turn=T.current()
    if not turn or turn.provider!="local" or turn.plan_boundary:
        raise ValueError("The current plan lease is unavailable")
    tool=phase["tool"]
    exact=dict(phase["arguments"])
    with turn.store.connect() as db:
        row=db.execute("SELECT * FROM plans WHERE id=? AND scope=? AND status='active' AND lease_task=?",
                       (turn.plan_id,turn.scope,turn.id)).fetchone()
        if not row or row["cursor"]+1!=phase["step"]["step"]:
            raise ValueError("Plan step changed")
        contract=_contract(db,row["id"],row["cursor"])
        if not contract or not contracts.matches(contract,tool,exact):
            raise ValueError("The current arguments do not match the saved contract")
    return tool,exact

def select_recovery_step(args):
    """Resolve only an explicitly selected, current-turn recovery offer."""
    from . import task_runtime as T
    if not plan_recovery.enabled() or args!={}:
        raise ValueError("recover_current_step requires an empty argument object")
    turn=T.current()
    if (not turn or turn.provider!="local" or not turn.store or not turn.plan_id
            or turn.plan_boundary or turn.plan_checkpoints>=turn.plan_budget):
        raise ValueError("No live recovery lease")
    with turn.store.connect() as db:
        row=db.execute("SELECT * FROM plans WHERE id=? AND scope=? AND status='active' AND lease_task=?",
                       (turn.plan_id,turn.scope,turn.id)).fetchone()
        if not row:raise ValueError("No live recovery lease")
        cursor=row["cursor"]
        contract=_contract(db,row["id"],cursor)
        recovery=plan_recovery.pending(_rows(db,row["id"],cursor),contract,turn.id)
        if not recovery:raise ValueError("No bounded recovery offer remains")
        exact=(turn.contract_arguments[cursor] if turn.contract_arguments and cursor<len(turn.contract_arguments)
               else contract.get("read_arguments"))
        tool,exact=plan_recovery.resolve(recovery,contract,exact)
        turn.recovery_selection=plan_recovery.selection(row["id"],cursor,recovery,tool,exact)
        return tool,exact
