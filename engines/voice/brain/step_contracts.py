"""Exact, bounded contracts over existing native tools.

A contract constrains a subsequent model-selected call; it is not a stored
script or permission to act. Only fingerprints, safe targets and verification
metadata are persisted. Raw mutation arguments and output stay in the turn.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import PurePosixPath
import re

TOOLS=frozenset({"write_file","edit_file","read_file","list_files","terminal",
                 "calculator","get_time","system_status","host_diagnostic","find_apps"})
FILE_TOOLS=frozenset({"write_file","edit_file","read_file","list_files"})
MUTATING=frozenset({"write_file","edit_file","terminal"})
MAX_ACTIONS=8
MAX_ARGUMENT_BYTES=20000
HASH=re.compile(r"[0-9a-f]{64}")

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        separators=(",",":"),allow_nan=False).encode("utf-8")).hexdigest()

def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def workspace_name(value):
    if not isinstance(value,str) or not value or len(value)>512 or "\x00" in value:
        raise ValueError("Invalid workspace path")
    if value=="/workspace":value="."
    elif value.startswith("/workspace/"):value=value[len("/workspace/"):]
    p=PurePosixPath(value)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError("Use a path inside the isolated workspace")
    return p.as_posix()

def canonical(tool,args):
    if not isinstance(args,dict):raise ValueError("Expected tool argument object")
    a=dict(args)
    if tool in FILE_TOOLS:a["path"]=workspace_name(a.get("path"))
    if tool=="terminal":a["cwd"]=workspace_name(a.get("cwd","."))
    return a

def normalize_call(tool,args):
    # Normalize the literal /workspace mount alias, never a host path.
    # Invalid paths still reach existing validation, not a host filesystem.
    if tool not in FILE_TOOLS|{"terminal"} or not isinstance(args,dict):return args
    try:return canonical(tool,args)
    except ValueError:return args

def schema():
    """Small, bounded authoring schema; per-tool validation is authoritative."""
    fields={k:{"type":"string","maxLength":MAX_ARGUMENT_BYTES} for k in
            ("path","content","old","new","command","cwd","expected_output",
             "expression","kind","application")}
    return {"type":"array","minItems":2,"maxItems":MAX_ACTIONS,
            "items":{"type":"object","properties":{
                "tool":{"type":"string","enum":sorted(TOOLS)},
                "arguments":{"type":"object","properties":fields,"additionalProperties":False}},
                "required":["tool","arguments"],"additionalProperties":False}}

def exact_schema():
    """Discriminated action branches derived from the actual tool catalog.
    Used by grammar-constrained no-tools requests, not a new capability.
    Runtime validation remains authoritative on every provider.
    """
    from copy import deepcopy
    from . import universal
    branches=[]
    for tool in sorted(TOOLS):
        params=deepcopy(universal.BY_NAME[tool])
        if tool=="terminal":
            params["required"]=["command","expected_output"]
        branches.append({"type":"object","properties":{
            "tool":{"type":"string","enum":[tool]},"arguments":params},
            "required":["tool","arguments"],"additionalProperties":False})
    return {"type":"array","minItems":2,"maxItems":MAX_ACTIONS,
            "items":{"anyOf":branches}}


def validate_shape(actions,*,minimum=2):
    if not isinstance(actions,list) or not minimum<=len(actions)<=MAX_ACTIONS:
        raise ValueError(f"Provide {minimum}-8 typed actions")
    for action in actions:
        if not isinstance(action,dict) or set(action)!={"tool","arguments"}:
            raise ValueError("Each action needs tool and arguments")
        tool=action["tool"]
        args=action["arguments"]
        if not isinstance(tool,str) or tool not in TOOLS or not isinstance(args,dict):
            raise ValueError("Unsupported typed action")
        if len(args)>5 or any(not isinstance(k,str) or not isinstance(v,str) for k,v in args.items()):
            raise ValueError("Typed arguments must be bounded strings")
    if len(json.dumps(actions,ensure_ascii=False).encode("utf-8"))>MAX_ARGUMENT_BYTES:
        raise ValueError("Typed plan exceeds the argument budget")

def build(actions,*,minimum=2):
    from . import universal
    validate_shape(actions,minimum=minimum)
    contracts=[]
    ephemeral=[]
    known={}
    for action in actions:
        tool=action["tool"]
        args=canonical(tool,action["arguments"])
        universal.validate(tool,args)
        if tool in FILE_TOOLS and tool!="list_files" and args["path"]==".":
            raise ValueError("Expected a workspace file")
        if tool=="terminal" and "expected_output" not in args:
            raise ValueError("Typed terminal steps require expected_output")
        contract={"tool":tool,"arguments_sha256":digest(args)}
        if tool in FILE_TOOLS:
            contract["path"]=args["path"]
        if tool=="write_file":
            contract["expected_sha256"]=_sha(args["content"])
            known[args["path"]]=contract["expected_sha256"]
        elif tool=="edit_file":
            known.pop(args["path"],None)
        elif tool=="read_file" and args["path"] in known:
            contract["expected_sha256"]=known[args["path"]]
        elif tool=="terminal":
            known.clear()
            contract["expected_output_sha256"]=_sha(args["expected_output"].removesuffix("\n"))
        elif tool=="host_diagnostic":
            contract["kind"]=args["kind"]
        elif tool=="find_apps":
            contract["application"]=args["application"][:120]
        # Store only exact read-only targets. Mutation payloads and arbitrary
        # expressions are deliberately not written into the database.
        if tool in ("read_file","list_files","get_time","system_status","host_diagnostic","find_apps"):
            contract["read_arguments"]=args
        contracts.append(contract)
        ephemeral.append(args)
    return contracts,ephemeral

def label(contract):
    tool=contract["tool"]
    target=contract.get("path") or contract.get("kind") or contract.get("application")
    return tool.replace("_"," ")+((": "+target) if target else "")

def matches(contract,tool,args):
    if tool!=contract["tool"]:return False
    try:return digest(canonical(tool,args))==contract["arguments_sha256"]
    except (ValueError,TypeError):return False

def verify(contract,status,result):
    if status!="completed" or not isinstance(result,dict):
        return False
    if "error" in result or result.get("cancelled") or result.get("limited"):
        return False
    if any(isinstance(result.get(k),dict) and result[k].get("matched") is False
           for k in ("output_check","artifact_check","format_check")):
        return False
    tool=contract["tool"]
    if tool in ("write_file","edit_file","read_file"):
        value=result.get("sha256")
        if (result.get("verified") is not True or result.get("path")!=contract["path"]
            or not isinstance(value,str) or not HASH.fullmatch(value)):
            return False
        if contract.get("expected_sha256",value)!=value:return False
        if tool=="read_file":
            content=result.get("content")
            return (isinstance(content,str) and result.get("truncated") is False
                    and _sha(content)==value)
        return True
    if tool=="terminal":
        output=result.get("output")
        return (type(result.get("returncode")) is int and result["returncode"]==0
                and isinstance(output,str) and _sha(output.removesuffix("\n"))==contract["expected_output_sha256"])
    if tool=="list_files":
        return result.get("path")==contract["path"] and isinstance(result.get("entries"),list)
    if tool=="calculator":
        value=result.get("value")
        return type(value) in (int,float) and (type(value) is int or math.isfinite(value))
    if tool=="get_time":return isinstance(result.get("local_time"),str) and bool(result["local_time"])
    if tool=="find_apps":
        # This is an observation of available apps, not an assertion that
        # a requested application exists. Require the actual search shape.
        return isinstance(result.get("matches"),list) or type(result.get("total_matches")) is int
    # Diagnostics need at least one observed field; unavailable values
    # are still observations, not proof of service health.
    return bool(result) and tool in ("host_diagnostic","system_status")

def _display(value,limit=1800):
    if not isinstance(value,str):value=json.dumps(value,ensure_ascii=False,default=str)
    value="".join(c if c.isprintable() or c in "\n\t" else "\ufffd" for c in value)
    return value[:limit]+("\n[Output shortened for display.]" if len(value)>limit else "")

def render(contract,result,progress,matched):
    name=label(contract)
    if not matched:
        return ("The "+name+" step did not pass its execution contract. "
                "I did not advance the checkpoint. "
                +(_display(result.get("error"),240) if result.get("error") else
                  "The observed result did not match the required evidence."))
    tool=contract["tool"]
    if tool=="read_file":
        message="Read "+contract["path"]+". Observed content:\n"+_display(result["content"])
    elif tool in ("write_file","edit_file"):
        message="Verified "+("creation" if tool=="write_file" else "edit")+" of "+contract["path"]+"."
    elif tool=="terminal":
        message="The workspace command exited with code 0 and matched the expected output. Observed output:\n"+_display(result["output"])
    elif tool=="calculator":
        message="Calculated result: "+_display(result["value"])
    elif tool=="get_time":
        message="Local time: "+_display(result["local_time"])
    else:
        message="Observed "+name+":\n"+_display(result)
    if progress["status"]=="paused":
        message+="\nNext step: "+progress["current_step"]["label"]+"."
    return message
