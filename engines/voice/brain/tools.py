"""Explicit, bounded read-only model tools. No shell or arbitrary file access."""
from __future__ import annotations
import ast
from datetime import datetime
import json
import math
import operator
import re
import shutil
import subprocess
from pathlib import Path
from urllib.request import urlopen
from . import memory

def spec(name,description,properties):
    return {"type":"function","function":{"name":name,"description":description,
        "parameters":{"type":"object","properties":properties,"required":list(properties),"additionalProperties":False}}}

SCHEMAS={
 "get_time":spec("get_time","Read actual local date and time",{}),
 "calculator":spec("calculator","Evaluate arithmetic with numbers and + - * / % **",{"expression":{"type":"string"}}),
 "system_status":spec("system_status","Read actual local RAM, disk, GPU and engine health",{}),
 "recall_memory":spec("recall_memory","Retrieve previous user statements and relevant local vault passages",{"query":{"type":"string"}}),
 "terminal_plan":spec("terminal_plan","Propose ONE Linux command for human terminal review. Does not execute. No sudo or shell pipelines.",{"command":{"type":"string"}}),
}
def select(text):
    from desktop.actions import is_plan
    if is_plan(text):
        return [SCHEMAS["terminal_plan"]]
    if re.match(r"^(?:if|suppose|imagine|assume)\b",text.strip(),re.I):
        return []
    if re.match(r"^(?:please\s+)?(?:explain|how (?:does|do|to|can)|what (?:is|are|does) (?:a |an |the )?(?:calculator|calculation|memory|ram|vram|gpu|cpu)|tell me about)\b",text,re.I) and not re.search(r"\b(?:my|current|actual|installed|running|previous|earlier)\b",text,re.I):
        return []
    names=[]
    if re.search(r"\b(?:calculate|calculator)\b|\d\s*[+*/%]\s*\d",text,re.I) or (re.search(r"\d",text) and re.search(r"\b(?:multiply|multiplied|divide|divided|plus|minus|percent|times|square root)\b",text,re.I)):
        names.append("calculator")
    if re.search(r"\b(?:current time|time is it|today.s date|what date|what day|local time|date today)\b",text,re.I): names.append("get_time")
    if re.search(r"\b(?:gpu|vram|ram|disk|cpu|system|engine|service)\b.*\b(?:usage|free|status|health|memory|running|available|temperature)\b|\b(?:how much|check|status of)\b.*\b(?:gpu|vram|ram|disk|cpu|memory|engine)\b",text,re.I): names.append("system_status")
    from .prompt import needs_memory
    if not names and needs_memory(text) and memory.MEMORY_QUERY.search(text) and not re.match(r"^(?:please\s+)?remember(?: that)?\b",text,re.I):
        names.append("recall_memory")
    return [SCHEMAS[n] for n in names]

OPS={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv,ast.Mod:operator.mod,ast.Pow:operator.pow}
def calculate(expression):
    if not isinstance(expression,str) or len(expression)>160: raise ValueError("Expression too long")
    root=ast.parse(expression,mode="eval")
    if len(list(ast.walk(root)))>60: raise ValueError("Expression too complex")
    def ev(n):
        if isinstance(n,ast.Constant) and type(n.value) in (int,float):
            v=n.value
        elif isinstance(n,ast.UnaryOp) and type(n.op) in (ast.UAdd,ast.USub):
            v=ev(n.operand)*(-1 if isinstance(n.op,ast.USub) else 1)
        elif isinstance(n,ast.BinOp) and type(n.op) in OPS:
            a,b=ev(n.left),ev(n.right)
            if isinstance(n.op,ast.Pow) and abs(b)>16: raise ValueError("Exponent too large")
            v=OPS[type(n.op)](a,b)
        else: raise ValueError("Only basic arithmetic is allowed")
        if abs(v)>10**100 or not math.isfinite(float(v)): raise ValueError("Number too large")
        return v
    return ev(root.body)

def status():
    d=shutil.disk_usage("/")
    m={}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key,value=line.split(":",1)
        if key in ("MemTotal","MemAvailable"): m[key+"_mib"]=int(value.split()[0])//1024
    data={"disk_free_mib":d.free//1048576,"ram":m}
    try:
        p=subprocess.run(["nvidia-smi","--query-gpu=memory.total,memory.used,memory.free","--format=csv,noheader,nounits"],capture_output=True,text=True,timeout=2,check=True)
        total,used,free=map(int,p.stdout.strip().splitlines()[0].split(","))
        data["gpu"]={"total_mib":total,"used_mib":used,"free_mib":free}
    except (OSError,ValueError,subprocess.SubprocessError,IndexError):
        data["gpu"]="unavailable"
    data["services"]={}
    for name,port,route in (("ASR",8780,"/health/ready"),("LLM",8081,"/health"),("TTS",9880,"/health"),("voice",8760,"/health")):
        try:
            with urlopen(f"http://127.0.0.1:{port}{route}",timeout=1) as r: v=json.load(r)
            data["services"][name]=v.get("state") or ("ready" if v.get("ready") else v.get("status"))
        except Exception: data["services"][name]="unavailable"
    return data

def execute(name,args,allowed,path):
    if name not in allowed or name not in SCHEMAS:
        return {"error":"Tool not authorized for this request"}
    if not isinstance(args,dict): return {"error":"Invalid arguments"}
    expected=SCHEMAS[name]["function"]["parameters"]["properties"]
    if set(args)!=set(expected) or any(not isinstance(v,str) or len(v)>1000 for v in args.values()):
        return {"error":"Invalid arguments"}
    try:
        if name=="terminal_plan":
            from desktop.terminal import request
            return request(args["command"],force_review=True)
        if name=="calculator": return {"value":calculate(args["expression"])}
        if name=="get_time": return {"local_time":datetime.now().astimezone().isoformat()}
        if name=="system_status": return status()
        if name=="recall_memory": return {"records":memory.recall(args["query"],path,1800) or "No matching record found"}
    except Exception as exc:
        return {"error":type(exc).__name__}
    return {"error":"Unsupported tool"}

def exact_arithmetic(text):
    """A narrow deterministic arithmetic request; no arbitrary code evaluation."""
    q=text.strip()
    q=re.sub(r"^(?:please\s+)?(?:calculate|compute|what is|what's|how much is|solve)\s+","",q,flags=re.I)
    q=re.sub(r"[?.!]?\s*(?:using (?:the )?calculator|use (?:the )?calculator|answer with just (?:the )?number|just (?:the )?number|only (?:the )?number)[?.! ]*$","",q,flags=re.I)
    q=q.rstrip("?.! ")
    for a,b in (("multiplied by","*"),("divided by","/"),("plus","+"),("minus","-"),("times","*"),("×","*"),("÷","/")):
        q=re.sub(r"\b"+a+r"\b",b,q,flags=re.I) if a.isascii() else q.replace(a,b)
    if not re.fullmatch(r"[0-9 .+*/%()\-]+",q) or not re.search(r"\d",q) or not re.search(r"[+*/%\-]",q):
        return None
    try:
        value=calculate(q)
        if isinstance(value,float) and value.is_integer():value=int(value)
        return str(value)
    except (ValueError,TypeError,SyntaxError,ArithmeticError):
        return None
