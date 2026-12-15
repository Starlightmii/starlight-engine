"""Scoped Python project repair: private copy, durable grant and transaction journal."""
from __future__ import annotations
from contextlib import contextmanager
from dataclasses import dataclass,field
import ast,ctypes,difflib,fcntl,fnmatch,hashlib,json,os,re,secrets,selectors,signal,stat,subprocess,tempfile,threading,time
from pathlib import Path,PurePosixPath
from . import capabilities as C,sandbox_runner

MAX_FILE=262144
MAX_FILES=1000
MAX_BYTES=24*1024*1024
MAX_OUTPUT=24000
MAX_TEST_SECONDS=25
SUFFIXES={".py",".txt",".md",".rst",".json",".toml",".ini",".cfg",".yaml",".yml",".js",".ts",".html",".css",".sh",".c",".h",".cpp",".rs",".go"}
NAMES={"Makefile","LICENSE","README","Dockerfile"}
EXCLUDED={"secrets","credentials","private","node_modules","vendor","venv","__pycache__"}
SECRET_NAME=re.compile(r"(?:^|[._-])(?:secret|secrets|credential|credentials|token|tokens|password|passwd|private_key|api_key)(?:[._-]|$)",re.I)
TEST_LINE=re.compile(r"^(test\S* \(.+?\)) \.\.\. (ok|FAIL|ERROR|skipped.*|expected failure|unexpected success)$",re.M)
COUNT=re.compile(r"^Ran (\d+) tests? in [\d.]+s\s*$",re.M)
class Blocked(ValueError):pass
class Conflict(Blocked):pass
class EditRejected(Blocked):
    def __init__(self,message,observation):
        super().__init__(message);self.observation=observation

def enabled():return os.getenv("STARLIGHT_EXPERIMENTAL_PROJECT_AGENT")=="1"
def sha(data):return hashlib.sha256(data).hexdigest()
def json_bytes(obj):return (json.dumps(obj,ensure_ascii=False,indent=2,sort_keys=True)+"\n").encode()
def atomic_json(path,obj):
    fd,tmp=tempfile.mkstemp(prefix=".journal-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(json_bytes(obj));f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        d=os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
        try:os.fsync(d)
        finally:os.close(d)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def parts(name,*,dot=False):
    if not isinstance(name,str) or not name or len(name)>512 or "\x00" in name or "\\" in name:raise Blocked("Invalid relative path")
    if dot and name==".":return ()
    p=PurePosixPath(name)
    if p.is_absolute() or not p.parts or any(x in ("",".","..") for x in name.split("/")) or p.as_posix()!=name:
        raise Blocked("Use a normalized path inside the selected project")
    return p.parts
def eligible(name):
    try:p=parts(name)
    except Blocked:return False
    if any(x.startswith(".") or x.casefold() in EXCLUDED or SECRET_NAME.search(x) for x in p):return False
    return PurePosixPath(name).suffix.lower() in SUFFIXES or p[-1] in NAMES
def oracle(name):
    p=PurePosixPath(name)
    return "tests" in p.parts or p.name.startswith("test_") or p.name.endswith("_test.py")
def editable(name):
    return (name.endswith(".py") and not oracle(name) and eligible(name)
            and PurePosixPath(name).name not in ("unittest.py","sitecustomize.py","usercustomize.py","conftest.py"))

@contextmanager
def dirfd(root,name=None):
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for part in parts(name)[:-1] if name is not None else ():
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd);fd=child
        yield fd
    finally:os.close(fd)
def version(st,data):
    return {"sha256":sha(data),"size":len(data),"mode":stat.S_IMODE(st.st_mode),"dev":st.st_dev,"ino":st.st_ino,"mtime_ns":st.st_mtime_ns}
def read_at(fd,leaf,limit=MAX_FILE):
    f=os.open(leaf,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
    try:
        st=os.fstat(f)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_nlink!=1 or st.st_size>limit or st.st_mode&(stat.S_ISUID|stat.S_ISGID):
            raise Blocked("Only bounded owner-owned regular files are supported")
        with os.fdopen(os.dup(f),"rb") as stream:data=stream.read(limit+1)
        after=os.fstat(f)
        if len(data)>limit or (st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns):
            raise Conflict("File changed during observation")
        return data,version(after,data)
    finally:os.close(f)
def read(root,name,limit=MAX_FILE):
    with dirfd(root,name) as fd:return read_at(fd,parts(name)[-1],limit)
def root_identity(root):
    with dirfd(root) as fd:
        st=os.fstat(fd)
        if st.st_uid!=os.getuid():raise Blocked("Project must belong to the local user")
        return [st.st_dev,st.st_ino]
def git_paths(root):
    git=root/".git"
    if git.is_symlink() or not git.is_dir():raise Blocked("Select a normal Git repository")
    env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent","LANG":"C.UTF-8","GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_OPTIONAL_LOCKS":"0"}
    p=subprocess.run(["/usr/bin/git","-c","core.fsmonitor=false","-C",str(root),"ls-files","-z","--cached","--others","--exclude-standard"],
                     env=env,capture_output=True,timeout=5,check=True)
    if len(p.stdout)>1024*1024:raise Blocked("Project inventory exceeds limit")
    names=sorted(set(x.decode("utf-8") for x in p.stdout.split(b"\0") if x))
    if len(names)>MAX_FILES:raise Blocked("Too many project paths for this milestone")
    return names
def index_version(root):
    try:return read(root,".git/index",8*1024*1024)[1]
    except FileNotFoundError:return None
def private_root():
    x=Path(os.getenv("XDG_STATE_HOME",""))
    if not x.is_absolute():x=Path.home()/".local/state"
    p=x/"starlight"/"project-sessions";p.mkdir(parents=True,mode=0o700,exist_ok=True)
    st=p.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)&0o077:raise Blocked("Project session storage must be private")
    return p

@contextmanager
def file_lock(path):
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)&0o077 or st.st_nlink!=1:
            raise Blocked("Unsafe project session lock")
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise Blocked("Project session or transaction is busy") from None
        yield
    finally:os.close(fd)

def session_area(ident):
    if not enabled() or not isinstance(ident,str) or not re.fullmatch(r"[0-9a-f]{24}",ident):
        raise Blocked("Invalid or disabled checkpoint")
    area=private_root()/ident;st=area.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)&0o077:
        raise Blocked("Unsafe checkpoint")
    return area

def load_state(area,ident):
    state=json.loads(read(area,"manifest.json",4*1024*1024)[0])
    if not isinstance(state,dict) or state.get("id")!=ident:raise Blocked("Invalid checkpoint manifest")
    return state

def status(ident):
    area=session_area(ident)
    with file_lock(area/"session.lock"):
        s=load_state(area,ident)
        tx=s.get("transaction") or {}
        return {"session_id":ident,"root":s["baseline"]["root"],"state":s["state"],
                "revoked":os.path.lexists(area/"revoked"),"first_test":s.get("first_test"),"last_test":s.get("last_test"),
                "files":[{"path":r["path"],"state":r["state"]} for r in tx.get("files",[])]}

def preview(ident):
    """Full local checkpoint diff; does not reopen a grant or touch host files."""
    area=session_area(ident)
    with file_lock(area/"session.lock"):
        state=load_state(area,ident)
        output=[];total=0
        for n,v in state["baseline"]["files"].items():
            before=read(area/"baseline",n)[0]
            if sha(before)!=v["sha256"]:raise Conflict("Original checkpoint changed")
            after=read(area/"work",n)[0]
            if before==after:continue
            diff="".join(difflib.unified_diff(before.decode().splitlines(keepends=True),
                                             after.decode().splitlines(keepends=True),fromfile="a/"+n,tofile="b/"+n))
            total+=len(diff.encode())
            if total>8*1024*1024:raise Blocked("Preview exceeds 8 MiB; inspect individual local checkpoint files")
            output.append(diff)
        return "".join(output)

def list_sessions():
    if not enabled():raise Blocked("Project agent disabled")
    out=[]
    for area in sorted(private_root().iterdir(),key=lambda x:x.name):
        if not re.fullmatch(r"[0-9a-f]{24}",area.name):continue
        if len(out)>=100:break
        try:
            area=session_area(area.name)
            state=load_state(area,area.name)
            out.append({"session_id":area.name,"root":state["baseline"]["root"],
                        "state":state["state"],"revoked":os.path.lexists(area/"revoked")})
        except (OSError,ValueError,KeyError):continue
    return out

def revoke(ident):
    # No lock is needed to request cancellation of a running operation.
    # The durable marker is irreversible for this session ID.
    area=session_area(ident)
    try:fd=os.open(area/"revoked",os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    except FileExistsError:return {"session_id":ident,"revoked":True}
    try:os.fsync(fd)
    finally:os.close(fd)
    with dirfd(area) as d:os.fsync(d)
    return {"session_id":ident,"revoked":True}

@dataclass
class Grant:
    root:Path
    identity:list
    effects:frozenset
    expires:float
    remaining:int=60
    revoked:threading.Event=field(default_factory=threading.Event,repr=False)
    def check(self,effect,target,cancelled=lambda:False):
        if self.revoked.is_set() or cancelled() or time.monotonic()>=self.expires or self.remaining<=0:
            raise Blocked("Project grant cancelled, expired, revoked or exhausted")
        if effect not in self.effects:raise Blocked("Operation outside approved project grant")
        if root_identity(self.root)!=self.identity:raise Conflict("Selected root changed")
        parts(target,dot=True)
        self.remaining-=1

def capture(root,area):
    identity=root_identity(root);index=index_version(root);names=git_paths(root)
    files={};total=0;excluded=0;missing=[]
    for name in names:
        if not eligible(name):excluded+=1;continue
        try:data,v=read(root,name)
        except FileNotFoundError:missing.append(name);continue
        try:data.decode("utf-8")
        except UnicodeError:excluded+=1;continue
        total+=len(data)
        if total>MAX_BYTES:raise Blocked("Snapshot exceeds size budget")
        files[name]=v
        for folder in ("baseline","work"):
            p=area/folder/name;p.parent.mkdir(parents=True,exist_ok=True)
            fd=os.open(p,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,"wb") as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
    # Make the inverse checkpoint durable before permitting host changes.
    for directory,_,_ in os.walk(area,topdown=False):
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(fd)
        finally:os.close(fd)
    if root_identity(root)!=identity or index_version(root)!=index or git_paths(root)!=names:raise Conflict("Project changed during capture")
    for name,v in files.items():
        if read(root,name)[1]!=v:raise Conflict("Project changed during capture")
    if not any(n.startswith("tests/") and n.endswith(".py") for n in files):raise Blocked("An existing Python unittest tests/ directory is required")
    return {"root":str(root),"root_identity":identity,"index":index,"inventory":names,"files":files,"missing":missing,"excluded":excluded,"bytes":total}

def run_tests(work,cancelled):
    command=["/usr/bin/python3","-I","-B","-S","-c",
             "import sys,unittest; sys.path.insert(0,'/project'); "
             "suite=unittest.TestLoader().discover('tests'); "
             "result=unittest.TextTestRunner(verbosity=2).run(suite); "
             "sys.exit(0 if result.wasSuccessful() else 1)"]
    result=sandbox_runner.run(work,command,timeout=MAX_TEST_SECONDS,cancelled=cancelled)
    problem=sandbox_runner.startup_error(result)
    if problem:
        result.update(infrastructure=problem, error=problem)
    matches=TEST_LINE.findall(result["stderr"]);counts=COUNT.findall(result["stderr"]);ids=[name for name,_ in matches]
    valid=not problem and not result["limited"] and not result["cancelled"] and len(counts)==1 and int(counts[0])==len(ids)>0 and len(ids)==len(set(ids))
    failed=[name for name,state in matches if state in ("FAIL","ERROR")]
    passed=valid and result["returncode"]==0 and all(state=="ok" for _,state in matches)
    reproduced=valid and result["returncode"]==1 and bool(failed) and all(state in ("ok","FAIL","ERROR") for _,state in matches)
    return {**result,"test_ids":ids,"test_count":len(ids),"failed_tests":failed,
            "oracle_valid":valid,"passed":passed,"reproduced":reproduced}

def exchange(fd,a,b):
    libc=ctypes.CDLL(None,use_errno=True);fn=getattr(libc,"renameat2",None)
    if fn is None:raise Blocked("Atomic exchange unavailable; host apply unsupported")
    fn.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint];fn.restype=ctypes.c_int
    if fn(fd,os.fsencode(a),fd,os.fsencode(b),2)!=0:raise OSError(ctypes.get_errno(),"Atomic exchange failed")

def replace_checked(root,name,expected,data,*,journal,cancelled=lambda:False):
    leaf=parts(name)[-1]
    with dirfd(root,name) as fd:
        if read_at(fd,leaf)[1]!=expected:raise Conflict("File changed before application")
        if cancelled():raise Blocked("Cancelled before application")
        original=os.open(leaf,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
        try:
            if os.listxattr(original):raise Blocked("Extended file metadata unsupported for host apply")
        finally:os.close(original)
        temp=".starlight-"+secrets.token_hex(10)
        f=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd);preserve=False
        try:
            with os.fdopen(f,"wb") as out:
                out.write(data);out.flush();os.fchmod(out.fileno(),expected["mode"]);os.fsync(out.fileno())
            replacement=read_at(fd,temp)[1]
            os.fsync(fd)
            journal(temp,replacement)
            if cancelled():raise Blocked("Cancelled before file exchange")
            if read_at(fd,leaf)[1]!=expected:raise Conflict("File changed before exchange")
            exchange(fd,temp,leaf);preserve=True
            current,after=read_at(fd,leaf)
            try:displaced=read_at(fd,temp)[1]
            except (OSError,Blocked):displaced=None
            if displaced!=expected or after!=replacement or current!=data:
                if after==replacement and current==data and read_at(fd,leaf)[1]==replacement:
                    exchange(fd,temp,leaf);preserve=False;os.fsync(fd)
                    raise Conflict("Concurrent target change preserved; application reversed")
                raise Conflict("Concurrent edit after exchange; both versions retained for manual recovery")
            os.fsync(fd);os.unlink(temp,dir_fd=fd);preserve=False;os.fsync(fd)
            return after
        finally:
            if not preserve:
                try:os.unlink(temp,dir_fd=fd)
                except FileNotFoundError:pass

class Session:
    def __init__(self,root,effects,*,seconds=600,cancelled=lambda:False):
        if not enabled():raise Blocked("Project agent disabled")
        effects=set(effects)
        if not {"inspect"}<=effects<={"inspect","edit","run","apply","command"}:raise Blocked("Invalid project permissions")
        if "apply" in effects and not {"edit","run"}<=effects:raise Blocked("Apply requires edit and run permission")
        raw=Path(root).expanduser().absolute()
        if raw.is_symlink():raise Blocked("Select a real project directory")
        root=raw.resolve(strict=True)
        if root in (Path("/"),Path.home().resolve()):raise Blocked("Select one Git project, not home or filesystem root")
        self.id=secrets.token_hex(12);self.area=private_root()/self.id
        if root in self.area.parents or self.area in root.parents:raise Blocked("Session storage must be outside project")
        self.area.mkdir(mode=0o700);(self.area/"baseline").mkdir();(self.area/"work").mkdir()
        self.root=root;self.work=self.area/"work";self.lock=threading.RLock();self.external_cancel=cancelled
        self.grant=Grant(root,root_identity(root),frozenset(effects),time.monotonic()+min(900,max(1,seconds)))
        self.baseline=capture(root,self.area)
        self.state={"id":self.id,"state":"ready","baseline":self.baseline,"first_test":None,"last_test":None,"applied":None,
                    "generation":0,"goal":None}
        self.record_grant();self.save()
        with dirfd(self.area.parent) as fd:os.fsync(fd)
    def record_grant(self):
        self.state["grant"]={"issuer_uid":os.getuid(),"effects":sorted(self.grant.effects),
                             "issued_at":time.time(),"expires_at":time.time()+max(0,self.grant.expires-time.monotonic()),"remaining":self.grant.remaining}
    def save(self):atomic_json(self.area/"manifest.json",self.state)
    @classmethod
    def reopen(cls,ident,effects,*,seconds=600,cancelled=lambda:False):
        area=session_area(ident);effects=set(effects)
        if not {"inspect"}<=effects<={"inspect","edit","run","apply","command"} or ("apply" in effects and not {"edit","run"}<=effects):
            raise Blocked("Invalid explicit project permissions")
        with file_lock(area/"session.lock"):
            state=load_state(area,ident)
            if state["state"]!="ready" or os.path.lexists(area/"revoked"):raise Blocked("Session closed, uncertain or revoked")
            s=cls.__new__(cls);s.id=ident;s.area=area;s.work=area/"work";s.state=state
            s.baseline=state["baseline"];s.root=Path(s.baseline["root"]);s.lock=threading.RLock();s.external_cancel=cancelled
            s.grant=Grant(s.root,root_identity(s.root),frozenset(effects),time.monotonic()+min(900,max(1,seconds)))
            if s.grant.identity!=s.baseline["root_identity"]:raise Conflict("Selected root changed")
            s.recheck()
            for n,v in s.baseline["files"].items():
                if sha(read(area/"baseline",n)[0])!=v["sha256"]:raise Conflict("Original checkpoint changed")
                s.current(n)
            s.check_copy()
            state["generation"]=state.get("generation",0)+1
            # A new local grant invalidates older in-memory owners.
            s.record_grant();s.save();return s
    @contextmanager
    def operation(self):
        with self.lock,file_lock(self.area/"session.lock"):
            latest=load_state(self.area,self.id)
            if latest.get("generation",0)!=self.state.get("generation",0):raise Blocked("A newer local grant replaced this session owner")
            # Do not let concurrent objects overwrite a newer checkpoint.
            if latest!=self.state:raise Blocked("Checkpoint changed; reopen explicitly")
            yield
    def cancelled(self):
        return (self.grant.revoked.is_set() or os.path.lexists(self.area/"revoked") or self.external_cancel()
                or time.monotonic()>=self.grant.expires or not enabled())
    def authorize(self,c,target,args):
        if self.state["state"]!="ready":raise Blocked("Project checkpoint is closed or uncertain")
        self.grant.check(c.effect,target,self.cancelled)
        self.state["grant"]["remaining"]=self.grant.remaining;self.save()
    def target(self,a):
        name=a.get("path",".");parts(name,dot=True)
        if name!="." and name not in self.baseline["files"]:raise Blocked("Path not included in approved snapshot")
        return name
    def current(self,name):
        if name not in self.baseline["files"]:raise Blocked("File not included in approved snapshot")
        return read(self.work,name)[0]
    def check_copy(self):
        expected=set(self.baseline["files"])
        found=set()
        for folder,dirs,files in os.walk(self.work,followlinks=False):
            for name in dirs:
                d=Path(folder)/name
                if d.is_symlink() or not d.is_dir():raise Conflict("Unexpected link in private project copy")
            for name in files:
                path=str((Path(folder)/name).relative_to(self.work))
                if path not in expected:raise Conflict("Unexpected file in private project copy")
                found.add(path)
            if len(found)>MAX_FILES:raise Conflict("Private copy exceeds inventory")
        if found!=expected:raise Conflict("Private copy inventory changed")
    def changed(self):
        self.check_copy()
        return [n for n,v in self.baseline["files"].items() if sha(self.current(n))!=v["sha256"]]
    def digest(self):
        self.check_copy()
        return sha(json_bytes({n:sha(self.current(n)) for n in self.baseline["files"]}))
    def tree(self,a):
        return {"files":sorted(self.baseline["files"])[:100],"total":len(self.baseline["files"]),"excluded_count":self.baseline["excluded"],"verified":True}
    def search(self,a):
        query=a["query"];kind=a.get("kind","text")
        if not query.strip():raise Blocked("Empty search")
        found=[]
        for n in self.baseline["files"]:
            if kind=="glob":
                if fnmatch.fnmatchcase(n,query):found.append({"path":n})
            elif kind=="symbol" and n.endswith(".py"):
                try:tree=ast.parse(self.current(n))
                except SyntaxError:continue
                for node in ast.walk(tree):
                    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and node.name==query:found.append({"path":n,"line":node.lineno,"symbol":node.name})
            elif kind=="text":
                for i,line in enumerate(self.current(n).decode().splitlines(),1):
                    if query in line:found.append({"path":n,"line":i,"text":line[:180]})
                    if len(found)>=40:break
            if len(found)>=40:break
        return {"matches":found[:40],"limited_results":len(found)>=40,"verified":True}
    def read_file(self,a):
        n=a["path"];data=self.current(n);lines=data.decode().splitlines(keepends=True)
        start=a.get("start",1);count=a.get("count",60);text="".join(lines[start-1:start-1+count])
        return {"path":n,"start":start,"lines":len(lines),"content":text[:6000],"sha256":sha(data),
                "version":sha(data)[:16],
                "truncated":len(text)>6000 or start-1+count<len(lines),"verified":True}
    def _edit_allowed(self,n):
        if not editable(n):raise Blocked("Only existing non-test Python source edits supported")
        if not self.state["first_test"] or not self.state["first_test"]["reproduced"]:raise Blocked("Reproduce original failure before editing")
    def _edit_observation(self,n,data):
        lines=data.decode().splitlines()
        return {"path":n,"version":sha(data)[:16],"line_count":len(lines),
                "numbered_source":"\n".join(f"{i}: {line}" for i,line in enumerate(lines[:60],1))[:3000]}
    def edit(self,a):
        n=a["path"];self._edit_allowed(n)
        data=self.current(n);text=data.decode();old=a["old"];new=a["new"]
        if not old or old==new or text.count(old)!=1:
            raise EditRejected("Old text must occur exactly once and change. Use current source or a version-checked project_patch.",self._edit_observation(n,data))
        expected=text.replace(old,new,1).encode()
        return self._write_edit(n,data,expected)
    def patch(self,a):
        n=a["path"];self._edit_allowed(n);data=self.current(n);lines=data.decode().splitlines(keepends=True)
        start=a["start_line"];end=a["end_line"]
        if a["version"]!=sha(data)[:16] or not 1<=start<=end<=len(lines) or end-start>=80:
            raise EditRejected("Stale version or invalid line range; read the current source.",self._edit_observation(n,data))
        old="".join(lines[start-1:end]);new=a["new"]
        if new and old.endswith("\n") and not new.endswith("\n"):new+="\n"
        expected=("".join(lines[:start-1])+new+"".join(lines[end:])).encode()
        if expected==data:raise EditRejected("Patch would not change source.",self._edit_observation(n,data))
        return self._write_edit(n,data,expected)
    def _write_edit(self,n,data,expected):
        try:ast.parse(expected,filename=n)
        except SyntaxError as exc:
            raise EditRejected("Proposed Python source has a syntax error at line "+str(exc.lineno),self._edit_observation(n,data)) from None
        if self.current(n)!=data:raise Conflict("Staged file changed before edit")
        if len(expected)>MAX_FILE:raise Blocked("Edit exceeds file limit")
        if self.cancelled():raise Blocked("Cancelled before edit")
        # Invalidate prior passing proof durably before a new edit.
        self.state["last_test"]=None;self.save()
        p=self.work/n;fd,tmp=tempfile.mkstemp(prefix=".edit-",dir=p.parent)
        try:
            with os.fdopen(fd,"wb") as f:f.write(expected);f.flush();os.fsync(f.fileno())
            os.replace(tmp,p)
            with dirfd(p.parent) as fd:os.fsync(fd)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
        observed=self.current(n)
        if observed!=expected:raise RuntimeError("Staged edit read-back failed")
        return {"path":n,"edited":True,"sha256":sha(observed),"verified":True,"bytes":len(observed)}
    def diff(self,a):
        changed=self.changed();lines=[]
        for n in changed:
            before=read(self.area/"baseline",n)[0].decode().splitlines(keepends=True)
            after=self.current(n).decode().splitlines(keepends=True)
            lines.extend(difflib.unified_diff(before,after,fromfile="a/"+n,tofile="b/"+n))
        text="".join(lines)
        return {"changed":changed,"diff":text[:8000],"truncated":len(text)>8000,"verified":True}
    def command_target(self,a):
        name=a.get("cwd",".");p=parts(name,dot=True)
        if p and not any(n.startswith(name+"/") for n in self.baseline["files"]):
            raise Blocked("Command cwd must be an included project folder")
        if p:
            with dirfd(self.work,name+"/.probe"):pass
        return name
    def command(self,a):
        name=self.command_target(a);command=a["command"]
        if not command.strip() or len(command)>4000 or "\\x00" in command:raise Blocked("Provide a bounded sandbox command")
        before=self.digest()
        result=sandbox_runner.run(self.work,["/usr/bin/bash","--noprofile","--norc","-c",command],
                                  cwd=name,timeout=a.get("timeout",20),cancelled=self.cancelled)
        if self.digest()!=before:raise Conflict("Copy changed during sandbox command")
        return {**result,"verified":result["returncode"]==0 and not result["limited"] and not result["cancelled"],
                "cwd":"/project" if name=="." else "/project/"+name,
                "stdout":result["stdout"][:4000],"stderr":result["stderr"][:4000]}
    def build(self,a):
        paths=sorted(n for n in self.baseline["files"] if n.endswith(".py"))
        if not paths:raise Blocked("No Python source to compile")
        before=self.digest()
        # Compile bytes without executing project imports or writing bytecode.
        script="import pathlib,sys; files=sys.argv[1:]; [compile(pathlib.Path(p).read_bytes(),p,'exec') for p in files]; print('COMPILED',len(files))"
        result=sandbox_runner.run(self.work,["/usr/bin/python3","-I","-B","-S","-c",script,*paths],
                                  timeout=25,cancelled=self.cancelled)
        if self.digest()!=before:raise Conflict("Copy changed during build")
        passed=(result["returncode"]==0 and not result["limited"] and not result["cancelled"] and
                result["stdout"].strip()=="COMPILED "+str(len(paths)))
        return {**result,"verified":passed,"compiled_count":len(paths) if passed else 0,"expected_count":len(paths),
                "stdout":result["stdout"][:4000],"stderr":result["stderr"][:4000]}
    def test(self,a):
        if any(oracle(n) for n in self.changed()):raise Conflict("Original oracle changed")
        before=self.digest();result=run_tests(self.work,self.cancelled)
        if self.digest()!=before:raise Conflict("Copy changed during tests")
        receipt={k:v for k,v in result.items() if k not in ("stdout","stderr")};receipt["snapshot_sha256"]=before
        if self.state["first_test"] is None:
            if self.changed():raise Blocked("Cannot establish baseline after editing")
            if receipt["oracle_valid"] and (receipt["reproduced"] or receipt["passed"]):
                self.state["first_test"]=receipt
        self.state["last_test"]=receipt;self.save()
        return {**result,"stdout":result["stdout"][:800],"stderr":result["stderr"][:3500],"verified":result["oracle_valid"]}
    def verified(self):
        first=self.state["first_test"];last=self.state["last_test"];changed=self.changed()
        return bool(first and first["reproduced"] and last and last["passed"] and changed and all(editable(n) for n in changed)
                    and sorted(first["test_ids"])==sorted(last["test_ids"]) and last["snapshot_sha256"]==self.digest())
    def recheck(self):
        if root_identity(self.root)!=self.baseline["root_identity"] or index_version(self.root)!=self.baseline["index"] or git_paths(self.root)!=self.baseline["inventory"]:
            raise Conflict("Project inventory or Git index changed; no host file applied")
        for n,v in self.baseline["files"].items():
            try:current=read(self.root,n)[1]
            except (OSError,Blocked):raise Conflict("Project file changed; no host file applied") from None
            if current!=v:raise Conflict("Project file changed; no host file applied: "+n)
        for n in self.baseline["missing"]:
            try:read(self.root,n)
            except FileNotFoundError:continue
            raise Conflict("Previously missing file now exists")
    def apply(self):
        from . import project_transactions
        with self.operation():return project_transactions.apply(self)
    def remember_goal(self,text):
        with self.operation():
            if self.state.get("goal") is None:
                self.state["goal"]=str(text)[:4000];self.save()
    def summary(self):
        return {"session_id":self.id,"state":self.state["state"],"changed":self.changed(),"repair_verified":self.verified(),
                "first_test":self.state["first_test"],"last_test":self.state["last_test"],"diff":self.diff({})["diff"],"excluded_count":self.baseline["excluded"]}

def undo(ident):
    from . import project_transactions
    area=session_area(ident)
    state=load_state(area,ident)
    if state.get("transaction"):return project_transactions.undo(ident)
    return _legacy_undo(ident)

def _legacy_undo(ident):
    if not enabled() or not isinstance(ident,str) or not re.fullmatch(r"[0-9a-f]{24}",ident):raise Blocked("Invalid or disabled checkpoint")
    area=private_root()/ident;st=area.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)&0o077:raise Blocked("Unsafe checkpoint")
    lock=os.open(area/"undo.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=json.loads(read(area,"manifest.json",4*1024*1024)[0])
        if state["id"]!=ident or state["state"]!="applied":raise Blocked("Not a verified applied checkpoint; no automatic replay")
        root=Path(state["baseline"]["root"]);record=state["applied"];n=record["path"]
        if root_identity(root)!=state["baseline"]["root_identity"] or index_version(root)!=state["baseline"]["index"]:raise Conflict("Root or Git index changed; undo refused")
        before=read(area/"baseline",n)[0]
        if sha(before)!=record["before"]["sha256"]:raise Conflict("Inverse checkpoint invalid")
        def pending(temp,replacement):
            state["state"]="undo_pending";state["undo_temp"]=temp;atomic_json(area/"manifest.json",state)
        after=replace_checked(root,n,record["after"],before,journal=pending)
        state["state"]="undone";state["undo_sha256"]=after["sha256"];atomic_json(area/"manifest.json",state)
        return {"status":"undone","checkpoint_id":ident,"path":n,"verified":True,"sha256":after["sha256"]}
    finally:os.close(lock)

class ProjectRegistry(C.Registry):
    def dispatch(self,name,args,context,authorize):
        with context.operation():return super().dispatch(name,args,context,authorize)

def build_registry():
    def cap(name,desc,props,required,effect,method,resolver="target"):
        schema={"type":"function","function":{"name":name,"description":desc,"parameters":{"type":"object","properties":props,"required":required,"additionalProperties":False}}}
        return C.Capability(name,1,schema,{"type":"object","required":["verified"],"properties":{"verified":{"type":"boolean"}}},effect,
            lambda s,a:getattr(s,resolver)(a),lambda s:enabled() and effect in s.grant.effects,
            lambda s,a:getattr(s,method)(a),lambda s,a,r:type(r.get("verified")) is bool,
            "observe_only" if effect=="inspect" else "never_automatically")
    string=lambda n:{"type":"string","maxLength":n}
    registry=ProjectRegistry()
    registry.load([
        cap("project_tree","List files in the selected private project snapshot.",{},[],"inspect","tree"),
        cap("project_search","Find literal text, glob paths or Python function/class symbols.",
            {"query":string(256),"kind":{"type":"string","enum":["text","glob","symbol"]}},["query"],"inspect","search"),
        cap("project_read","Read a relative project file, optionally paged by line.",
            {"path":string(512),"start":{"type":"integer","minimum":1,"maximum":100000},"count":{"type":"integer","minimum":1,"maximum":80}},["path"],"inspect","read_file"),
        cap("project_test","Run original Python unittest suite in the read-only sandbox. First reproduce failure; after editing rerun the same suite. No arguments.",{},[],"run","test"),
        cap("project_edit","Replace exactly one occurrence of old text in an existing non-test Python source file in the private copy.",
            {"path":string(512),"old":string(12000),"new":string(12000)},["path","old","new"],"edit","edit"),
        cap("project_patch","Recovery edit: replace inclusive numbered lines in existing non-test Python source using the exact version from a recent read or rejected edit. Preserve indentation; no test changes.",
            {"path":string(512),"version":string(16),"start_line":{"type":"integer","minimum":1,"maximum":100000},
             "end_line":{"type":"integer","minimum":1,"maximum":100000},"new":string(12000)},
            ["path","version","start_line","end_line","new"],"edit","patch"),
        cap("project_diff","Show actual staged source diff against the dirty project baseline. No host changes.",{},[],"inspect","diff"),
        cap("project_build","Compile all included Python source without executing it. This checks syntax, not the repair test oracle.",{},[],"command","build"),
        cap("project_command","Run a bounded shell build or diagnostic in the selected read-only project sandbox. Only /tmp is writable; no network. This is NOT the original repair test oracle.",
            {"command":string(4000),"cwd":string(512),"timeout":{"type":"integer","minimum":1,"maximum":30}},["command"],"command","command","command_target")])
    return registry
