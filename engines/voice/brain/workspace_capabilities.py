"""Migrate existing isolated workspace handlers without changing their authority."""
from . import capabilities as C,workspace as W
def build(catalog):
    handlers={"list_files":lambda a:W.ls(a["path"]),
              "read_file":lambda a:W.read(a["path"]),
              "write_file":lambda a:W.write(a["path"],a["content"]),
              "edit_file":lambda a:W.edit(a["path"],a["old"],a["new"]),
              "terminal":lambda a:W.shell(a["command"],cwd=a["cwd"]) if "cwd" in a else W.shell(a["command"])}
    registry=C.Registry()
    for schema in catalog:
        name=schema["function"]["name"]
        if name not in handlers:continue
        effect="inspect" if name in ("list_files","read_file") else "isolated_write" if name!="terminal" else "isolated_run"
        registry.load([C.Capability(name,1,schema,{"type":"object"},effect,
            lambda _,a:a.get("path",a.get("cwd",".")),lambda _:True,
            lambda _,a,fn=handlers[name]:fn(a),lambda _c,_a,r:isinstance(r,dict),
            "observe_only" if effect=="inspect" else "never_automatically")])
    return registry

def authorize(capability,target,args):
    # Existing workspace primitives own actual path resolution, locking
    # and cancellation. No grant to the host or desktop is inherited.
    return None
