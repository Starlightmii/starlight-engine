"""Bounded, model-selected recovery of typed plan observations.

No mutation is retried, replaced, or marked successful by this module.
A read-back of a failed file mutation is evidence of current state only.
"""
import json
import os
from dataclasses import dataclass
from . import step_contracts as C

OBSERVATIONS=frozenset({"read_file","list_files","get_time","system_status","host_diagnostic","find_apps"})
KINDS=frozenset({"retry_observation","inspect_file"})

def enabled():
    return all(os.getenv("STARLIGHT_EXPERIMENTAL_"+k)=="1"
               for k in ("PLANS","PLAN_BATCH","PLAN_RECOVERY"))

def offer(contract,status,result):
    if (not enabled() or not isinstance(result,dict)
            or result.get("cancelled") or result.get("limited")
            or status in ("cancelled","approval","running")):
        return None
    tool=contract["tool"]
    if tool in OBSERVATIONS and status=="error" and "error" in result:
        return "retry_observation"
    if tool in ("write_file","edit_file") and status in ("error","uncertain","observed","completed"):
        return "inspect_file"
    return None

def pending(rows,contract,task_id):
    """One durable offer per step, only during the original live turn."""
    if not enabled() or len(rows)!=1 or not contract:return None
    row=rows[0]
    if row["task_id"]!=task_id or row["tool"]!=contract["tool"]:return None
    receipt=json.loads(row["receipt"])
    kind=receipt.get("recovery_offer")
    if kind not in KINDS or receipt.get("contract_check",{}).get("matched") is not False:return None
    if kind=="retry_observation" and (row["mutating"] or row["tool"] not in OBSERVATIONS or row["status"]!="error"):
        return None
    if kind=="inspect_file" and (not row["mutating"] or row["tool"] not in ("write_file","edit_file")
                                 or row["status"]!="uncertain"):
        return None
    return {"kind":kind,"failure_id":row["id"]}

def resolve(pending,contract,exact):
    if pending["kind"]=="inspect_file":
        return "read_file",{"path":contract["path"]}
    if not isinstance(exact,dict) or not C.matches(contract,contract["tool"],exact):
        raise ValueError("Exact observation arguments are unavailable")
    return contract["tool"],dict(exact)

@dataclass(frozen=True)
class Selection:
    plan_id:str
    cursor:int
    failure_id:str
    kind:str
    tool:str
    digest:str

def selection(plan_id,cursor,pending,tool,args):
    return Selection(plan_id,cursor,pending["failure_id"],pending["kind"],tool,C.digest(args))

def selected(value,plan_id,cursor,pending,tool,args):
    return isinstance(value,Selection) and value==selection(plan_id,cursor,pending,tool,args)

def inspection(contract,status,result):
    observed=C.verify({"tool":"read_file","path":contract["path"]},status,result)
    expected=contract.get("expected_sha256")
    return {"kind":"inspect_file","observed":observed,
            "matches_expected":(result["sha256"]==expected) if observed and expected else None}

def describe_inspection(contract,info):
    target=contract["path"]
    if not info["observed"]:
        return "I could not verify the current contents of "+target+". The original mutation remains unresolved."
    if info["matches_expected"] is True:
        text="A fresh read confirms "+target+" currently matches the required content."
    elif info["matches_expected"] is False:
        text="A fresh read confirms "+target+" does not match the required content."
    else:
        text="I inspected the current contents of "+target+"."
    return text+" This does not prove the original mutation succeeded. The plan remains stopped for review; I did not repeat it."
