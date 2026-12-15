"""Create and visibly run a freshly generated Python terminal program."""
from __future__ import annotations

import ast
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time

from . import activity, task_runtime, workspace


def intent(text):
    """Only a positive build request can select this source-only contract."""
    q = " ".join(text.casefold().replace("’", "'").split())
    if not re.match(r"^(?:(?:hey |please |moonlight[, ]+|zero two[, ]+|can you |could you |i want you to )+)?(?:make|build|create|write|wrtie|code|develop)\b", q):
        return None
    if not (re.search(r"\bpython(?:3)?\b", q) and re.search(r"\b(?:terminal|kitty|tereminal)\b", q)):
        return None
    # An exclusion of installed programs is not itself a request to run one.
    q = re.sub(r"\b(?:do not|don't|dont|never) (?:use|open|run|launch) (?:any |a |the )?(?:pre[- ]?buil[td]s?|installed|existing)\b", "", q)
    if re.search(r"\b(?:don't|dont|do not|never|without|avoid|no need to)\b.{0,32}\b(?:open|run|start|launch|execute)(?:ing)?\b", q):
        return "save"
    if re.search(r"\b(?:open|run|launch|start|execute)\b", q):
        return "launch"
    return "save" if "clock" in q else None


def validate_source(args, clock):
    if not isinstance(args, dict) or set(args) != {"path","content"}:
        raise ValueError("Supply one Python filename and its complete content")
    name, source = args["path"], args["content"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,90}\.py", name):
        raise ValueError("Use a simple relative .py filename")
    if not isinstance(source, str) or not source.strip() or len(source) > 16000:
        raise ValueError("Supply a complete, bounded Python program")
    try:
        tree = ast.parse(source)
        compile(tree, name, "exec")
    except (SyntaxError, ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid Python syntax. Return complete executable code.") from exc
    if clock:
        imports = set()
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(a.name for a in node.names)
            if isinstance(node, ast.ImportFrom):
                imports.add(node.module)
                names.update(a.asname or a.name for a in node.names)
            if isinstance(node, ast.Name):
                names.add(node.id)
            if isinstance(node, ast.Attribute):
                names.add(node.attr)
        if (imports - {"time","datetime","sys","math","calendar","zoneinfo","signal"}
                or names & {"exec","eval","__import__","system","popen","spawn","open","compile"}
                or "tty-clock" in source.casefold()):
            raise ValueError("Implement the clock directly using time, datetime and print. No external programs.")
        if not (imports & {"time","datetime"} and names & {"strftime","now","localtime","time","ctime"}
                and names & {"print","write"} and "sleep" in names
                and any(isinstance(n,(ast.While,ast.For)) for n in ast.walk(tree))):
            raise ValueError("Print the current local time in a loop and sleep between refreshes")
    return name, source


# Verify the bytes again inside the new terminal, immediately before execution.
_LOADER = """import hashlib,sys,pathlib
path, digest = sys.argv[1:]
data = pathlib.Path(path).read_bytes()
if hashlib.sha256(data).hexdigest() != digest:
    sys.exit('Starlight: source changed before launch')
sys.argv = [path]
exec(compile(data, path, 'exec'), {'__name__': '__main__', '__file__': path})
"""


def launch(name, digest, cancelled):
    from desktop import access, applications, terminal
    turn = task_runtime.current()
    if turn is None:
        return {"error":"A current owner request is required"}
    path = workspace.path(name)
    if workspace.read_for_verification(name)["sha256"] != digest:
        return {"error":"Source changed before launch"}
    kitty = shutil.which("kitty")
    if not kitty:
        return {"error":"Kitty is unavailable"}
    tag = "starlight-python-" + secrets.token_hex(6)
    argv = [kitty, "--class", tag, "--title", name, "/usr/bin/python3",
            "-I", "-B", "-u", "-c", _LOADER, str(path), digest]
    if cancelled():
        return {"cancelled":True}
    if access.mode() != "system":
        return terminal.request_script(shlex.join(argv) + " </dev/null >/dev/null 2>&1 &")
    proc = subprocess.Popen(["/usr/bin/setpriv","--no-new-privs","--",*argv], cwd=path.parent,
                            env=applications._env(),
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True, name="terminal-python-reaper").start()
    for _ in range(20):
        if cancelled():
            return {"cancelled":True, "status":"launch_requested"}
        if proc.poll() is not None:
            return {"error":"The terminal exited during startup"}
        windows = applications._windows()
        if windows is None:
            break
        if any(isinstance(w,dict) and w.get("mapped") and w.get("class")==tag for w in windows):
            time.sleep(.3)
            if proc.poll() is None:
                return {"status":"opened","path":name,"sha256":digest,"window_verified":True}
        time.sleep(.1)
    return {"status":"launch_requested","path":name,"window_verified":False}


def run(p, text, persona, path, action, send, cancelled, budget):
    from . import universal as U
    from desktop import terminal
    meta = U._TLS.meta
    meta.update(private=True, outcome="partial")
    clock = bool(re.search(r"\bclock\b", text, re.I))
    prompt = ("Write a new standalone Python 3 terminal program. Call write_file once with path "
              "and complete Python content, no fences. The runtime handles opening the file. "
              "Do not launch external applications or use an installed substitute.")
    if clock:
        prompt += (" Use time.strftime or datetime.now to display the actual time including seconds. "
                   "Refresh the same line every second with print, flush and time.sleep. "
                   "Use only time, datetime and sys. Exit on Ctrl+C.")
    messages = [{"role":"system","content":prompt},{"role":"user","content":text}]
    schemas = [U.spec("write_file","Create the complete new Python source file.",
                      {"path":U.S,"content":U.S})]
    for attempt in range(3):
        if cancelled():
            return ""
        limit = min(budget, 1200)
        U._fit(p, messages, schemas, False, limit)
        activity.stage("generating","Writing Python source")
        with U.provider.interruptible(cancelled):
            choice = send(messages, schemas, False, limit, 25, require_tool=True)
        if cancelled():
            return ""
        try:
            calls = U._decode_calls(choice["message"], {"write_file"}, set())
            if choice.get("finish_reason") != "tool_calls" or len(calls)!=1:
                raise ValueError("Return one complete write_file call")
            name, source = validate_source(calls[0][2], clock)
            break
        except (ValueError, U.provider.ProviderError, KeyError, TypeError) as exc:
            if attempt == 2:
                return "I couldn't verify a complete Python program. Nothing was opened."
            messages[0]["content"] += " Retry with one write_file call. " + str(exc)[:140]
    if workspace.path(name, missing=True).exists():
        name = name[:-3] + "-" + secrets.token_hex(3) + ".py"
    args = {"path":name,"content":source}
    if cancelled():
        return ""
    with activity.tool("write_file"):
        op = task_runtime.begin("write_file", args)
        try:
            with workspace.interruptible(cancelled):
                saved = U.execute("write_file", args, path, persona)
        except (ValueError, OSError, RuntimeError) as exc:
            task_runtime.finish(op, "error", {"error":type(exc).__name__})
            return "I couldn't save the Python file. Nothing was opened."
        meta["tool_calls"] += 1
        task_runtime.finish(op,"completed" if saved.get("verified") else "error",saved)
    if not saved.get("verified") or not saved.get("sha256"):
        return "I couldn't verify the saved file. Nothing was opened."
    prefix = f"Saved {name} in the agent workspace. "
    if action == "save":
        meta["outcome"]="completed"
        return prefix + "Syntax checked."
    if cancelled():
        return ""
    with activity.tool("open_python_terminal") as status:
        op = task_runtime.begin("open_python_terminal", {"path":name,"sha256":saved["sha256"]})
        try:
            result = launch(name, saved["sha256"], cancelled)
        except (OSError, ValueError, RuntimeError) as exc:
            result = {"error":"Terminal launch could not be confirmed"}
        meta["tool_calls"] += 1
        meta["desktop_result"] = {k:result[k] for k in ("status","window_verified","path") if k in result}
        state = ("approval" if result.get("kind")=="approval" else "cancelled" if result.get("cancelled")
                 else "completed" if result.get("window_verified") else "error" if result.get("error") else "observed")
        status["status"]=state
        task_runtime.finish(op,state,result)
        meta["outcome"] = state if state in ("approval","cancelled","completed") else "partial"
    if state == "approval":
        return prefix + terminal.render(result)
    if state == "cancelled":
        return ""
    if state == "completed":
        return prefix + "Opened that Python program in Kitty. Press Ctrl+C there to stop it."
    return prefix + (result.get("error") or "The launch was requested, but I couldn't verify its window.")
