"""Trusted registry adapter preserving the established native tool policies."""
from dataclasses import dataclass
from . import capabilities as C

@dataclass(frozen=True)
class Context:
    path:object
    persona:str
    approved:bool=False

EFFECTS={
    "open_web":"desktop","play_media":"desktop","media":"desktop",
    "launch_app":"desktop","close_app":"desktop","browser":"desktop",
    "network_speed":"network","assistant":"assistant_control","memory":"memory",
    "find_apps":"inspect","observe_desktop":"inspect","calculator":"inspect",
    "get_time":"inspect","system_status":"inspect","host_diagnostic":"inspect",
    "list_files":"inspect","read_file":"inspect","write_file":"isolated_write",
    "edit_file":"isolated_write","terminal":"isolated_run","workspace_process":"isolated_process",
    "task_plan":"task_control","task_state":"inspect","host_command":"reviewed_host",
    "open_terminal":"reviewed_host","process":"reviewed_host","admin_command":"reviewed_host",
    "background_reasoning":"analysis_job",
    "os_control":"desktop","alarms":"desktop","system_care":"desktop",
    "canvas":"desktop","screen_vision":"desktop","briefing":"desktop"
}
def target(context,args):
    for field in ("path","cwd","application","job_id","task_id","plan_id","approval_id","kind","value","action"):
        if isinstance(args.get(field),str):return args[field]
    return "local-capability"

def build(catalog,validate,execute):
    registry=C.Registry();entries=[]
    for schema in catalog:
        name=schema["function"]["name"]
        if name not in EFFECTS:raise ValueError("Missing established capability classification")
        entries.append(C.Capability(name,1,schema,{"type":"object"},EFFECTS[name],target,
            lambda _:True,lambda context,a,n=name:execute(n,a,context.path,context.persona),
            lambda context,a,r:isinstance(r,dict),
            "observe_only" if EFFECTS[name]=="inspect" else "never_automatically",
            argument_validator=lambda args,n=name:validate(n,args)))
    registry.load(entries);return registry
