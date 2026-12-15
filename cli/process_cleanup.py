"""Bounded cleanup of positively identified, owner-run Starlight model workers.

Systemd-owned processes stay under systemd control. A GPU PID alone never
establishes project ownership. pidfds keep a reused PID from receiving a signal.
"""
from pathlib import Path
import os
import re
import select
import signal
import subprocess

PROC_ROOT = Path("/proc")
_TTS_SCRIPTS = ("engines/tts/lite_server.py", "engines/tts/server.py")
_ASR_SCRIPTS = ("engines/asr/parakeet_asr_server.py", "engines/asr_service/run.py")


def _owned_program(pid, root, tts_only):
    proc = PROC_ROOT / str(pid)
    if proc.stat().st_uid != os.getuid():
        return None
    if ".service" in (proc / "cgroup").read_text():
        return None
    executable = os.path.basename(os.readlink(proc / "exe"))
    if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", executable):
        return None
    argv = (proc / "cmdline").read_bytes().rstrip(b"\0").decode("utf-8", "surrogateescape").split("\0")
    cwd = Path(os.readlink(proc / "cwd")).resolve()
    allowed = {str((root / p).resolve()): p for p in _TTS_SCRIPTS + (() if tts_only else _ASR_SCRIPTS)}
    index = 1
    while index < len(argv):
        value = argv[index]
        if value in ("-c", "-"):
            return None
        if value == "-m":
            module = argv[index + 1] if index + 1 < len(argv) else ""
            if not tts_only and module == "asr_service.run" and cwd == (root / "engines").resolve():
                return "engines/asr_service/run.py"
            return None
        if value in ("-W", "-X"):
            index += 2
            continue
        if value.startswith("-"):
            index += 1
            continue
        script = Path(value)
        if not script.is_absolute():
            script = cwd / script
        # Only the interpreter's program argument establishes ownership;
        # an unrelated program may receive a project filename as input.
        return allowed.get(str(script.resolve()))
    return None


def cleanup_project_gpu_processes(project_root, *, tts_only=False):
    """Return verified exits and uncertainty; never signal an unknown process."""
    root = Path(project_root).resolve()
    result = {"inventory_ok": False, "terminated": [], "unconfirmed": [], "unverified": 0, "skipped": 0}
    try:
        inventory = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return result
    if inventory.returncode:
        return result
    result["inventory_ok"] = True
    pids = sorted({int(p.strip()) for p in inventory.stdout.splitlines()
                   if p.strip().isdigit() and int(p.strip()) > 0})
    for pid in pids:
        fd = None
        program = None
        try:
            # Open the stable process handle before inspecting /proc. There is
            # no PID-only signal fallback on platforms without this facility.
            fd = os.pidfd_open(pid, 0)
            program = _owned_program(pid, root, tts_only)
            if program is None:
                result["skipped"] += 1
                continue
            if select.select([fd], [], [], 0)[0]:
                continue
            signal.pidfd_send_signal(fd, signal.SIGTERM)
            if not select.select([fd], [], [], 2)[0]:
                # Exec or ownership changes revoke escalation authority.
                if _owned_program(pid, root, tts_only) != program:
                    result["unconfirmed"].append({"pid": pid, "program": program, "reason": "identity_changed"})
                    continue
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                if not select.select([fd], [], [], 2)[0]:
                    result["unconfirmed"].append({"pid": pid, "program": program, "reason": "exit_unconfirmed"})
                    continue
            result["terminated"].append({"pid": pid, "program": program})
        except ProcessLookupError:
            pass
        except (OSError, ValueError, AttributeError):
            if program:
                result["unconfirmed"].append({"pid": pid, "program": program, "reason": "signal_unconfirmed"})
            else:
                result["unverified"] += 1
        finally:
            if fd is not None:
                os.close(fd)
    return result
