"""Host diagnostics, exact local review and explicit owner system access."""
from __future__ import annotations
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import stat
import sys
import time
import tempfile
import unicodedata

ROOT=Path(__file__).resolve().parents[3]
TTL=600
MAX_PENDING=20
SAFE={
    ("pwd",): (),
    ("uname",): ("uname",),
    ("uname","-a"): ("uname","-a"),
    ("uname","-s"): ("uname","-s"),
    ("uptime",): ("uptime",),
    ("free",): ("free","-h"),
    ("free","-h"): ("free","-h"),
    ("df",): ("df","-h","/"),
    ("df","-h"): ("df","-h","/"),
    ("df","-h","/"): ("df","-h","/"),
    ("lsblk",): ("lsblk","-o","NAME,SIZE,TYPE"),
    ("lscpu",): ("lscpu",),
    ("nvidia-smi",): ("nvidia-smi","--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu","--format=csv"),
    ("ls",): ("ls","-1","--",str(ROOT)),
    ("ls","-l"): ("ls","-l","--",str(ROOT)),
    ("date",): ("date",),
    ("whoami",): ("whoami",),
    ("hostname",): ("hostname",),
}
UNITS={"starlight-engine","starlight-voice-loop","starlight-asr","starlight-llm","starlight-ggml-tts","starlight-diagnostics.timer"}
ID_RE=re.compile(r"^[0-9a-f]{12}$")

def state_dir():
    value=os.getenv("XDG_STATE_HOME","")
    root=Path(value) if value and Path(value).is_absolute() else Path.home()/".local/state"
    return root/"starlight"/"desktop"

def parse(command):
    if not isinstance(command,str) or not command.strip() or len(command)>1000 or any(ord(c)<32 or ord(c)==127 for c in command):
        raise ValueError("Use a single command of at most 1000 characters")
    # Shell constructs need a human's own terminal, not assistant execution.
    if any(c in command for c in (";","|","&","<",">","$","`")):
        raise ValueError("Shell pipelines, substitutions and redirections must be run manually in your terminal")
    argv=shlex.split(command)
    if not argv or len(argv)>64 or argv[0].startswith("-"):
        raise ValueError("Invalid command")
    if Path(argv[0]).name in ("sudo","su","doas","pkexec"):
        raise ValueError("Privileged commands must be run manually in your terminal")
    return argv

# Administrative proposals are deliberately separate from the ordinary
# unrestricted-as-user shell. Named operations and exact system executable
# argv proposals require a human TTY and normal sudo authentication.
ADMIN_ACTIONS={
    "service_start":("systemctl","start"),
    "service_stop":("systemctl","stop"),
    "service_restart":("systemctl","restart"),
    "service_reload":("systemctl","reload"),
    "service_enable":("systemctl","enable"),
    "service_disable":("systemctl","disable"),
    "package_install":("pacman","-S","--needed"),
    "package_remove":("pacman","-R"),
}


def _admin_binary(name):
    path=Path("/usr/bin")/name
    resolved=path.resolve(strict=True)
    if resolved.parent!=Path("/usr/bin").resolve():
        raise ValueError("Administrative executable must be a system binary")
    for part in (resolved,Path("/usr/bin"),Path("/usr")):
        info=part.stat()
        if info.st_uid!=0 or info.st_mode&0o022:
            raise ValueError("Administrative executable is not root-owned and protected")
    if not stat.S_ISREG(resolved.stat().st_mode) or not os.access(resolved,os.X_OK):
        raise ValueError("Administrative executable is unavailable")
    return str(resolved)


def admin_argv(operation,target):
    if operation=="exec":
        if (not isinstance(target,str) or not target.strip() or len(target)>1000
                or any(ord(c)<32 or ord(c)==127 for c in target)):
            raise ValueError("Provide one explicit administrative command without sudo")
        args=shlex.split(target)
        if not args or len(args)>64:
            raise ValueError("Provide one exact command and its arguments")
        exe=Path(args[0])
        if exe.name in ("sudo","su","doas","pkexec") or exe.name.startswith("-"):
            raise ValueError("Omit nested elevation commands")
        if exe.is_absolute():
            resolved=exe.resolve(strict=True)
            if resolved.parent!=Path("/usr/bin").resolve():
                raise ValueError("Use an installed root-owned system executable")
        elif len(exe.parts)!=1:
            raise ValueError("Use an installed system executable, not a relative path")
        # No shell interpretation. Literal arguments are reviewed on the
        # actual user's terminal, and sudo enforces the system policy.
        return [_admin_binary("sudo"),"--",_admin_binary(exe.name),*args[1:]]
    if operation not in ADMIN_ACTIONS or not isinstance(target,str):
        raise ValueError("Unsupported administrative operation")
    if operation.startswith("service_"):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,180}\.(?:service|socket|timer|mount|target)",target):
            raise ValueError("Provide one exact system unit name, including its suffix")
    elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+@-]{0,180}",target):
        raise ValueError("Provide one exact Arch package name, not an option or URL")
    binary,*args=ADMIN_ACTIONS[operation]
    return [_admin_binary("sudo"),"--",_admin_binary(binary),*args,target]


def _can_use_admin_tty():
    # A process launched through the ordinary assistant shell inherits the
    # kernel privilege guard. It cannot authenticate or escalate here.
    try:
        status=Path("/proc/self/status").read_text()
        return os.geteuid()!=0 and bool(re.search(r"^NoNewPrivs:\s+0\s*$",status,re.M))
    except OSError:
        return False


def script_argv(command):
    """Construct a host script with automatic privilege elevation disabled."""
    if not isinstance(command,str) or not command.strip() or len(command)>8000:
        raise ValueError("Provide a shell script of at most 8000 characters")
    if any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in command):
        raise ValueError("Control characters are not allowed in reviewed scripts")
    if not Path("/usr/bin/setpriv").is_file() or not Path("/usr/bin/bash").is_file():
        raise ValueError("Reviewed shell scripts require bash and setpriv")
    return ["/usr/bin/setpriv","--no-new-privs","--","/usr/bin/bash","--noprofile","--norc","-c",command]

def safe_argv(argv):
    key=tuple(argv)
    if key in SAFE:
        return SAFE[key]
    if len(key)==4 and key[:3]==("systemctl","--user","is-active") and key[3] in UNITS:
        return key
    if len(key)==3 and key[:2]==("pacman","-Q") and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9+._-]{0,99}",key[2]):
        return key
    return None

HOST_READS={
    "uptime":("uptime",),"memory":("free","-h"),"disk":("df","-h","/"),
    "cpu":("lscpu",),"gpu":("nvidia-smi",),
    "voice":("systemctl","--user","is-active","starlight-voice-loop"),
    "asr":("systemctl","--user","is-active","starlight-asr"),
    "llm":("systemctl","--user","is-active","starlight-llm"),
    "tts":("systemctl","--user","is-active","starlight-ggml-tts"),
}


def _local_asr_readiness():
    """Process active is not the same as a ready decoder."""
    from urllib.parse import urlsplit
    from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler
    from urllib.error import HTTPError
    from live_asr import get_asr_config
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):return None
    try:
        cfg=get_asr_config()
        u=urlsplit(cfg.get("service_http",""))
        if (cfg.get("backend")!="service" or u.scheme!="http" or u.hostname not in ("127.0.0.1","::1","localhost")
                or u.username or u.password or u.query or u.fragment or u.path.rstrip("/")):
            return {"state":"not_checked","detail":"Configured ASR is not a local service endpoint."}
        try:
            response=build_opener(ProxyHandler({}),NoRedirect()).open(u.geturl().rstrip("/")+"/health/ready",timeout=2)
        except HTTPError as e:
            if e.code!=503:return {"state":"unavailable","http_status":e.code}
            response=e
        with response:
            payload=json.loads(response.read(32768))
        if not isinstance(payload,dict):return {"state":"unavailable"}
        state=payload.get("state")
        states={"ready","loading","warming","waiting_vram","loading_failed","unloaded","error","failed","worker_stopped"}
        result={"state":state if state in states else "unknown"}
        if type(payload.get("worker_alive")) is bool:result["worker_alive"]=payload["worker_alive"]
        if type(payload.get("queue_depth")) is int and payload["queue_depth"]>=0:result["queue_depth"]=payload["queue_depth"]
        if result.get("worker_alive") is False:result["state"]="worker_stopped"
        return result
    except (LookupError,ValueError,OSError,TypeError):
        return {"state":"unavailable"}


def host_diagnostic(kind):
    """Read a fixed, local measurement without accepting shell syntax."""
    if kind not in HOST_READS:
        raise ValueError("Unknown read-only PC diagnostic")
    try:
        result=run_read(HOST_READS[kind])
    except (OSError,subprocess.SubprocessError):
        return {"error":"The local diagnostic did not complete.","kind":kind}
    if kind=="asr":result["decoder_readiness"]=_local_asr_readiness()
    return {**result,"kind":kind,"scope":"read-only host diagnostic"}


def clean(text,limit=2200):
    return "".join(c for c in str(text) if c in "\n\t" or (ord(c)>=32 and ord(c)!=127))[:limit]

def run_read(argv):
    args=safe_argv(argv)
    if args is None:
        raise ValueError("Command requires terminal approval")
    if not args:
        return {"returncode":0,"stdout":str(ROOT)}
    env={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8","HOME":str(Path.home()),
         "XDG_RUNTIME_DIR":os.getenv("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}")}
    if os.getenv("DBUS_SESSION_BUS_ADDRESS"):
        env["DBUS_SESSION_BUS_ADDRESS"]=os.environ["DBUS_SESSION_BUS_ADDRESS"]
    proc=subprocess.run(["/usr/bin/"+args[0],*args[1:]],cwd=ROOT,env=env,
                        capture_output=True,text=True,errors="replace",timeout=8,check=False)
    return {"returncode":proc.returncode,"stdout":clean(proc.stdout),"stderr":clean(proc.stderr,500)}

@contextlib.contextmanager
def locked():
    base=state_dir()
    base.mkdir(mode=0o700,parents=True,exist_ok=True)
    if base.is_symlink() or base.stat().st_uid!=os.getuid():
        raise RuntimeError("Unsafe command state directory")
    base.chmod(0o700)
    fd=os.open(base/"lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX)
        yield base
    finally:
        os.close(fd)

def resolve_cwd(cwd=None):
    """Resolve the exact host working directory used by execution and review."""
    selected = ROOT if cwd is None else Path(cwd).expanduser()
    if not selected.is_absolute():
        selected = ROOT / selected
    selected = selected.resolve(strict=True)
    info = selected.stat()
    if not selected.is_dir():
        raise ValueError("Host working directory must be a directory")
    return selected, {"device": info.st_dev, "inode": info.st_ino}


def read_pending(base,ident):
    if not ID_RE.fullmatch(ident):
        raise ValueError("Invalid approval identifier")
    path=base/(ident+".json")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd) as f:
        item=json.load(f)
    if item.get("id")!=ident or time.time()>item["expires"]:
        path.unlink(missing_ok=True)
        raise ValueError("Approval expired")
    if item.get("admin_review") is True:
        if item.get("shell_review") or item.get("cwd")!="/":
            raise ValueError("Invalid administrative approval record")
        argv=admin_argv(item["admin_operation"],item["admin_target"])
        if item["command"]!=shlex.join(argv):
            raise ValueError("Administrative command changed")
    else:
        argv=script_argv(item["command"]) if item.get("shell_review") is True else parse(item["command"])
    cwd, identity = resolve_cwd(item["cwd"])
    if argv != item["argv"] or str(cwd) != item["cwd"]:
        raise ValueError("Invalid approval record")
    if "cwd_identity" in item:
        if identity != item["cwd_identity"]:
            raise ValueError("Working directory changed. Create a new request.")
    elif cwd != ROOT:
        raise ValueError("Invalid legacy approval directory")
    return item

def pending():
    with locked() as base:
        items=[]
        for p in sorted(base.glob("*.json")):
            try: items.append(read_pending(base,p.stem))
            except (OSError,ValueError,KeyError,TypeError):continue
        return sorted(items,key=lambda x:x["created"])

def propose(command,*,shell_review=False,cwd=None,admin_operation=None,admin_target=None):
    admin_review=admin_operation is not None
    if admin_review:
        if shell_review or cwd not in (None,"/"):
            raise ValueError("Administrative requests use a fixed directory and no shell")
        argv=admin_argv(admin_operation,admin_target)
        command=shlex.join(argv)
        cwd="/"
    else:
        argv=script_argv(command) if shell_review else parse(command)
    selected, identity = resolve_cwd(cwd)
    with locked() as base:
        active=[]
        for p in base.glob("*.json"):
            try:active.append(read_pending(base,p.stem))
            except (OSError,ValueError,KeyError,TypeError):continue
        if len(active)>=MAX_PENDING:
            raise ValueError("Too many pending commands; review or cancel them first")
        ident=secrets.token_hex(6)
        item={"id":ident,"command":command,"argv":argv,"cwd":str(selected),
              "cwd_identity":identity,"created":time.time(),"expires":time.time()+TTL}
        if shell_review:item["shell_review"]=True
        if admin_review:item.update(admin_review=True,admin_operation=admin_operation,admin_target=admin_target)
        fd=os.open(base/(ident+".json"),os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"w") as f:
            json.dump(item,f);f.flush();os.fsync(f.fileno())
    return item

def request(command,*,force_review=False):
    argv=parse(command)
    if not force_review and safe_argv(argv) is not None:
        result=run_read(argv)
        return {"kind":"diagnostic",**result}
    item=propose(command)
    return {"kind":"approval","id":item["id"],"command":item["command"],"cwd":item["cwd"]}

def request_admin(operation,target):
    item=propose("",admin_operation=operation,admin_target=target)
    return {"kind":"approval","id":item["id"],"command":item["command"],
            "cwd":item["cwd"],"admin_review":True,"execution_started":False,
            "status":"awaiting_approval"}


def open_admin_review_terminal(ident):
    """Called only by the local UI after the owner clicks Review.

    Opening a terminal is not approval or execution of the proposed action.
    The CLI checks the record again, consumes it only after confirmation,
    and leaves authentication to the system's sudo. Never pass the proposed
    command itself to a terminal launcher.
    """
    if not _can_use_admin_tty():
        raise ValueError("Open your own ordinary terminal outside the assistant's guarded shell")
    with locked() as base:
        item=read_pending(base,ident)
        if item.get("admin_review") is not True:
            raise ValueError("Not an administrative proposal")
    kitty=shutil.which("kitty")
    cli=shutil.which("starlight")
    if not kitty or not cli:
        raise OSError("Kitty or Starlight CLI unavailable; use your own terminal")
    proc=subprocess.Popen([kitty,"--hold","--title","Starlight administrative review",
                           cli,"desktop","approve",ident],
                          cwd=str(Path.home()),start_new_session=True,
                          stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL)
    return {"status":"review_open_requested","id":ident,"pid":proc.pid}


def request_script(command,*,cwd=None):
    item=propose(command,shell_review=True,cwd=cwd)
    return {"kind":"approval","id":item["id"],"command":item["command"],
            "cwd":item["cwd"],"shell_review":True}

def run_host(argv, cwd, *, timeout=30, cancelled=lambda:False):
    """Run one owner-authorized command with bounded output and cancellation."""
    import selectors
    import signal
    if cancelled():
        return {"kind":"host","cancelled":True,"returncode":None,"status":"cancelled"}
    env = {k:v for k,v in os.environ.items()
           if not re.search(r"(KEY|TOKEN|PASSWORD|SECRET|CREDENTIAL|COOKIE)", k, re.I)
           and k not in ("BASH_ENV","ENV","PYTHONPATH","LD_PRELOAD")}
    proc = subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    # Drain both streams even after the display budget is exhausted. A verbose
    # successful command is not a timeout. Keep bounded excerpts and exact byte
    # counts; never assert equality against an incomplete stdout capture.
    cap = 12000
    data = {key: bytearray() for key in ("stdout", "stderr", "combined")}
    counts = {"stdout": 0, "stderr": 0, "combined": 0}
    end = time.monotonic() + timeout
    stopped = limited = False
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
            sel.register(proc.stderr, selectors.EVENT_READ, "stderr")
            while sel.get_map() or proc.poll() is None:
                if cancelled():
                    stopped = True
                    break
                if time.monotonic() >= end:
                    limited = True
                    break
                for key, _ in sel.select(.08):
                    buf = os.read(key.fileobj.fileno(), 4096)
                    if not buf:
                        sel.unregister(key.fileobj)
                        continue
                    for stream in (key.data, "combined"):
                        counts[stream] += len(buf)
                        data[stream].extend(buf[:max(0, cap-len(data[stream]))])
    finally:
        if stopped or limited or proc.poll() is None:
            try: os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError: pass
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()
    status = "cancelled" if stopped else "limited" if limited else "completed" if proc.returncode == 0 else "failed"
    return {"kind":"host","status":status,"returncode":proc.returncode,
            "stdout":data["stdout"].decode("utf-8","replace"),
            "stderr":data["stderr"].decode("utf-8","replace"),
            "output":data["combined"].decode("utf-8","replace"),
            "stdout_bytes":counts["stdout"],"stderr_bytes":counts["stderr"],
            "stdout_complete":not (stopped or limited or counts["stdout"]>cap),
            "output_incomplete":stopped or limited or counts["combined"]>cap,
            "execution_started":True,
            "execution_state":"cancelled" if stopped else "timed_out" if limited else "exited",
            "verification_state":"not_requested",
            "limited":limited,"cancelled":stopped,"verified":status=="completed"}


def owner_script(command, *, local_owner=False, cancelled=lambda:False, cwd=None, timeout=30):
    from . import access
    argv = script_argv(command)
    selected, _identity = resolve_cwd(cwd)
    if not local_owner or access.mode() != "system":
        return request_script(command, cwd=selected)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 300:
        raise ValueError("Host timeout must be between 0 and 300 seconds")
    return run_host(argv, selected, timeout=timeout, cancelled=cancelled)


def decide(item, approve):
    """Consume the exact item displayed in the local TUI, once."""
    ident = item["id"]
    with locked() as base:
        current = read_pending(base, ident)
        if current != item:
            raise ValueError("Proposal changed. Review the new proposal.")
        if approve and current.get("admin_review"):
            raise ValueError("Administrative approval requires your own interactive terminal; use starlight desktop approve "+ident)
        (base / (ident + ".json")).unlink()
    if not approve:
        return store_receipt(ident, "cancelled")
    # An approval is an execution request, not a success receipt. If the UI
    # disappears while running, status remains uncertain/running, never done.
    store_receipt(ident, "running")
    try:
        result = run_host(current["argv"], current["cwd"])
    except Exception:
        store_receipt(ident, "interrupted_or_failed")
        raise
    return store_receipt(ident, result["status"], result["returncode"])


def _receipt_path(base,ident):
    if not ID_RE.fullmatch(ident):raise ValueError("Invalid approval identifier")
    directory=base/"receipts"
    directory.mkdir(mode=0o700,exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid!=os.getuid() or directory.stat().st_mode&0o077:
        raise ValueError("Unsafe receipt directory")
    return directory/(ident+".json")

def store_receipt(ident,status,returncode=None):
    with locked() as base:
        p=_receipt_path(base,ident)
        data={"id":ident,"status":status,"returncode":returncode,"finished_at":time.time()}
        fd,tmp=tempfile.mkstemp(prefix=".receipt-",dir=p.parent)
        try:
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                json.dump(data,f);f.flush();os.fsync(f.fileno())
            os.replace(tmp,p)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        for old in p.parent.glob("*.json"):
            try:
                if old.stat().st_mtime<time.time()-86400:old.unlink()
            except OSError:pass
        return data

def result_status(ident):
    with locked() as base:
        p=_receipt_path(base,ident)
        try:
            fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd) as f:data=json.load(f)
            if data.get("id")!=ident or time.time()-data["finished_at"]>86400:
                return {"error":"Receipt expired or invalid"}
            return data
        except FileNotFoundError:
            try:item=read_pending(base,ident)
            except (OSError,ValueError,KeyError,TypeError):return {"error":"No matching pending command or recent execution receipt"}
            result={"id":ident,"status":"awaiting_approval"}
            if item.get("admin_review"):result["admin_review"]=True
            return result

def render(result):
    if result.get("kind")=="approval":
        if result.get("admin_review"):
            return (f"Administrative request prepared, not executed: {result['command']}. "
                    f"In your own terminal run starlight desktop approve {result['id']}, "
                    "review the exact command and authenticate using normal sudo. This expires in ten minutes.")
        if result.get("shell_review"):
            return (f"I prepared a host shell script, not executed. Press F9 and choose Review, or use starlight desktop approve {result['id']}. It expires in ten minutes. It will run only after your confirmation, as your normal Linux user.")
        return (f"Command proposed, not executed: {result['command']}. "
                f"Press F9 and choose Review, or use starlight desktop approve {result['id']}. It expires in ten minutes.")
    code=result.get("returncode")
    output=result.get("stdout","").strip()
    err=result.get("stderr","").strip()
    if code!=0:
        return f"The command exited with code {code}. {err or output or 'No output.'}"
    return f"Command completed successfully. {output or 'No output.'}"

def cli(argv=None):
    if argv and argv[0] == "perform":
        if len(argv) != 3:
            return 2
        sys.path.insert(0, str(ROOT / "engines/voice"))
        from brain import universal
        try:
            if argv[1] not in universal.DESKTOP_ACTIONS:
                raise ValueError("This is not a native desktop action")
            universal.reset_meta()
            result = universal.execute(argv[1], json.loads(argv[2]), None, "moonlight", approved=True)
            print(json.dumps(result, ensure_ascii=False))
            return int("error" in result)
        except (OSError, ValueError, RuntimeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    p=argparse.ArgumentParser(prog="starlight desktop",description="Review local assistant command proposals")
    sub=p.add_subparsers(dest="action",required=True)
    sub.add_parser("pending")
    access = sub.add_parser("access", help="Choose a permission mode for desktop tools")
    access.add_argument("mode", choices=("status", "ask", "conversation", "full", "system"))
    observe = sub.add_parser("observe", help="Control live window metadata collection")
    observe.add_argument("mode", choices=("on", "off", "status"))
    for action in ("approve","cancel","status"):
        sub.add_parser(action).add_argument("id")
    a=p.parse_args(argv)
    try:
        if a.action == "access":
            from .access import MODES, mode, set_mode
            if a.mode != "status":
                set_mode(a.mode)
            print(MODES[mode()])
            return 0
        if a.action == "observe":
            from .observer import enabled_path, set_enabled
            if a.mode != "status":
                set_enabled(a.mode == "on")
            print("Desktop observation " + ("enabled" if enabled_path().is_file() else "off"))
            return 0
        if a.action=="pending":
            items=pending()
            for item in items:
                print(item["id"],repr(item["command"]),"in",item["cwd"])
            if not items: print("No pending commands.")
            return 0
        if a.action=="status":
            print(json.dumps(result_status(a.id),indent=2))
            return 0
        if a.action=="cancel":
            with locked() as base:
                read_pending(base,a.id)
                (base/(a.id+".json")).unlink()
            store_receipt(a.id,"cancelled")
            print("Cancelled.")
            return 0
        # No pipe, API, or model tool can confirm. Read the actual user's TTY.
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            print("Approval requires an interactive terminal.",file=sys.stderr)
            return 2
        with locked() as base:
            item=read_pending(base,a.id)
        admin=bool(item.get("admin_review"))
        if admin and not _can_use_admin_tty():
            print("Open your own ordinary desktop terminal, outside the assistant's guarded shell, to review administrative requests.",file=sys.stderr)
            return 2
        print("Review exact command arguments:",ascii(item["argv"]))
        if item.get("shell_review"):
            print("Full shell script (not executed yet):")
            print(item["command"])
            print("Host scripts are not sandboxed. They can change your files and use the network.")
            print("Automatic privilege elevation is disabled with no_new_privs.")
        print("Working directory:",item["cwd"])
        if admin:
            print("ADMINISTRATIVE ACTION: normal sudo policy/authentication applies. This can change system services or packages.")
        else:
            print("Runs with YOUR ordinary Linux user permissions. It may change files or contact networks.")
        confirm=("ADMIN " if admin else "RUN ")+a.id
        if input(f"Type {confirm} to execute: ").strip()!=confirm:
            print("Not approved.");return 1
        with locked() as base:
            current=read_pending(base,a.id)
            if current!=item:raise ValueError("Proposal changed; review again")
            (base/(a.id+".json")).unlink()
        # Exactly the reviewed command/script, run only in the human's terminal.
        # Sudo inherits the human terminal; the engine never receives a password.
        # Record the real exit status, not the output or private file contents.
        store_receipt(a.id,"running")
        try:
            rc=subprocess.run(item["argv"],cwd=item["cwd"],check=False).returncode
        except (OSError,KeyboardInterrupt):
            store_receipt(a.id,"interrupted_or_failed")
            raise
        store_receipt(a.id,"completed" if rc==0 else "failed",rc)
        return rc
    except (OSError,ValueError,RuntimeError,EOFError,KeyboardInterrupt) as e:
        print(f"Desktop: {e}",file=sys.stderr);return 2
