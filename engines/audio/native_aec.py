"""Optional process-owned PipeWire WebRTC source/sink route.

Only a ready capture owner publishes the per-user runtime manifest. No
default device changes, persistent server modules, or audio files.
"""
from pathlib import Path
import fcntl
import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
import time

FLAG="STARLIGHT_EXPERIMENTAL_NATIVE_AEC"
PREFIX="starlight.aec."
NAME=re.compile(r"[A-Za-z0-9_.:-]{1,200}\Z")

def enabled():
    return os.getenv(FLAG)=="1"

def binary():
    return Path.home()/".cache/starlight/native-aec/sidecar"

def _directory():
    base=Path(os.getenv("XDG_RUNTIME_DIR",f"/run/user/{os.getuid()}"))
    if not base.is_absolute():raise RuntimeError("Invalid runtime directory")
    info=base.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise RuntimeError("Runtime directory must be private")
    folder=base/"starlight-aec"
    folder.mkdir(mode=0o700,exist_ok=True)
    info=folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise RuntimeError("AEC directory must be private")
    return folder

def _identity(pid):
    if type(pid) is not int or pid<=0:return None
    try:
        p=Path("/proc")/str(pid)
        if p.stat().st_uid!=os.getuid():return None
        fields=(p/"stat").read_text().rsplit(")",1)[1].split()
        if fields[0]=="Z":return None
        return fields[19]
    except (OSError,IndexError,ValueError):return None

def _pactl(*args):
    return subprocess.check_output(["pactl",*args],text=True,timeout=3).strip()

def _defaults():
    return _pactl("get-default-source"),_pactl("get-default-sink")

def _names(kind):
    return {x["name"] for x in json.loads(_pactl("-f","json","list",kind))}

def _valid_name(value):
    return isinstance(value,str) and bool(NAME.fullmatch(value))

def _links():
    graph=json.loads(subprocess.check_output(["pw-dump"],timeout=3))
    names={o["id"]:o.get("info",{}).get("props",{}).get("node.name")
           for o in graph if o.get("type")=="PipeWire:Interface:Node"}
    return {(names.get(o["info"]["output-node-id"]),names.get(o["info"]["input-node-id"]))
            for o in graph if o.get("type")=="PipeWire:Interface:Link"}

def _read_manifest(folder):
    fd=os.open(folder/"route.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
            raise ValueError("Unsafe AEC route manifest")
        raw=f.read(4097)
    if len(raw)>4096:raise ValueError("Oversized AEC route manifest")
    return json.loads(raw)

def playback_target():
    if not enabled():return None
    try:
        row=_read_manifest(_directory())
        token=row["token"]
        if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{16}",token):return None
        prefix=PREFIX+token
        if row.get("sink")!=prefix+".out" or row.get("source")!=prefix+".in":return None
        for field in ("owner","sidecar"):
            identity=_identity(row[field+"_pid"])
            if identity is None or identity!=row.get(field+"_start"):return None
        return row["sink"]
    except (OSError,ValueError,RuntimeError,KeyError,TypeError):return None

class NativeRoute:
    def __init__(self,source,*,master_sink=None):
        if not _valid_name(source) or source.endswith(".monitor"):
            raise ValueError("AEC requires an explicit non-monitor capture source")
        if master_sink is not None and not _valid_name(master_sink):
            raise ValueError("Invalid explicit AEC sink")
        self.master_source=source
        self.master_sink=master_sink
        self.token=secrets.token_hex(8)
        prefix=PREFIX+self.token
        self.source=prefix+".in"
        self.sink=prefix+".out"
        self.capture_node=prefix+".capture"
        self.playback_node=prefix+".playback"
        self.child=None
        self.lockfd=None
        self.folder=None
        self.published=False

    def start(self):
        self.folder=_directory()
        try:
            self.lockfd=os.open(self.folder/"owner.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
            st=os.fstat(self.lockfd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077:
                raise RuntimeError("Unsafe AEC lock")
            fcntl.flock(self.lockfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            defaults=_defaults()
            if self.master_sink is None:self.master_sink=defaults[1]
            if (not _valid_name(self.master_sink) or self.master_sink.startswith(PREFIX)
                    or self.master_source.startswith(PREFIX)
                    or self.master_source not in _names("sources") or self.master_sink not in _names("sinks")):
                raise RuntimeError("AEC master devices unavailable")
            if not binary().is_file():raise RuntimeError("Native AEC sidecar is not built")
            args={"library.name":"aec/libspa-aec-webrtc","audio.rate":48000,
                  "audio.channels":1,"audio.position":["MONO"],"node.latency":"480/48000",
                  "capture.props":{"node.name":self.capture_node,"target.object":self.master_source,
                                   "node.dont-reconnect":True,"node.dont-fallback":True},
                  "source.props":{"node.name":self.source,"node.description":"Starlight AEC input",
                                  "node.virtual":True,"priority.session":0,"priority.driver":0},
                  "sink.props":{"node.name":self.sink,"node.description":"Starlight AEC output",
                                "node.virtual":True,"priority.session":0,"priority.driver":0},
                  "playback.props":{"node.name":self.playback_node,"target.object":self.master_sink,
                                    "node.dont-reconnect":True,"node.dont-fallback":True}}
            self.child=subprocess.Popen([str(binary()),json.dumps(args)],stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                if self.child.poll() is not None:raise RuntimeError("AEC sidecar exited")
                if self.source in _names("sources") and self.sink in _names("sinks"):
                    links=_links()
                    if ((self.master_source,self.capture_node) in links
                            and (self.playback_node,self.master_sink) in links):
                        if _defaults()!=defaults:raise RuntimeError("Unexpected default audio device change")
                        return self
                time.sleep(.1)
            raise RuntimeError("AEC graph did not connect")
        except BaseException:
            self.close()
            raise

    def activate(self):
        if self.child is None or self.child.poll() is not None:
            raise RuntimeError("AEC route is unavailable")
        row={"token":self.token,"source":self.source,"sink":self.sink,
             "owner_pid":os.getpid(),"owner_start":_identity(os.getpid()),
             "sidecar_pid":self.child.pid,"sidecar_start":_identity(self.child.pid)}
        if not row["owner_start"] or not row["sidecar_start"]:raise RuntimeError("AEC owner exited")
        fd,tmp=tempfile.mkstemp(prefix=".route-",dir=self.folder)
        try:
            with os.fdopen(fd,"w") as f:json.dump(row,f)
            os.replace(tmp,self.folder/"route.json")
            self.published=True
        finally:
            if os.path.exists(tmp):os.unlink(tmp)

    def active(self):
        return bool(self.published and self.child and self.child.poll() is None)

    def graph_ready(self):
        """Slow graph observation for the watchdog, never the audio thread."""
        if not self.active():return False
        try:
            if self.source not in _names("sources") or self.sink not in _names("sinks"):
                return False
            links=_links()
            return ((self.master_source,self.capture_node) in links
                    and (self.playback_node,self.master_sink) in links)
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
            return False

    def close(self):
        if self.published and self.folder:
            try:
                if _read_manifest(self.folder).get("token")==self.token:
                    (self.folder/"route.json").unlink(missing_ok=True)
            except (OSError,ValueError,TypeError):pass
        self.published=False
        if self.child is not None:
            if self.child.poll() is None:
                self.child.terminate()
                try:self.child.wait(timeout=2)
                except subprocess.TimeoutExpired:self.child.kill();self.child.wait(timeout=2)
            self.child=None
        if self.lockfd is not None:
            os.close(self.lockfd)
            self.lockfd=None

    def status(self):
        return {"active":self.active(),"source":self.source,"sink":self.sink,
                "master_source":self.master_source,"master_sink":self.master_sink}
