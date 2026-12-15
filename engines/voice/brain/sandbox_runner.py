"""Bounded process execution for explicitly selected, read-only project copies."""
from __future__ import annotations
import os,selectors,signal,subprocess,tempfile,time
from pathlib import Path,PurePosixPath

MAX_OUTPUT=24000
MAX_TMP=64*1024*1024

def startup_error(result):
    """Classify launcher diagnostics without publishing paths or raw stderr."""
    if result.get("cancelled") or result.get("limited") or not result.get("returncode"):
        return None
    diagnostic = result.get("stderr", "")
    if diagnostic.startswith("bwrap:"):
        if "Operation not permitted" in diagnostic.split("\n", 1)[0]:
            return "Bubblewrap sandbox startup denied by the local environment"
        return "Bubblewrap sandbox failed to start"
    if diagnostic.startswith("prlimit:"):
        return "Sandbox resource limits could not be established"
    return None

def probe():
    """Check the actual isolated Python launch in an empty directory."""
    try:
        with tempfile.TemporaryDirectory(prefix="starlight-sandbox-probe-") as work:
            result = run(work, ["/usr/bin/python3", "-I", "-B", "-S", "-c",
                                "print('STARLIGHT_SANDBOX_READY')"], timeout=5)
    except (ValueError, OSError, subprocess.SubprocessError):
        return "Project sandbox launcher unavailable"
    if (result["returncode"] == 0 and not result["cancelled"] and not result["limited"]
            and result["stdout"].strip() == "STARLIGHT_SANDBOX_READY"):
        return None
    return startup_error(result) or "Isolated Python readiness check failed"

def argv(work,command,*,cwd=".",timeout=25):
    if not Path("/usr/bin/bwrap").is_file() or not Path("/usr/bin/prlimit").is_file():
        raise ValueError("Bubblewrap and prlimit required; no unsandboxed fallback")
    if not isinstance(command,(tuple,list)) or not command or any(not isinstance(x,str) or "\0" in x for x in command):
        raise ValueError("Invalid sandbox argument vector")
    relative=PurePosixPath(cwd)
    if relative.is_absolute() or ".." in relative.parts:raise ValueError("Invalid sandbox cwd")
    dest=str(PurePosixPath("/project")/relative)
    return ["/usr/bin/prlimit","--as=1073741824","--cpu="+str(min(25,max(1,timeout))),
            "--fsize=8388608","--nofile=128","--core=0","--",
            "/usr/bin/bwrap","--unshare-all","--unshare-user","--disable-userns","--die-with-parent",
            "--new-session","--cap-drop","ALL","--clearenv","--ro-bind","/usr","/usr",
            "--symlink","usr/bin","/bin","--symlink","usr/lib","/lib","--symlink","usr/lib","/lib64",
            "--dev","/dev","--proc","/proc","--size",str(MAX_TMP),"--tmpfs","/tmp",
            "--ro-bind",str(work),"/project","--chdir",dest,
            "--setenv","PATH","/usr/bin:/bin","--setenv","HOME","/tmp","--setenv","LANG","C.UTF-8",
            "--setenv","TMPDIR","/tmp","--setenv","PYTHONDONTWRITEBYTECODE","1","--",*command]

def kill(proc):
    try:os.killpg(proc.pid,signal.SIGKILL)
    except ProcessLookupError:pass

def run(work,command,*,cwd=".",timeout=25,cancelled=lambda:False,on_output=None):
    if type(timeout) is not int or not 1<=timeout<=120:raise ValueError("Invalid timeout")
    if cancelled():return {"returncode":None,"stdout":"","stderr":"","limited":False,"cancelled":True,
                           "timed_out":False,"duration_ms":0,"sandbox":"selected-copy-read-only, no network"}
    process=argv(work,command,cwd=cwd,timeout=timeout)
    if cancelled():return {"returncode":None,"stdout":"","stderr":"","limited":False,"cancelled":True,
                           "timed_out":False,"duration_ms":0,"sandbox":"selected-copy-read-only, no network"}
    proc=subprocess.Popen(process,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          start_new_session=True,env={"PATH":"/usr/bin:/bin"})
    buffers={"stdout":bytearray(),"stderr":bytearray()}
    limited=False;stopped=False;timed_out=False;start=time.monotonic()
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout,selectors.EVENT_READ,"stdout")
            sel.register(proc.stderr,selectors.EVENT_READ,"stderr")
            while sel.get_map() or proc.poll() is None:
                if cancelled():stopped=True;break
                if time.monotonic()-start>=timeout:limited=True;timed_out=True;break
                for key,_ in sel.select(.05):
                    chunk=os.read(key.fileobj.fileno(),4096)
                    if not chunk:sel.unregister(key.fileobj);continue
                    remaining=MAX_OUTPUT-sum(map(len,buffers.values()))
                    if len(chunk)>remaining:
                        buffers[key.data].extend(chunk[:remaining]);limited=True;break
                    buffers[key.data].extend(chunk)
                    if on_output:on_output(key.data,chunk)
                if limited:break
        if limited or stopped:kill(proc)
        proc.wait(timeout=3)
    finally:
        if proc.poll() is None:
            kill(proc);proc.wait()
        proc.stdout.close();proc.stderr.close()
    return {**{k:bytes(v).decode("utf-8","replace") for k,v in buffers.items()},"returncode":proc.returncode,
            "limited":limited,"cancelled":stopped,"timed_out":timed_out,"duration_ms":round((time.monotonic()-start)*1000),
            "sandbox":"selected-copy-read-only, no network"}
