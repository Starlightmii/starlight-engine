"""Owner-controlled permission policy for native and real host tools."""
import json
import os
from pathlib import Path
import shlex
import stat
import sys
import tempfile
import time

# Keep historical records readable without silently expanding their authority.
# The Settings chooser offers only Ask and Full system access.
MODES = {"ask": "Ask every time", "conversation": "Allow this conversation",
         "full": "Full desktop access", "system": "Full system access · all approved"}
CHOICES = ("ask", "system")
SESSION_SECONDS = 1800


def path():
    base = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not base.is_absolute():
        base = Path.home() / ".local/state"
    return base / "starlight/desktop-access.json"


def local_override():
    # Compatibility with the earlier machine-only opt-in. A saved Settings
    # choice replaces the preference revision, retiring this old override.
    return Path(__file__).resolve().parents[3] / "local/host-access.json"


def _system_selected(target):
    try:
        opt = local_override()
        info = opt.lstat()
        if not opt.is_file() or opt.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return False
        st = target.stat()
        return json.loads(opt.read_text()) == {
            "mode": "system", "preference": str(target),
            "inode": st.st_ino, "mtime_ns": st.st_mtime_ns,
        }
    except (OSError, ValueError):
        return False


def _record(target):
    fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 4096):
            raise ValueError("Unsafe approval preference")
        return json.loads(stream.read(4097))


def mode():
    try:
        target = path()
        data = _record(target)
        selected = data.get("mode", "full")
        if selected == "full" and _system_selected(target):
            return "system"
        if selected == "conversation" and float(data.get("expires", 0)) <= time.time():
            return "ask"
        return selected if selected in MODES else "ask"
    except FileNotFoundError:
        return "full"  # Historical native desktop permission, not host authority.
    except (OSError, ValueError, TypeError, AttributeError):
        return "ask"


def status():
    """The effective local preference, read afresh for both UI and execution."""
    selected = mode()
    return {"mode": selected, "label": MODES[selected],
            "full_system": selected == "system",
            "approval_required": selected != "system"}


def set_mode(selected):
    """Persist an explicit local choice atomically; no service restart needed."""
    if selected not in MODES:
        raise ValueError("Unknown desktop access mode")
    target = path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = target.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("Unsafe approval preference directory")
    record = {"mode": selected}
    if selected == "conversation":
        record["expires"] = time.time() + SESSION_SECONDS
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                     dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, target)
            directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def approval(tool, args):
    if mode() != "ask":
        return None
    from .terminal import request_script
    launcher = Path(__file__).resolve().parents[3] / "main.py"
    command = shlex.join([sys.executable, str(launcher), "desktop", "perform",
                          tool, json.dumps(args, ensure_ascii=False)])
    return request_script("exec " + command)
