"""Opt-in live Hyprland window metadata. State lives in memory."""
from collections import deque
import os
from pathlib import Path
import re
import socket
import threading
import time

from . import applications

_EVENTS = deque(maxlen=16)
_LOCK = threading.Lock()
_STOP = threading.Event()
_CONNECTED = False
_THREAD = None


def enabled_path():
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "starlight/desktop-observation"


def set_enabled(enabled):
    flag = enabled_path()
    if enabled:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch(mode=0o600)
    else:
        flag.unlink(missing_ok=True)


def parse_event(line):
    kind, _, data = line.partition(">>")
    if kind in ("workspacev2", "openwindow"):
        fields = data.split(",", 3)
        if kind == "workspacev2" and fields[0].isdigit():
            return {"kind": "workspace", "workspace": int(fields[0])}
        if kind == "openwindow" and len(fields) >= 3:
            app = re.sub(r"[^\w. -]", "", fields[2])[:64]
            if app:
                return {"kind": "opened", "application": app}
    if kind == "closewindow" and re.fullmatch(r"(?:0x)?[\da-fA-F]+", data):
        return {"kind": "closed"}
    return None


def _serve():
    global _CONNECTED
    while not _STOP.is_set():
        env = applications._env() if enabled_path().is_file() else {}
        runtime = env.get("XDG_RUNTIME_DIR")
        session = env.get("HYPRLAND_INSTANCE_SIGNATURE")
        if not enabled_path().is_file() or not runtime or not session:
            with _LOCK:
                _EVENTS.clear()
            _STOP.wait(0.5)
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(0.5)
                conn.connect(str(Path(runtime) / "hypr" / session / ".socket2.sock"))
                with _LOCK:
                    _CONNECTED = True
                    _EVENTS.clear()
                buffer = b""
                while enabled_path().is_file() and not _STOP.is_set():
                    try:
                        packet = conn.recv(4096)
                    except TimeoutError:
                        continue
                    if not packet:
                        break
                    buffer += packet
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        event = parse_event(line.decode(errors="replace"))
                        if event:
                            with _LOCK:
                                _EVENTS.append({"at": time.time(), **event})
                    if len(buffer) > 16384:
                        break
        except OSError:
            pass
        finally:
            with _LOCK:
                _CONNECTED = False
                _EVENTS.clear()
        _STOP.wait(0.5)


def start():
    global _THREAD
    with _LOCK:
        if _THREAD is None or not _THREAD.is_alive():
            _STOP.clear()
            _THREAD = threading.Thread(target=_serve, name="desktop-observer", daemon=True)
            _THREAD.start()


def stop():
    _STOP.set()
    if _THREAD is not None:
        _THREAD.join(timeout=1.2)


def snapshot():
    enabled = enabled_path().is_file()
    with _LOCK:
        connected = enabled and _CONNECTED
        return {"enabled": enabled, "connected": connected,
                "events": list(_EVENTS) if connected else []}
