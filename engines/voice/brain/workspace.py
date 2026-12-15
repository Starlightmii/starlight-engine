"""Pi-style file primitives and a real, isolated Linux shell.

All automatic writes are confined to a dedicated workspace. The shell
never inherits host credentials, home, network, or root privileges.
"""
from __future__ import annotations
import os
import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import selectors
import signal
import subprocess
import tempfile
import threading
import time

MAX_FILE=256*1024
MAX_RESULT=12000
# A primitive lock may be reserved by the accepting turn and released by
# its background worker. Files and commands share one admission boundary.
_LOCK=threading.Lock()
_CANCEL_CHECK=ContextVar("starlight_workspace_cancel", default=None)
ADMISSION_SECONDS=.15

class WorkspaceBusy(ValueError):
    """No workspace operation was dispatched."""

class WorkspaceCancelled(WorkspaceBusy):
    """Admission was cancelled before any side effect."""

_RESERVATION_KEY=object()

class Reservation:
    def __init__(self,key):
        if key is not _RESERVATION_KEY:raise ValueError("Use reserve() to acquire a workspace reservation")
        self._state=threading.Lock()
        self._released=False
        self._claimed=False

    def claim(self):
        with self._state:
            if self._released or self._claimed:
                raise WorkspaceBusy("Workspace reservation is no longer available")
            self._claimed=True

    def release(self):
        with self._state:
            if not self._released:
                self._released=True
                _LOCK.release()

def reserve():
    if _interrupted():
        raise WorkspaceCancelled("Workspace operation was cancelled before dispatch")
    if not _LOCK.acquire(timeout=ADMISSION_SECONDS):
        if _interrupted():
            raise WorkspaceCancelled("Workspace operation was cancelled before dispatch")
        raise WorkspaceBusy("The workspace is busy. Inspect or stop an existing job before another workspace operation.")
    lease=Reservation(_RESERVATION_KEY)
    if _interrupted():
        lease.release()
        raise WorkspaceCancelled("Workspace operation was cancelled before dispatch")
    return lease

@contextmanager
def _guard(reservation=None):
    if reservation is not None:
        reservation.claim()
        yield
        return
    lease=reserve()
    try:
        lease.claim()
        yield
    finally:
        lease.release()

@contextmanager
def interruptible(check):
    """Bind the originating turn's cancellation check to this workspace operation."""
    token=_CANCEL_CHECK.set(check)
    try:yield
    finally:_CANCEL_CHECK.reset(token)

def _interrupted():
    check=_CANCEL_CHECK.get()
    return check is not None and bool(check())

def root():
    x=os.getenv("XDG_DATA_HOME","")
    base=Path(x) if x and Path(x).is_absolute() else Path.home()/".local/share"
    p=base/"starlight"/"agent-workspace"
    p.mkdir(mode=0o700,parents=True,exist_ok=True)
    if p.is_symlink() or p.stat().st_uid!=os.getuid():raise ValueError("Unsafe workspace")
    return p.resolve()

def path(name,*,missing=False):
    if not isinstance(name,str) or not name or len(name)>512 or "\x00" in name:raise ValueError("Invalid workspace path")
    p=Path(name)
    if ".." in p.parts:raise ValueError("Use a path relative to the isolated workspace")
    # The shell sees the exact same directory mounted as /workspace.
    # Accept this virtual alias, never another absolute host path.
    if p.is_absolute():
        try:p=p.relative_to("/workspace")
        except ValueError:raise ValueError("Use a filename relative to the isolated workspace, or /workspace/<filename>") from None
    base=root()
    out=base
    for part in p.parts:
        out=out/part
        if out.is_symlink():raise ValueError("Symlink paths are not allowed")
    if out.resolve()!=base and base not in out.resolve().parents:raise ValueError("Path outside workspace")
    if out.exists() and out.is_file() and out.stat().st_nlink!=1:raise ValueError("Hard-linked files are not allowed")
    if not missing and not out.exists():raise ValueError("Path does not exist")
    return out

def read(name):
    return _read_text(name, MAX_RESULT)

def read_for_verification(name):
    """Read the same bounded workspace file without the model's display cap."""
    return _read_text(name, MAX_FILE)

def _read_text(name, text_limit):
    with _guard():
        p=path(name)
        if not p.is_file() or p.stat().st_size>MAX_FILE:raise ValueError("Only bounded text files can be read")
        with p.open("rb") as f:data=f.read(MAX_FILE+1)
        if len(data)>MAX_FILE:raise ValueError("File exceeds read limit")
        text=data.decode("utf-8")
        return {"path":name,"content":text[:text_limit],"truncated":len(text)>text_limit,
                "verified":True,"sha256":hashlib.sha256(data).hexdigest(),"bytes":len(data)}

def _write(p,text):
    if not isinstance(text,str) or len(text.encode("utf-8"))>MAX_FILE:raise ValueError("File exceeds write limit")
    if p==root() or p.is_dir():raise ValueError("Expected a file path")
    p.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".edit-",dir=p.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:f.write(text);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def write(name,text):
    with _guard():
        p=path(name,missing=True)
        if p.exists():raise ValueError("File already exists; use edit_file for existing files")
        _write(p,text)
        observed=p.read_bytes()
        expected=text.encode("utf-8")
        if observed!=expected:raise RuntimeError("File write read-back did not match")
        return {"path":name,"written":len(observed),"sha256":hashlib.sha256(observed).hexdigest(),"verified":True}

def edit(name,old,new):
    with _guard():
        p=path(name)
        if not p.is_file() or p.stat().st_size>MAX_FILE:raise ValueError("Only bounded text files can be edited")
        text=p.read_text(encoding="utf-8")
        if not old or text.count(old)!=1:raise ValueError("Old text must occur exactly once")
        expected=text.replace(old,new,1)
        _write(p,expected)
        observed=p.read_bytes()
        if observed!=expected.encode("utf-8"):raise RuntimeError("File edit read-back did not match")
        return {"path":name,"edited":True,"bytes":len(observed),"sha256":hashlib.sha256(observed).hexdigest(),"verified":True}

def ls(name="."):
    with _guard():
        p=path(name)
        if not p.is_dir():raise ValueError("Expected a directory")
        import itertools
        entries=[]
        for e in itertools.islice(p.iterdir(),100):
            entries.append(e.name+("/" if e.is_dir() and not e.is_symlink() else ""))
        return {"path":name,"entries":sorted(entries),"limit":100}

def shell(command,timeout=20,*,cwd=".",on_output=None,_reservation=None):
    if not isinstance(command,str) or not command.strip() or len(command)>4000:raise ValueError("Provide a bounded shell command")
    if not Path("/usr/bin/bwrap").is_file():raise RuntimeError("Bubblewrap is required; no unsandboxed fallback")
    try:
        with _guard(_reservation):
            return _shell_locked(command,timeout,cwd,on_output)
    except WorkspaceCancelled:
        return _cancelled_receipt()

def _cancelled_receipt():
    return {"returncode":-signal.SIGKILL,"output":"","limited":False,"cancelled":True,
            "sandbox":"workspace-write, no network","cwd":"/workspace"}

def _shell_locked(command,timeout,cwd,on_output):
    if _interrupted():return _cancelled_receipt()
    base=root()
    workdir=path(cwd)
    if not workdir.is_dir():
        raise ValueError("Terminal cwd must be an existing folder in the isolated workspace")
    sandbox_cwd=str(Path("/workspace")/workdir.relative_to(base))
    argv=["/usr/bin/bwrap","--unshare-all","--die-with-parent","--new-session",
          "--cap-drop","ALL","--clearenv","--ro-bind","/usr","/usr",
          "--symlink","usr/bin","/bin","--symlink","usr/lib","/lib",
          "--symlink","usr/lib","/lib64","--dev","/dev","--proc","/proc",
          "--tmpfs","/tmp","--bind",str(base),"/workspace","--chdir",sandbox_cwd,
          "--setenv","PATH","/usr/bin:/bin","--setenv","HOME","/workspace",
          "--setenv","LANG","C.UTF-8","--","/usr/bin/bash","--noprofile","--norc","-c",command]
    if Path("/usr/bin/prlimit").is_file():
        argv=["/usr/bin/prlimit","--fsize=16777216","--nofile=128","--cpu=20","--as=2147483648","--",*argv]
    proc=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          start_new_session=True,env={"PATH":"/usr/bin:/bin"})
    result=bytearray();deadline=time.monotonic()+min(120 if on_output is not None else 30,max(1,timeout));limited=False
    cancelled=False
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout,selectors.EVENT_READ)
            while True:
                if _interrupted():cancelled=True;break
                left=deadline-time.monotonic()
                if left<=0:limited=True;break
                if not sel.select(min(.25,left)):
                    if proc.poll() is not None:break
                    continue
                chunk=os.read(proc.stdout.fileno(),4096)
                if not chunk:break
                result.extend(chunk)
                if on_output is not None:on_output(chunk)
                if len(result)>MAX_RESULT:limited=True;break
        # The child can close stdout before it exits. Keep watching that
        # tail, too, so an interrupted turn doesn't leak a running task.
        while not cancelled and not limited and proc.poll() is None:
            if _interrupted():cancelled=True;break
            left=deadline-time.monotonic()
            if left<=0:limited=True;break
            try:proc.wait(timeout=min(.10,left))
            except subprocess.TimeoutExpired:pass
        if cancelled or limited:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
        proc.wait(timeout=3)
    finally:
        if proc.poll() is None:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            proc.wait()
        proc.stdout.close()
    return {"returncode":proc.returncode,"output":bytes(result[:MAX_RESULT]).decode("utf-8","replace"),
            "limited":limited,"cancelled":cancelled,"sandbox":"workspace-write, no network","cwd":sandbox_cwd}
