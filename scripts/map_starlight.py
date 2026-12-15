#!/usr/bin/env python3
"""Inventory the project without importing application code or following symlinks."""
from pathlib import Path
from collections import Counter, defaultdict
import ast, datetime, hashlib, html, json, os, re, subprocess, sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / ("code-map-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
OLD = ROOT / "reports/code-map-20261212-dE5FJT/source-index.json"
def git(*args):
    return set(subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "-z", *args]).decode("utf-8", "surrogateescape").strip("\0").split("\0")) - {""}
tracked = git("--cached")
untracked = git("--others", "--exclude-standard")
paths = tracked | untracked
old_groups = {}
if OLD.is_file():
    old_groups = {f["path"]: f["group"] for f in json.loads(OLD.read_text())["files"]}
# Include ignored project-local entries as metadata only; do not enter dependencies,
# external links, private credential stores, git internals or generated caches.
pruned = []
skip_dirs = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".aws", ".ssh", ".gnupg", ".cache"}
for here, dirs, files in os.walk(ROOT, followlinks=False):
    base = Path(here).relative_to(ROOT)
    for name in dirs[:]:
        rel = (base / name).as_posix()
        p = ROOT / rel
        if p.is_symlink():
            paths.add(rel); dirs.remove(name)
        elif name in skip_dirs or rel.startswith("reports/code-map-"):
            pruned.append(rel); dirs.remove(name)
    for name in files:
        paths.add((base / name).as_posix())
exts = {".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".sh", ".bash", ".zsh", ".css", ".scss", ".html", ".toml", ".yaml", ".yml", ".json", ".service", ".timer", ".ini", ".cfg", ".conf", ".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".sql"}
privacy = re.compile(r"(^|/)(?:\.env(?:\.[^/]*)?|[^/]*(?:secret|credential|api[-_]?key|token[-_]?store|provider-keys)[^/]*)($|/)", re.I)
def group(p):
    if p in old_groups: return old_groups[p]
    if p.startswith("engines/voice/brain/"): return "Agent brain"
    if p.startswith("engines/voice/tui4/"): return "Textual TUI4"
    if "/tests/" in p or p.startswith("tests/") or Path(p).name.startswith("test_"): return "Tests"
    if p.startswith("engines/voice/desktop/"): return "Desktop tools"
    if p.startswith("engines/voice/"): return "Voice runtime"
    if p.startswith("engines/asr/"): return "ASR service"
    if p.startswith("engines/tts/"): return "TTS service"
    if p.startswith("core/"): return "Core orchestrator"
    if p.startswith("holo-deck/"): return "Holo Deck"
    if p.startswith(("packages/", "cli/")): return "CLI packages"
    if p.startswith("scripts/"): return "Scripts & benchmarks"
    if p.startswith(("services/", "runtime/", "config/")): return "Services & config"
    return "Other project source"
def should_scan(p):
    q=Path(p)
    if p not in tracked and p not in untracked: return False
    if p.startswith(("reports/", "local/", "models/", "logs/", "data/", "media/", ".git/", ".aws/", ".hermes/", ".pi/", ".codex/")): return False
    if any(part in skip_dirs or part in {"dist", "build", "vendor", "GPT_SoVITS", "qiqi_tts", "zero_two_tts"} for part in q.parts): return False
    if privacy.search(p): return False
    if q.suffix.lower()==".json" and not (q.name in {"package.json","tsconfig.json","pyrightconfig.json"} or p in old_groups): return False
    return q.suffix.lower() in exts or (p.startswith("bin/") and not q.suffix)
inventory, sources = [], []
for p in sorted(paths):
    q=ROOT/p
    entry={"path":p,"origin":"tracked" if p in tracked else "untracked" if p in untracked else "ignored/local"}
    try:
        info=q.lstat()
        entry.update(bytes=info.st_size,kind="symlink" if q.is_symlink() else "directory" if q.is_dir() else "file")
    except OSError:
        entry["kind"]="missing"; inventory.append(entry); continue
    inventory.append(entry)
    if entry["kind"]!="file" or not should_scan(p): continue
    if info.st_size>4*1024*1024:
        entry["scan"]="size limit"; continue
    try:
        raw=q.read_bytes(); text=raw.decode("utf-8-sig")
    except (OSError,UnicodeError):
        entry["scan"]="unreadable/non-text"; continue
    lang=q.suffix.lower().lstrip(".") or "script"
    record={"path":p,"group":group(p),"language":lang,"origin":entry["origin"],"bytes":len(raw),"lines":len(text.splitlines()),"sha256":hashlib.sha256(raw).hexdigest(),"imports":[],"symbols":[],"parse":"text"}
    if lang=="py":
        try:
            tree=ast.parse(text,filename=p)
            record["parse"]="ast"
            for n in ast.walk(tree):
                if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
                    record["symbols"].append({"name":n.name,"kind":type(n).__name__,"line":n.lineno})
                elif isinstance(n,ast.Import):
                    record["imports"].extend(a.name for a in n.names)
                elif isinstance(n,ast.ImportFrom):
                    base="."*n.level+(n.module or "")
                    if base: record["imports"].append(base)
                    if n.level or n.module:
                        record["imports"].extend(base+("." if n.module else "")+a.name for a in n.names if a.name!="*")
        except SyntaxError as exc:
            record.update(parse="error",error=f"{exc.msg} at line {exc.lineno}")
    elif lang in {"js","mjs","cjs","jsx","ts","tsx"}:
        record["parse"]="lexical"
        record["imports"]=re.findall(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)['"]([^'"]+)['"]""",text)
        record["symbols"]=[{"name":m.group(1),"kind":"declaration","line":text.count("\n",0,m.start())+1} for m in re.finditer(r"\b(?:function|class|interface|type)\s+([A-Za-z_$][\w$]*)",text)]
    elif lang=="json":
        try: json.loads(text); record["parse"]="json"
        except ValueError: record["parse"]="error"
    record["imports"]=sorted(set(record["imports"]))
    entry["scan"]="source"; sources.append(record)
lookup={f["path"]:f for f in sources}
def normalize(p):
    return os.path.normpath(str(p)).replace(os.sep,"/")
def candidates(stem,extensions):
    s=normalize(stem)
    return [s]+[s+e for e in extensions]+[s+"/__init__.py"]+[s+"/index"+e for e in extensions]
def resolve(f, imp):
    p=Path(f["path"])
    if f["language"]=="py":
        dots=len(imp)-len(imp.lstrip("."))
        name=imp[dots:].replace(".","/")
        roots=[p.parent]
        if dots:
            roots=[p.parent]
            for _ in range(dots-1): roots=[roots[0].parent]
        else:
            roots += [Path("engines/voice"),Path("engines/asr"),Path("engines/tts"),Path(".")]
        for r in roots:
            for c in candidates(r/name,[".py"]):
                if c in lookup and c!=f["path"]: return c
    elif imp.startswith("."):
        for c in candidates(p.parent/imp,[".ts",".tsx",".js",".jsx",".mjs",".cjs"]):
            if c in lookup and c!=f["path"]: return c
    return None
edges=set()
for f in sources:
    for imp in f["imports"]:
        target=resolve(f,imp)
        if target: edges.add((f["path"],target))
incoming=defaultdict(list); outgoing=defaultdict(list)
for a,b in sorted(edges): outgoing[a].append(b);incoming[b].append(a)
groups=defaultdict(lambda:{"files":0,"lines":0,"symbols":0})
for f in sources:
    f["incoming"]=incoming[f["path"]]; f["outgoing"]=outgoing[f["path"]]
    g=groups[f["group"]];g["files"]+=1;g["lines"]+=f["lines"];g["symbols"]+=len(f["symbols"])
ui=[f for f in sources if f["path"].startswith(("engines/voice/tui4/","holo-deck/","packages/","cli/"))]
summary={"root":str(ROOT),"timestamp":datetime.datetime.now().astimezone().isoformat(),"head":subprocess.check_output(["git","-C",str(ROOT),"rev-parse","--short","HEAD"],text=True).strip(),"tracked_entries":len(tracked),"unignored_entries":len(untracked),"inventory_entries":len(inventory),"inventory_kinds":dict(Counter(f["kind"] for f in inventory)),"scanned_files":len(sources),"lines":sum(f["lines"] for f in sources),"symbols":sum(len(f["symbols"]) for f in sources),"internal_edges":len(edges),"parse_modes":dict(Counter(f["parse"] for f in sources)),"groups":dict(sorted(groups.items())),"pruned_directories":sorted(pruned),"ui_source_count":len(ui)}
OUT.mkdir(parents=True,exist_ok=False)
def write(name,value): (OUT/name).write_text(json.dumps(value,ensure_ascii=True,indent=2)+"\n",encoding="utf-8")
write("summary.json",summary)
write("inventory.json",inventory)
write("source-index.json",{"summary":summary,"files":sources,"edges":[{"from":a,"to":b} for a,b in sorted(edges)]})
write("ui-fingerprints.json",{f["path"]:f["sha256"] for f in ui})
(OUT/"source-map.md").write_text("# Starlight source map\n\n"+ "\n".join(f"- {f['path']} | {f['group']} | {f['lines']} lines | {len(f['symbols'])} symbols | {f['parse']} | {len(f['outgoing'])} internal imports" for f in sources)+"\n")
(OUT/"dependencies.dot").write_text("digraph source {\\n".replace("\\n","\n")+"\n".join(f"  {json.dumps(a)} -> {json.dumps(b)};" for a,b in sorted(edges))+"\n}\n")
esc=html.escape
rows="\n".join("<tr><td>"+esc(f["path"])+"</td><td>"+esc(f["group"])+"</td><td>"+str(f["lines"])+"</td><td>"+str(len(f["symbols"]))+"</td><td>"+esc(f["parse"])+"</td><td><details><summary>"+str(len(f["outgoing"]))+" outgoing / "+str(len(f["incoming"]))+" incoming</summary>"+esc("\n".join(f["outgoing"]+["--- imported by ---"]+f["incoming"])).replace("\n","<br>")+"</details></td></tr>" for f in sources)
group_rows="".join(f"<li>{esc(k)}: {v['files']} files / {v['lines']:,} lines</li>" for k,v in sorted(groups.items()))
(OUT/"index.html").write_text(f"""<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Starlight Code Atlas</title><style>
body{{font:15px system-ui;background:#111824;color:#dce7f5;margin:30px;max-width:1500px}}h1{{font-size:28px}}a{{color:#95caff}}input{{width:min(90%,560px);padding:12px;background:#202d40;color:white;border:1px solid #536a85;border-radius:8px}}table{{border-collapse:collapse;width:100%;margin-top:18px}}td,th{{padding:9px 12px;border-bottom:1px solid #2f4055;text-align:left;vertical-align:top}}th{{position:sticky;top:0;background:#1e2c3d}}td:first-child{{overflow-wrap:anywhere}}small{{color:#aabbd2}}details{{max-width:440px;overflow-wrap:anywhere}}button{{background:#263950;color:white;padding:8px;border:1px solid #536a85;border-radius:6px}}</style>
<h1>Starlight Engine / Source Atlas</h1><p>{summary['timestamp']} · revision {summary['head']}</p><h2>{len(sources):,} source files · {summary['lines']:,} lines · {len(edges):,} resolved imports</h2>
<p>{len(inventory):,} inventory entries. Source parsing is static; no code was executed. Ignored entries and symlinks are metadata only. External dependencies, caches and private directories were not traversed.</p>
<p><a href="inventory.json">Inventory</a> · <a href="source-index.json">Source JSON</a> · <a href="source-map.md">Source list</a> · <a href="dependencies.dot">Graphviz</a></p>
<details><summary>Component breakdown</summary><ul>{group_rows}</ul></details><p><input id="q" placeholder="Filter path, group, parse status..." autocomplete="off"> <span id="count">{len(sources)}</span></p>
<table><thead><tr><th>File</th><th>Component</th><th>Lines</th><th>Symbols</th><th>Parse</th><th>Dependencies</th></tr></thead><tbody id="rows">{rows}</tbody></table>
<script>const q=document.getElementById('q'),r=[...document.querySelectorAll('#rows tr')];q.addEventListener('input',()=>{{let n=0;for(const e of r){{e.hidden=!e.textContent.toLowerCase().includes(q.value.toLowerCase());if(!e.hidden)n++}}document.getElementById('count').textContent=n}})</script></html>""",encoding="utf-8")
print("ATLAS",OUT)
print(json.dumps({k:v for k,v in summary.items() if k not in {"groups","pruned_directories"}},indent=2))
print("GROUPS",json.dumps(summary["groups"]))
print("PARSE_ERRORS",[(f["path"],f.get("error","invalid JSON")) for f in sources if f["parse"]=="error"])

