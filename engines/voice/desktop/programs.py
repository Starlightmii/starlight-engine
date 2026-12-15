"""Owner-authorized commands and interactive programs on the actual desktop."""
from __future__ import annotations

from pathlib import Path
import secrets
import shlex
import shutil
import subprocess
import tempfile
import threading
import time

from . import access, applications, terminal

WINDOW_WAIT_SECONDS = 30.0
STDERR_LIMIT = 8192
STARTUP_GRACE_SECONDS = 1.0

# Preserve the original exact guarded argv as a nested command. The
# observer's descriptor is opened before launch and remains valid if
# the private temporary pathname is removed after observation.
_CHILD_OBSERVER = (
    'exec 9>"$1" || exit 125; shift; '
    'printf "started\n" >&9; '
    '"$@" 9>&-; rc=$?; printf "exit %s\n" "$rc" >&9; exit "$rc"'
)

def _observe_child(path):
    try:
        lines=path.read_text(encoding="ascii",errors="replace")[:128].splitlines()
    except OSError:
        return "unknown",None
    if not lines or lines[0]!="started":return "unknown",None
    if len(lines)>1 and lines[1].startswith("exit "):
        try:return "exited",int(lines[1][5:])
        except ValueError:return "unknown",None
    return "started",None


class _StderrTail:
    """Drain launcher stderr without blocking it or retaining unlimited output."""
    def __init__(self, stream):
        self.stream = stream
        self._buffer = bytearray()
        self._lock = threading.Lock()
        self._done = threading.Event()
        self.truncated = False
        if stream is None:
            self._done.set()
        else:
            threading.Thread(target=self._drain, daemon=True,
                             name="starlight-terminal-stderr").start()

    def _drain(self):
        try:
            read = getattr(self.stream, "read1", self.stream.read)
            while True:
                chunk = read(1024)
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", errors="replace")
                with self._lock:
                    self._buffer.extend(chunk)
                    if len(self._buffer) > STDERR_LIMIT:
                        del self._buffer[:-STDERR_LIMIT]
                        self.truncated = True
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.stream.close()
            finally:
                self._done.set()

    def snapshot(self, wait=0.0):
        self._done.wait(wait)
        with self._lock:
            output = bytes(self._buffer).decode("utf-8", errors="replace")
            return {"stderr": "".join(c for c in output
                                     if c in "\n\t" or ord(c) >= 32),
                    "stderr_truncated": self.truncated}



def working_directory(value=".", *, default=None):
    from brain import workspace
    if not isinstance(value, str) or not value or len(value) > 1000 or "\x00" in value:
        raise ValueError("Provide an existing working directory")
    base = Path(default) if default else workspace.root()
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    path = path.resolve(strict=True)
    if not path.is_dir():
        raise ValueError("The working directory is not a directory")
    return path


def shell(command, *, cwd=".", owner=False, cancelled=lambda: False):
    """Full mode uses the real host; the caller supplies owner identity."""
    if not owner:
        return {"error": "A current owner request is required", "environment": "host"}
    directory = working_directory(cwd)
    result = terminal.owner_script(command, local_owner=owner, cwd=directory,
                                   cancelled=cancelled)
    result = {**result, "environment": "host", "cwd": str(directory)}
    if "stdout" in result:
        result.setdefault("output", result["stdout"])
    if result.get("limited"):
        result["error"] = ("The short command reached its time limit and was stopped. "
                           "Use open_terminal for a visible window or process for a long-running command.")
    return result


def launch(command, *, cwd=".", title="Starlight Terminal", owner=False,
           cancelled=lambda: False):
    """Open the requested command in a real Kitty window, with observed evidence.

    An opened window is evidence of launch, not proof that the command's
    application-level task succeeded or that an interactive process has exited.
    """
    if not owner:
        return {"error": "A current owner request is required"}
    terminal.script_argv(command)
    directory = working_directory(cwd)
    if not isinstance(title, str) or not title.strip() or len(title) > 100:
        raise ValueError("Use a short terminal title")
    if any(ord(c) < 32 or ord(c) == 127 for c in title):
        raise ValueError("Control characters are not allowed in the terminal title")
    executable = shutil.which("kitty")
    if not executable:
        return {"error": "Kitty is not installed; no terminal was opened"}
    tag = "starlight-program-" + secrets.token_hex(6)
    argv = [executable, "--class", tag, "--title", title, "--hold",
            *terminal.script_argv(command)]
    if cancelled():
        return {"status": "cancelled", "cancelled": True}
    if access.mode() != "system":
        # The exact command, working directory and terminal invocation are
        # displayed by the same owner approval UI as other host commands.
        return terminal.request_script(shlex.join(argv) + " </dev/null >/dev/null 2>&1 &",
                                       cwd=directory)
    env = applications._env()
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return {"status": "error", "stage": "preflight",
                "error_code": "desktop_session_unavailable",
                "error": "No current graphical desktop session is available for the terminal.",
                "environment": "host", "cwd": str(directory), "terminal": "kitty",
                "launched": False, "execution_started": False,
                "window_verified": False, "verified": False}
    with tempfile.TemporaryDirectory(prefix="starlight-terminal-startup-") as receipt_dir:
        status_path=Path(receipt_dir)/"child-status"
        guarded=terminal.script_argv(command)
        observed_argv=[*argv[:-len(guarded)], *terminal.script_argv(_CHILD_OBSERVER),
                       "starlight-child-observer",str(status_path),*guarded]
        return _launch_observed(observed_argv,directory,env,tag,title,status_path,cancelled)


def _launch_observed(argv,directory,env,tag,title,status_path,cancelled):
    try:
        proc = subprocess.Popen(argv, cwd=directory, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        return {"status": "error", "stage": "spawn",
                "error_code": "terminal_spawn_failed", "error_type": type(exc).__name__,
                "error": "The terminal process could not be started: " + str(exc)[:300],
                "environment": "host", "cwd": str(directory), "terminal": "kitty",
                "launched": False, "execution_started": False,
                "window_verified": False, "verified": False}
    errors = _StderrTail(getattr(proc, "stderr", None))
    threading.Thread(target=proc.wait, daemon=True, name="starlight-terminal-reaper").start()
    receipt = {"environment": "host", "cwd": str(directory), "pid": proc.pid,
               "terminal": "kitty", "window_class": tag, "title": title,
               "launched": True, "execution_started": True, "retry_original": False,
               "command_finished": False}
    deadline = time.monotonic() + WINDOW_WAIT_SECONDS
    started_at = None
    while time.monotonic() < deadline:
        if cancelled():
            if proc.poll() is None:
                proc.terminate()
            return {**receipt, "status": "cancelled", "cancelled": True}
        windows = applications._windows()
        # Compositor IPC may be temporarily unavailable during a busy desktop
        # launch. Keep observing the unique class without launching a duplicate.
        window = next((row for row in windows or [] if isinstance(row, dict)
                       and row.get("mapped") and row.get("class") == tag), None)
        child_state, child_code = _observe_child(status_path)
        if child_state == "started" and started_at is None:
            started_at=time.monotonic()
        observed_window={"window_verified":window is not None}
        if window is not None:
            observed_window["window_address"]=window.get("address","")
        if child_state=="exited" and child_code!=0:
            return {**receipt,**observed_window,"status":"failed","verified":False,
                    "child_state":"exited","command_finished":True,"returncode":child_code,
                    "stage":"startup","error_code":"child_command_failed",
                    "error":f"The command inside the terminal exited with code {child_code}. The application did not start successfully. Check the exact source and its runtime dependencies."}
        if window is not None and (child_state=="exited" or
                (started_at is not None and time.monotonic()-started_at>=STARTUP_GRACE_SECONDS)):
            return {**receipt, **observed_window, "status": "opened", "verified": True,
                    "child_state":child_state,
                    "command_finished":child_state=="exited",
                    **({"returncode":child_code} if child_state=="exited" else {}),
                    "message": "The terminal and its child command were observed. "
                               "Continued startup or a successful exit is not proof of application-level behavior."}
        returncode = proc.poll()
        if returncode is not None and returncode != 0:
            diagnostic = errors.snapshot(wait=.2)
            detail = diagnostic["stderr"].strip()
            message = "The terminal exited before its window could be verified"
            if detail:
                message += ": " + detail[-600:]
            return {**receipt, **diagnostic, "status": "failed", "stage": "startup",
                    "returncode": returncode, "error_code": "terminal_startup_failed",
                    "window_verified": False, "verified": False, "error": message}
        # An exit code of zero can be a GUI handoff. Continue observing this
        # exact launch; never spawn a second terminal to compensate.
        time.sleep(.1)
    return {**receipt, **errors.snapshot(), "status": "launch_unconfirmed",
            "child_state":_observe_child(status_path)[0],
            "returncode": proc.poll(), "window_verified": False,
            "verified": False, "message": "The terminal launch was requested, but its window "
                                          "could not be verified. Do not launch a duplicate."}
