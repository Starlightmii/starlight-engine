"""General commands on the owner's live OS, with observable process lifetimes.

Commands run through the existing terminal policy. Pipes support ordinary
program input; use open_terminal for a visible interactive desktop TTY.
A process receipt is never reconstructed into authority to signal a saved PID.
Completed, private logs retain at most 256 MiB or seven days. Cleanup requires
a completion marker written after reaping and log close; live jobs and unknown
logs from an interrupted service are excluded from that retention bound.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import codecs
import json
import math
import os
import re
import secrets
import selectors
import signal
import stat
import subprocess
import threading
import time
from types import SimpleNamespace
from . import task_runtime
from desktop import access, applications, programs, terminal

_LOCK = threading.RLock()
_JOBS = {}
_MAX_RUNNING = 16
_MAX_RESULT = 12000
_MAX_LOG = 32 * 1024 * 1024
_LOG_RETENTION_BYTES = 256 * 1024 * 1024
_LOG_RETENTION_SECONDS = 7 * 24 * 60 * 60
_ID = re.compile(r"[0-9a-f]{12}")

@dataclass
class Session:
    id: str
    scope: str
    store: object
    proc: object
    cwd: str
    log_path: Path
    timeout: int
    started: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    input_lock: object = field(default_factory=threading.Lock)
    lifecycle_lock: object = field(default_factory=threading.RLock)
    reaped: bool = False
    finished: float | None = None
    persistence_error: bool = False
    dispatch_error: str | None = None
    status: str = "running"
    tail: bytearray = field(default_factory=bytearray)
    total: int = 0
    retained: int = 0
    result: dict = field(default_factory=dict)

def _environment():
    env = applications._env()
    for key in list(env):
        if key in ("BASH_ENV", "ENV", "PYTHONPATH", "LD_PRELOAD", "LD_LIBRARY_PATH") or re.search(
            r"(API_KEY|ACCESS_TOKEN|AUTH_TOKEN|SECRET|PASSWORD)$", key, re.I
        ):
            env.pop(key, None)
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env

def _log_root(create=False):
    root = task_runtime.state_path().parent / "host-processes"
    if create:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
    meta = root.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise PermissionError("Process log directory must be private and owned by the current user")
    return root

def _log_path(ident):
    root = _log_root(create=True)
    return root / (ident + ".log")

def _open_log(ident):
    """Open only a recognized private log, relative to the checked directory."""
    if not _ID.fullmatch(ident):
        raise ValueError("Invalid process log ID")
    root = _log_root()
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    try:
        meta = os.fstat(directory)
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise PermissionError("Process log directory must be private and owned by the current user")
        fd = os.open(ident + ".log", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise PermissionError("Process output must be a private regular file owned by the current user")
        return fd, meta.st_size, root / (ident + ".log")
    except Exception:
        if fd is not None:
            os.close(fd)
        raise
    finally:
        os.close(directory)

def _private_regular(meta):
    return stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and not meta.st_mode & 0o077

def _mark_completed_log(ident):
    """Called only after our process is reaped and its log has been closed."""
    root = _log_root()
    fd, _, _ = _open_log(ident)
    os.close(fd)
    marker = {"version": 1, "job_id": ident, "finished_at": time.time()}
    fd = os.open(root / (ident + ".done.json"),
                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(marker, out)
        out.flush()
        os.fsync(out.fileno())

def _prune_logs():
    # Only completion-marked private files are eligible. In particular, a log
    # left by a crashed collector does not become safe to delete merely by age.
    with _LOCK:
        try:
            root = _log_root()
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return
        try:
            directory_meta = os.fstat(directory)
            if directory_meta.st_uid != os.getuid() or directory_meta.st_mode & 0o077:
                return
            active = {ident for ident, job in _JOBS.items() if not job.done.is_set()}
            candidates = []
            now = time.time()
            for name in os.listdir(directory):
                ident = name[:-4] if name.endswith(".log") else ""
                if not _ID.fullmatch(ident) or ident in active:
                    continue
                log_fd = marker_fd = None
                try:
                    log_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                    log_meta = os.fstat(log_fd)
                    marker_fd = os.open(ident + ".done.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                    marker_meta = os.fstat(marker_fd)
                    if not _private_regular(log_meta) or not _private_regular(marker_meta) or marker_meta.st_size > 4096:
                        continue
                    marker = json.loads(os.read(marker_fd, 4097))
                    finished = marker.get("finished_at")
                    if (marker.get("version") != 1 or marker.get("job_id") != ident
                            or type(finished) not in (int, float) or not math.isfinite(finished)
                            or not 0 < finished <= now + 60):
                        continue
                    candidates.append((finished, ident, log_meta, marker_meta))
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
                finally:
                    for fd in (log_fd, marker_fd):
                        if fd is not None:
                            os.close(fd)
            retained = sum(item[2].st_size for item in candidates)
            for finished, ident, log_meta, marker_meta in sorted(candidates, key=lambda item: item[0]):
                if now - finished <= _LOG_RETENTION_SECONDS and retained <= _LOG_RETENTION_BYTES:
                    continue
                try:
                    current = os.stat(ident + ".log", dir_fd=directory, follow_symlinks=False)
                    proof = os.stat(ident + ".done.json", dir_fd=directory, follow_symlinks=False)
                    if (not _private_regular(current) or not _private_regular(proof)
                            or (current.st_dev, current.st_ino) != (log_meta.st_dev, log_meta.st_ino)
                            or (proof.st_dev, proof.st_ino) != (marker_meta.st_dev, marker_meta.st_ino)):
                        continue
                    os.unlink(ident + ".log", dir_fd=directory)
                    retained -= log_meta.st_size
                    os.unlink(ident + ".done.json", dir_fd=directory)
                except OSError:
                    continue
        finally:
            os.close(directory)

def _purge():
    for ident, j in list(_JOBS.items()):
        if j.done.is_set() and j.finished is not None and time.monotonic() - j.finished > 600:
            _JOBS.pop(ident, None)
    while len(_JOBS) >= 64:
        old = next((i for i, j in _JOBS.items() if j.done.is_set()), None)
        if old is None:
            break
        _JOBS.pop(old, None)
    _prune_logs()

def _lifecycle_state(j):
    """Supervision completion alone is never evidence of an OS process exit."""
    code = j.result.get("returncode")
    if type(code) is not int:
        code = j.proc.returncode
    if type(code) is int:
        return {"returncode": code, "running": False, "process_state": "exited",
                "live_handle": False}
    if j.done.is_set() or j.reaped or j.result.get("live_handle") is False:
        return {"running": None, "process_state": "unknown", "live_handle": False}
    return {"running": True, "process_state": "running", "live_handle": True}


def owned_state(ident, scope):
    """Bounded metadata from an actual in-process handle; no PID inspection."""
    with _LOCK:
        j = _JOBS.get(ident)
        if j is None or j.scope != scope:
            return None
        return {"status": j.status, **_lifecycle_state(j),
                "elapsed_s": round((j.finished if j.finished is not None else time.monotonic()) - j.started, 2)}


def _snapshot(j):
    with _LOCK:
        return {
            "job_id": j.id, "session_id": j.id, "environment": "host",
            "cwd": j.cwd, "pid": j.proc.pid, **j.result,
            "status": j.status, **_lifecycle_state(j),
            "elapsed_s": round((j.finished if j.finished is not None else time.monotonic()) - j.started, 2),
            "output": bytes(j.tail).decode("utf-8", "replace"),
            "output_file": str(j.log_path), "output_bytes": j.total,
            "retained_bytes": j.retained, "output_truncated": j.total > _MAX_RESULT,
            "log_truncated": j.total > j.retained,
            "input_mode": "pipe", "cancellation_scope": "live process group",
        }

def _peek_exit_code(j):
    """Observe our child without releasing the PID that owns its process group."""
    with j.lifecycle_lock:
        if j.reaped or j.proc.returncode is not None:
            return j.proc.returncode
        try:
            exited = os.waitid(os.P_PID, j.proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            j.reaped = True
            raise RuntimeError("Host process was reaped outside its supervisor") from None
        if exited is None:
            return None
        return exited.si_status if exited.si_code == os.CLD_EXITED else -exited.si_status

def _reap(j):
    with j.lifecycle_lock:
        if not j.reaped:
            code = j.proc.wait(timeout=2)
            j.reaped = True
            return code
        return j.proc.returncode

def _signal_live_group(j, sig):
    # The child remains live or waitable until collection and stop escalation
    # finish. Its unreaped PID cannot be reused for an unrelated process group.
    # A persisted receipt never provides this authority.
    with j.lifecycle_lock:
        if j.reaped or j.proc.returncode is not None:
            return False
        try:
            _peek_exit_code(j)
            if os.getpgid(j.proc.pid) != j.proc.pid:
                return False
            os.killpg(j.proc.pid, sig)
            return True
        except (OSError, RuntimeError):
            return False

def _collect(j, log):
    selector = None
    stop_at = None
    escalated = False
    exited_at = None
    reason = None
    incomplete = False
    try:
        selector = selectors.DefaultSelector()
        selector.register(j.proc.stdout, selectors.EVENT_READ)
        while True:
            now = time.monotonic()
            if stop_at is None and (j.cancel.is_set() or (j.timeout and now - j.started >= j.timeout)):
                reason = "cancelled" if j.cancel.is_set() else "timeout"
                stop_at = now
                _signal_live_group(j, signal.SIGTERM)
            if stop_at is not None and not escalated and now - stop_at >= 1.0:
                _signal_live_group(j, signal.SIGKILL)
                escalated = True
            for key, _ in selector.select(0.05):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                keep = chunk[:max(0, _MAX_LOG - j.retained)]
                if keep:
                    log.write(keep)
                    log.flush()
                with _LOCK:
                    j.retained += len(keep)
                    j.total += len(chunk)
                    j.tail.extend(chunk)
                    if len(j.tail) > _MAX_RESULT:
                        del j.tail[:-_MAX_RESULT]
            code = _peek_exit_code(j)
            if code is not None:
                if exited_at is None:
                    exited_at = now
                if stop_at is not None and not escalated:
                    # A child may ignore TERM and may have closed stdout. Keep
                    # the leader waitable until group escalation has completed.
                    continue
                if not selector.get_map():
                    break
                if now - exited_at >= 2:
                    # A detached descendant kept stdout. Do not hang or claim
                    # that all descendants stopped with the original command.
                    incomplete = True
                    break
        result = {"returncode": code, "environment": "host", "cwd": j.cwd,
                  "output_file": str(j.log_path), "pid": j.proc.pid,
                  "output_bytes": j.total, "retained_bytes": j.retained,
                  "log_truncated": j.total > j.retained, "output_incomplete": incomplete}
        if code is not None and code < 0:
            result["signal"] = -code
        if reason == "cancelled":
            result["cancelled"] = True
            status_value = "cancelled"
        elif reason == "timeout":
            result["error"] = "Command deadline reached"
            result["timed_out"] = True
            status_value = "error"
        elif incomplete:
            result["error"] = "Command exited; a descendant still held its output pipe"
            status_value = "error"
        else:
            status_value = "completed" if code == 0 else "error"
    except Exception as exc:
        _signal_live_group(j, signal.SIGKILL)
        result = {"error": str(exc), "environment": "host", "output_file": str(j.log_path)}
        status_value = "error"
    finally:
        try:
            reaped_code = _reap(j)
            if type(reaped_code) is int:
                result["returncode"] = reaped_code
        except (OSError, subprocess.TimeoutExpired) as exc:
            result["cleanup_error"] = str(exc)
            status_value = "error"
        for resource in (selector, log, j.proc.stdout):
            if resource is not None:
                try:
                    resource.close()
                except OSError as exc:
                    result["cleanup_error"] = str(exc)
                    status_value = "error"
        with j.input_lock:
            if j.proc.stdin:
                try:
                    j.proc.stdin.close()
                except OSError as exc:
                    result["cleanup_error"] = str(exc)
                    status_value = "error"
    if j.reaped and log.closed:
        try:
            _mark_completed_log(j.id)
        except OSError as exc:
            result["retention_metadata_error"] = str(exc)
    if j.persistence_error:
        result.update(persistence_error=True, execution_uncertain=True, retry_original=False)
        result.setdefault("error", "Process started but its running receipt could not be saved")
        status_value = "interrupted"
    if j.dispatch_error:
        result.update(execution_uncertain=True, retry_original=False, error=j.dispatch_error)
        status_value = "interrupted"
    try:
        j.store.job_update(j.id, status_value, result)
    except Exception:
        result.update(persistence_error=True, execution_uncertain=True, retry_original=False)
        result.setdefault("error", "Process finished but its final receipt could not be saved")
        status_value = "interrupted"
    with _LOCK:
        j.result = result
        j.status = status_value
        j.finished = time.monotonic()
        j.done.set()
    _prune_logs()

def _failed_dispatch(turn, ident, proc, directory, path, log, j, worker, exc):
    message = "Host process started but supervision failed: " + str(exc)
    if worker is not None and worker.ident is not None and j is not None:
        # The collector already owns these descriptors and the final wait.
        with _LOCK:
            j.dispatch_error = message
            j.cancel.set()
            j.result.update(error=message, execution_uncertain=True, retry_original=False)
        return _snapshot(j)
    if j is not None:
        with j.input_lock:
            with _LOCK:
                j.result["live_handle"] = False
    owned = j or SimpleNamespace(proc=proc, lifecycle_lock=threading.RLock(), reaped=False)
    result = {"job_id": ident, "session_id": ident, "environment": "host", "cwd": directory,
              "pid": proc.pid, "output_file": str(path), "launched": True,
              "error": message, "execution_uncertain": True, "retry_original": False}
    _signal_live_group(owned, signal.SIGKILL)
    try:
        _reap(owned)
    except (OSError, subprocess.TimeoutExpired) as cleanup:
        result["cleanup_error"] = str(cleanup)
    for resource in (proc.stdin, proc.stdout, log):
        if resource is not None:
            try:
                resource.close()
            except OSError as cleanup:
                result["cleanup_error"] = str(cleanup)
    result.update(returncode=proc.returncode, cleanup_complete=owned.reaped,
                  status="interrupted", live_handle=False)
    result.update(task_runtime.archived_process_state(result))
    if owned.reaped and log is not None and log.closed:
        try:
            _mark_completed_log(ident)
        except OSError as cleanup:
            result["retention_metadata_error"] = str(cleanup)
    try:
        turn.store.job_update(ident, "interrupted", result)
    except Exception:
        result["persistence_error"] = True
    if j is not None:
        with _LOCK:
            j.result = result
            j.status = "interrupted"
            j.finished = time.monotonic()
            j.done.set()
    _prune_logs()
    return result

def start(command, cwd=".", timeout=0, wait_ms=1000, cancelled=lambda: False):
    turn = task_runtime.current()
    if not turn or not turn.opened:
        return {"error": "A managed host process requires an authenticated owner task"}
    if access.mode() != "system":
        return {"error": "Host process start requires Full system mode; use host_command for Ask review"}
    if not isinstance(command, str) or not command.strip():
        return {"error": "Provide a shell command"}
    if type(timeout) is not int or not 0 <= timeout <= 86400:
        return {"error": "Timeout must be 0 (no deadline) or 1–86400 seconds"}
    if type(wait_ms) is not int or not 0 <= wait_ms <= 2000:
        return {"error": "wait_ms must be 0–2000"}
    ident = proc = log = j = worker = path = None
    directory = None
    try:
        directory = str(programs.working_directory(cwd))
        argv = terminal.script_argv(command)
        if cancelled():
            return {"cancelled": True, "environment": "host"}
        with _LOCK:
            _purge()
            if sum(not j.done.is_set() for j in _JOBS.values()) >= _MAX_RUNNING:
                return {"error": "Too many running host processes; inspect or stop one"}
            ident = secrets.token_hex(6)
            path = _log_path(ident)
            log = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb")
            turn.store.start_job(turn, ident)
            # Check the live preference at the actual dispatch point.
            if access.mode() != "system" or cancelled():
                turn.store.job_update(ident, "cancelled", {"cancelled": True, "environment": "host"})
                log.close()
                return {"job_id": ident, "cancelled": True, "environment": "host"}
            proc = subprocess.Popen(argv, cwd=directory, env=_environment(),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, start_new_session=True, bufsize=0)
            j = Session(ident, turn.scope, turn.store, proc, directory, path, timeout)
            _JOBS[ident] = j
            os.set_blocking(proc.stdin.fileno(), False)
            try:
                turn.store.job_update(ident, "running", {"environment": "host", "cwd": directory,
                                                      "pid": proc.pid, "output_file": str(path)})
            except Exception:
                # The command may already have acted. Preserve uncertainty even
                # if a later final receipt can be persisted successfully.
                j.cancel.set()
                j.persistence_error = True
                j.result.update(persistence_error=True, execution_uncertain=True, retry_original=False)
            worker = threading.Thread(target=_collect, args=(j, log), name="starlight-host-" + ident, daemon=True)
            worker.start()
        j.done.wait(wait_ms / 1000)
        return _snapshot(j)
    except Exception as exc:
        if proc is not None:
            return _failed_dispatch(turn, ident, proc, directory, path, log, j, worker, exc)
        if log is not None and not log.closed:
            try:
                log.close()
            except OSError:
                pass
        result = {"error": str(exc), "environment": "host", "execution_started": False}
        if ident is not None:
            result["job_id"] = ident
            try:
                turn.store.job_update(ident, "error", result)
            except Exception:
                result["persistence_error"] = True
        return result

def _read_output(j, cursor, limit):
    if type(cursor) is not int or cursor < 0 or type(limit) is not int or not 64 <= limit <= 65536:
        return {"error": "Output requires cursor >= 0 and limit between 64 and 65536 bytes"}
    with _LOCK:
        available, total, done = j.retained, j.total, j.done.is_set()
        base = {"job_id": j.id, "environment": "host", "status": j.status,
                **_lifecycle_state(j)}
    start_at = min(cursor, available)
    try:
        fd, size, path = _open_log(j.id)
        try:
            if path != j.log_path:
                raise PermissionError("Process output path does not match its job ID")
            available = min(available, size)
            start_at = min(start_at, available)
            data = os.pread(fd, min(limit, available - start_at), start_at)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return {**base, "output_expired": True,
                "error": "Retained process output is no longer available"}
    except (OSError, ValueError) as exc:
        return {**base, "error": str(exc)}
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    # Once the cap is reached this retained file will never receive the rest of
    # a split UTF-8 character, even if the process continues to run.
    retained_eof = done or available >= _MAX_LOG or total > available
    text = decoder.decode(data, final=retained_eof and start_at + len(data) >= available)
    pending, _ = decoder.getstate()
    return {**base, "output": text,
            "cursor": start_at + len(data) - len(pending), "retained_bytes": available,
            "output_bytes": total, "log_truncated": total > available,
            "output_file": str(j.log_path)}

def _read_saved_output(saved, ident, cursor, limit):
    # The caller has already fetched this receipt through Store.job(scope,id).
    # Neither the saved PID nor a path supplied in the receipt is authoritative.
    if type(cursor) is not int or cursor < 0 or type(limit) is not int or not 64 <= limit <= 65536:
        return {"error": "Output requires cursor >= 0 and limit between 64 and 65536 bytes"}
    base = {"job_id": ident, "environment": "host",
            **task_runtime.archived_process_state(saved),
            "live_handle": False, "status": saved.get("status", "interrupted")}
    try:
        expected = task_runtime.state_path().parent / "host-processes" / (ident + ".log")
        if saved.get("output_file") != str(expected):
            raise PermissionError("Saved process output path does not match its job ID")
        fd, available, path = _open_log(ident)
        try:
            start_at = min(cursor, available)
            data = os.pread(fd, min(limit, available - start_at), start_at)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return {**base, "output_expired": True, "error": "Retained process output is no longer available"}
    except (OSError, ValueError) as exc:
        return {**base, "error": str(exc)}
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    text = decoder.decode(data, final=start_at + len(data) >= available)
    pending, _ = decoder.getstate()
    recorded = saved.get("output_bytes", available)
    total = max(available, recorded) if type(recorded) is int else available
    return {**base, "output": text, "cursor": start_at + len(data) - len(pending),
            "retained_bytes": available, "output_bytes": total,
            "log_truncated": bool(saved.get("log_truncated")) or total > available,
            "output_file": str(path)}

def control(action, job_id="", chars="", wait_ms=1000, cursor=0, limit=12000):
    turn = task_runtime.current()
    if not turn or not turn.opened:
        return {"error": "Host processes require an authenticated owner"}
    if type(wait_ms) is not int or not 0 <= wait_ms <= 2000:
        return {"error": "wait_ms must be 0–2000"}
    if action == "list":
        with _LOCK:
            live = [_snapshot(j) for j in _JOBS.values() if j.scope == turn.scope]
        known = {j["job_id"] for j in live}
        saved = (turn.store or task_runtime.Store()).jobs(turn.scope, 12)
        for row in saved:
            if row["job_id"] not in known and row.get("environment") == "host":
                live.append({**row, **task_runtime.archived_process_state(row), "live_handle": False})
        return {"jobs": live[-16:], "environment": "host"}
    if not isinstance(job_id, str) or not _ID.fullmatch(job_id):
        return {"error": "Provide the job_id returned by process start or list"}
    with _LOCK:
        j = _JOBS.get(job_id)
    if not j or j.scope != turn.scope:
        if action in ("stop", "input"):
            return {"error": "No owned live handle; a saved PID cannot be controlled"}
        saved = (turn.store or task_runtime.Store()).job(turn.scope, job_id)
        if saved and saved.get("environment") == "host":
            if action == "output":
                return _read_saved_output(saved, job_id, cursor, limit)
            return {**saved, **task_runtime.archived_process_state(saved), "live_handle": False}
        return {"error": "Unknown host job ID"}
    if action == "output":
        return _read_output(j, cursor, limit)
    if action == "stop":
        with j.input_lock:
            with _LOCK:
                if not _lifecycle_state(j)["live_handle"]:
                    return {**_snapshot(j), "error": "No owned live process handle; exit may be unconfirmed"}
            if not j.done.is_set():
                j.cancel.set()
                with _LOCK:
                    j.status = "stopping"
    elif action == "input":
        if not isinstance(chars, str) or len(chars.encode("utf-8")) > 4096:
            return {"error": "Input must be a string of at most 4096 UTF-8 bytes"}
        with j.input_lock:
            with _LOCK:
                if not _lifecycle_state(j)["live_handle"]:
                    return {**_snapshot(j), "error": "No owned live process handle; input was not sent"}
            # No queued writes and no remembered grant. A revoked request is
            # rejected, not retained for a later Ask -> Full transition.
            if access.mode() != "system":
                return {"error": "Process input requires Full system mode"}
            if j.cancel.is_set() or j.done.is_set() or _peek_exit_code(j) is not None:
                return {"error": "Process is no longer accepting input"}
            data = chars.encode("utf-8")
            try:
                written = os.write(j.proc.stdin.fileno(), data) if data else 0
            except BlockingIOError:
                return {"error": "Input pipe is full", "input_bytes": 0, "retry_original": False}
            except (BrokenPipeError, OSError) as exc:
                return {"error": str(exc), "input_bytes": 0, "retry_original": False}
        j.done.wait(wait_ms / 1000)
        return {**_snapshot(j), "input_bytes": written, "input_complete": written == len(data)}
    elif action != "status":
        return {"error": "Unknown process action"}
    j.done.wait(wait_ms / 1000)
    return _snapshot(j)

def context(path):
    turn = task_runtime.current()
    if not turn or turn.scope != task_runtime.scope_key(path):
        return []
    with _LOCK:
        return [{"job_id": j.id, "status": j.status, **_lifecycle_state(j),
                 "environment": "host", "elapsed_s": round((j.finished if j.finished is not None else time.monotonic()) - j.started, 2)}
                for j in list(_JOBS.values())[-16:] if j.scope == turn.scope][-4:]

