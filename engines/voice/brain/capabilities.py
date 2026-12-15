"""Trusted capability registry; loading is an application action, never a model tool."""
from copy import deepcopy
from dataclasses import dataclass
from typing import Callable

@dataclass(frozen=True)
class Capability:
    name: str
    version: int
    schema: dict
    result_schema: dict
    effect: str
    resolve: Callable
    available: Callable
    execute: Callable
    verify: Callable
    retry: str
    argument_validator: Callable|None=None

def arguments(schema,args):
    if not isinstance(args,dict) or not set(schema["required"])<=set(args)<=set(schema["properties"]):
        raise ValueError("Incorrect capability arguments")
    for key,value in args.items():
        f=schema["properties"][key]
        if f["type"]=="string":
            if not isinstance(value,str) or len(value)>f.get("maxLength",262144):raise ValueError("Invalid string argument")
        elif f["type"]=="integer":
            if type(value) is not int or not f.get("minimum",0)<=value<=f.get("maximum",1000000):raise ValueError("Invalid integer argument")
        else:raise ValueError("Unsupported argument type")
        if "enum" in f and value not in f["enum"]:raise ValueError("Invalid argument choice")
    return args

def result_valid(schema,result):
    if schema.get("type")!="object" or not isinstance(result,dict):return False
    if not set(schema.get("required",[]))<=result.keys():return False
    for key,field in schema.get("properties",{}).items():
        if key not in result:continue
        v=result[key];kind=field.get("type")
        if kind=="boolean" and type(v) is not bool:return False
        if kind=="integer" and type(v) is not int:return False
        if kind=="string" and not isinstance(v,str):return False
        if kind=="object" and not isinstance(v,dict):return False
        if kind=="array" and not isinstance(v,list):return False
        if "enum" in field and v not in field["enum"]:return False
    return True

class Registry:
    def __init__(self):self._items={}
    def load(self,capabilities):
        incoming=tuple(capabilities)
        if any(not isinstance(c,Capability) or c.version<1 or c.schema["function"]["name"]!=c.name for c in incoming):
            raise ValueError("Invalid capability")
        names=[c.name for c in incoming]
        if len(set(names))!=len(names) or set(names)&self._items.keys():raise ValueError("Duplicate capability")
        self._items.update((c.name,c) for c in incoming)
    def get(self,name):
        try:return self._items[name]
        except KeyError:raise ValueError("Unknown capability") from None
    def discover(self,context):
        return [deepcopy(c.schema) for c in self._items.values() if c.available(context)]
    def dispatch(self,name,args,context,authorize):
        c=self.get(name)
        if not c.available(context):raise ValueError("Capability unavailable")
        a=c.argument_validator(args) if c.argument_validator else arguments(c.schema["function"]["parameters"],args)
        target=c.resolve(context,a)
        decision=authorize(c,target,a)
        if decision is not None:
            if not isinstance(decision,dict):raise RuntimeError("Invalid authorization decision")
            return decision
        result=c.execute(context,a)
        if not result_valid(c.result_schema,result) or not c.verify(context,a,result):
            raise RuntimeError("Invalid capability receipt")
        return result
