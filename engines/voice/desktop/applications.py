"""Installed graphical applications, separate from the isolated agent shell.

The LLM supplies an application name or desktop ID, not executable arguments.
Resolve only trusted system-installed desktop entries. Launch them using Gio
in a separate user scope, and report compositor evidence where available.
"""
from __future__ import annotations
import configparser
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import threading
import time
import uuid

from . import session_environment

APP_DIR = Path("/usr/share/applications")
_LOCK = threading.RLock()
_SESSION_ENV = session_environment.SESSION_KEYS

def _env():
    # Current desktop data without model credentials or arbitrary service variables.
    return session_environment.environment()

def _norm(value):
    return " ".join(re.findall(r"[^\W_]+",value.casefold()))

@dataclass(frozen=True)
class App:
    desktop_id:str
    name:str
    generic:str
    path:Path
    classes:tuple[str,...]
    aliases:tuple[str,...]

    def public(self):
        return {"id":self.desktop_id,"name":self.name,"category":self.generic}

def _trusted(path):
    # Reject writable or redirected desktop entries. Only root-owned system
    # entries can be launched automatically; user-created scripts are not apps.
    try:
        if path.is_symlink() or path.resolve().parent!=APP_DIR.resolve():
            return False
        for p in (path,APP_DIR,*APP_DIR.parents):
            # The mount root can have a remapped UID in a host namespace.
            # Trust the root-owned, non-writable /usr directory chain.
            if p==Path("/"):continue
            st=p.stat()
            if st.st_uid!=0 or st.st_mode&0o022:return False
        return path.is_file() and path.stat().st_size<=128*1024
    except OSError:return False

def installed():
    apps=[]
    desktops=set(_env().get("XDG_CURRENT_DESKTOP","").split(":"))
    for p in sorted(APP_DIR.glob("*.desktop")):
        if not _trusted(p):continue
        try:
            ini=configparser.ConfigParser(interpolation=None,strict=False)
            ini.optionxform=str
            ini.read_string(p.read_text(encoding="utf-8"))
            e=ini["Desktop Entry"]
            if e.get("Type")!="Application" or any(e.get(k,"false").lower()=="true" for k in ("Hidden","NoDisplay","Terminal")):
                continue
            only=set(e.get("OnlyShowIn","").strip(";").split(";"))-{""}
            excluded=set(e.get("NotShowIn","").strip(";").split(";"))-{""}
            if only and not (only&desktops) or excluded&desktops:continue
            name=e.get("Name","").strip()
            argv=shlex.split(e.get("Exec",""))
            if not name or not argv:continue
            exe=Path(argv[0]).name
            check=e.get("TryExec") or argv[0]
            if not shutil.which(check,path="/usr/bin:/bin"):continue
            cls=tuple(dict.fromkeys(v.casefold() for v in (
                p.stem,exe,e.get("StartupWMClass","")) if v and v not in ("env","sh","bash","python","python3","flatpak")))
            aliases=tuple(dict.fromkeys(v for v in (p.stem,exe,name,e.get("GenericName","")) if v))
            apps.append(App(p.stem,name,e.get("GenericName",""),p,cls,aliases))
        except (OSError,UnicodeError,ValueError,KeyError,configparser.Error):continue
    return apps

def _query(value):
    if not isinstance(value,str) or not value.strip() or len(value)>120 or any(ord(c)<32 for c in value) or "/" in value or "\\" in value:
        raise ValueError("Provide an installed application name or desktop ID, not a path or command")
    return _norm(value.removesuffix(".desktop"))

def _rank(query,apps):
    q=_query(query); ranked=[]
    for suffix in (" application", " app"):
        if q.endswith(suffix):
            q = q.removesuffix(suffix)
            break
    for app in apps:
        primary=[_norm(app.desktop_id),_norm(app.name)]
        aliases=[_norm(a) for a in app.aliases]
        if q in primary:score=100
        elif q in ("chrome", "google chrome") and "chromium" in aliases:score=85
        elif q in aliases:score=90
        elif any(alias == q + "s" for alias in primary + aliases):score=80
        elif any(a.startswith(q+" ") for a in aliases):score=70
        elif any(set(q.split())<=set(a.split()) for a in aliases):score=50
        else:continue
        ranked.append((score,app))
    return sorted(ranked,key=lambda r:(-r[0],r[1].name.casefold()))

def find(query):
    ranked=_rank(query,installed())
    if _query(query) in ("tty clock", "terminal clock", "tui clock") and shutil.which("tty-clock"):
        return {"applications": [{"id": "tty-clock", "name": "Terminal Clock"}],
                "total_matches": 1, "status": "lookup_only"}
    if not ranked:
        return {"applications":[],"total_matches":0,"status":"not_found",
                "error":"No matching system-installed graphical application was found for "+str(query),
                "message":"The desktop lookup worked, but found no matching app. Do not retry this lookup or claim the desktop tools are unavailable."}
    return {"applications":[a.public() for _,a in ranked[:12]],"total_matches":len(ranked),"status":"lookup_only","message":"No application was opened by this lookup. Use launch_app with a matching ID when the user requests opening it."}

def _windows():
    env = _env()
    if not (env.get("HYPRLAND_INSTANCE_SIGNATURE") and Path("/usr/bin/hyprctl").is_file()):
        return None
    try:
        p=subprocess.run(["/usr/bin/hyprctl","-j","clients"],env=env,capture_output=True,text=True,timeout=1.5,check=True)
        rows=json.loads(p.stdout)
        return rows if isinstance(rows,list) else None
    except (OSError,ValueError,subprocess.SubprocessError):return None

def _match(app,windows):
    if windows is None:return []
    return [w for w in windows if isinstance(w,dict) and w.get("mapped") and
            ({str(w.get("class","")).casefold(),str(w.get("initialClass","")).casefold()}&set(app.classes))]

def _dispatch_window(action, address):
    if not re.fullmatch(r"0x[0-9a-fA-F]+", address):
        return False
    prefix = ["/usr/bin/hyprctl", "dispatch"]
    selector = "address:" + address
    legacy, lua = {
        "close": ("closewindow", "hl.dsp.window.close"),
        "focus": ("focuswindow", "hl.dsp.focus"),
    }[action]
    options = {"env": _env(), "capture_output": True, "text": True, "timeout": 1.5}
    result = subprocess.run([*prefix, legacy, selector], **options)
    if result.returncode and "dispatch in lua" in (result.stdout + result.stderr):
        expression = f'{lua}({{ window = "{selector}" }})'
        result = subprocess.run([*prefix, expression], **options)
    return result.returncode == 0 and result.stdout.strip() == "ok"


def _focus(win):
    address=str(win.get("address",""))
    if not re.fullmatch(r"0x[0-9a-fA-F]+",address):return False
    try:
        if not _dispatch_window("focus", address):
            return False
        for _ in range(5):
            active=subprocess.run(["/usr/bin/hyprctl","-j","activewindow"],
                                  env=_env(),capture_output=True,text=True,timeout=1,check=True)
            if json.loads(active.stdout).get("address")==address:return True
            time.sleep(.1)
        return False
    except (OSError,ValueError,subprocess.SubprocessError):return False

def _result(app,status,verified=False,**extra):
    return {"application":app.name,"desktop_id":app.desktop_id,
            "status":status,"window_verified":verified,**extra}

def launch(query):
    if _query(query) in ("tty clock", "terminal clock", "tui clock"):
        from .native import terminal_program
        return terminal_program("tty-clock")
    with _LOCK:
        ranked=_rank(query,installed())
        if not ranked:return {"error":"No matching system-installed graphical application was found for "+str(query),"query":query}
        top=ranked[0][0]
        matches=[a for score,a in ranked if score==top]
        if len(matches)!=1:
            return {"error":"Ambiguous application name; choose an exact desktop ID",
                    "applications":[a.public() for a in matches[:8]]}
        app=matches[0]
        existing=_match(app,_windows())
        if existing:
            focused=_focus(existing[0])
            return _result(app,"already_open",True,focused=focused,
                           pid=existing[0].get("pid"))
        env = _env()
        if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
            return {"error":"No graphical desktop session is available","application":app.name}
        if not _trusted(app.path):
            return {"error":"Application registration changed; refusing launch"}
        if not Path("/usr/bin/gio").is_file() or not Path("/usr/bin/systemd-run").is_file():
            return {"error":"Desktop launch requires gio and systemd-run"}
        # Scope prevents the launched app from dying when the voice loop is
        # restarted. No shell, no model-supplied flags, no files or URLs.
        argv=["/usr/bin/systemd-run","--user","--scope","--quiet",
              "--unit=starlight-app-"+uuid.uuid4().hex[:12],
              "/usr/bin/gio","launch",str(app.path)]
        uncertain=False
        try:
            p=subprocess.run(argv,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,timeout=4)
            if p.returncode:
                return {"error":"Desktop launcher returned nonzero status","application":app.name,
                        "returncode":p.returncode}
        except subprocess.TimeoutExpired:
            uncertain=True  # do not retry: process may already have started
        except OSError:
            return {"error":"Desktop launcher could not start","application":app.name}
        until=time.monotonic()+12.0
        while time.monotonic()<until:
            windows=_windows()
            found=_match(app,windows)
            if found:
                return _result(app,"opened",True,pid=found[0].get("pid"),message="The application window is visible. Launch completed; do not launch it again.")
            if windows is None:break
            time.sleep(.15)
        return _result(app,"launch_unconfirmed" if uncertain else "launch_requested",False,
                       message="The launch was requested, but a visible application window could not be verified. Do not claim it opened.")

def execute(action,application):
    if action=="open":return launch(application)
    if action=="find":return find(application)
    raise ValueError("Unknown desktop application action")


def observe():
    """Snapshot mapped window identities without reading window contents."""
    windows = _windows()
    if windows is None:
        return {"error": "Desktop observation requires an active Hyprland session."}
    mapped = [window for window in windows if isinstance(window, dict) and window.get("mapped")]
    return {
        "windows": [
            {"application": str(window.get("class") or "Unknown")[:100],
             "workspace": (window.get("workspace") or {}).get("id")}
            for window in mapped[:24]
        ],
        "total": len(mapped),
    }


def close(query):
    """Request a normal window close and check whether the window disappeared."""
    with _LOCK:
        ranked = _rank(query, installed())
        if not ranked:
            return {"error": "No matching installed application."}
        matches = [app for score, app in ranked if score == ranked[0][0]]
        if len(matches) != 1:
            return {"error": "Use an exact application ID to resolve the ambiguity.",
                    "applications": [app.public() for app in matches[:8]]}
        windows = _windows()
        if windows is None:
            return {"error": "Desktop close requires an active Hyprland session."}
        app = matches[0]
        targets = _match(app, windows)
        if not targets:
            return {"application": app.name, "status": "already_closed", "closed": True}
        if len(targets) != 1:
            return {"error": f"{app.name} has multiple windows. Close the intended window manually."}
        address = str(targets[0].get("address", ""))
        if not re.fullmatch(r"0x[0-9a-fA-F]+", address):
            return {"error": "The compositor did not supply a valid window address."}
        try:
            if not _dispatch_window("close", address):
                return {"error": "The compositor rejected the close request."}
        except (OSError, subprocess.SubprocessError):
            return {"error": "The compositor did not accept the close request."}
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            windows = _windows()
            if windows is not None and not any(
                isinstance(window, dict) and window.get("address") == address
                for window in windows
            ):
                return {"application": app.name, "status": "closed", "closed": True}
            time.sleep(.1)
        return {"application": app.name, "status": "close_unconfirmed", "closed": False,
                "error": "The window did not close. Check whether the app is asking to save."}
