"""Current owner desktop environment, refreshed from the user service manager."""
from __future__ import annotations

import os
import shlex
import subprocess
import threading
import time

SESSION_KEYS = (
    "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
    "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "XDG_DATA_DIRS",
    "DBUS_SESSION_BUS_ADDRESS", "HYPRLAND_INSTANCE_SIGNATURE",
    "XAUTHORITY", "DESKTOP_SESSION",
)
_GUI_KEYS = frozenset(SESSION_KEYS) - {
    "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
}
_SESSION_MARKERS = ("DISPLAY", "WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE")
_SESSION_SCOPED = frozenset({
    "DISPLAY", "WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE", "XAUTHORITY",
    "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION",
})
CACHE_SECONDS = 2.0
QUERY_TIMEOUT = 0.8
MAX_OUTPUT = 262144
_LOCK = threading.Lock()
_CACHE = None
_EXPIRES = -1.0
_ESCAPES = {
    "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "n": "\n",
    "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"',
}


def _shell_value(raw):
    """Decode systemctl's literal shell quoting without evaluating shell code."""
    if not raw.startswith("$'"):
        words = shlex.split(raw, posix=True)
        if len(words) > 1:
            raise ValueError("Not one environment value")
        return words[0] if words else ""
    if not raw.endswith("'"):
        raise ValueError("Unclosed environment value")
    body, out, index = raw[2:-1], [], 0
    while index < len(body):
        char = body[index]
        index += 1
        if char == "'":
            raise ValueError("Unexpected quote")
        if char != "\\":
            out.append(char)
            continue
        if index == len(body):
            raise ValueError("Incomplete escape")
        char = body[index]
        index += 1
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif char in "xXuU":
            width = {"x": 2, "X": 2, "u": 4, "U": 8}[char]
            digits = body[index:index + width]
            if len(digits) != width or any(c not in "0123456789abcdefABCDEF" for c in digits):
                raise ValueError("Invalid hexadecimal escape")
            out.append(chr(int(digits, 16)))
            index += width
        elif char in "01234567":
            digits = char
            while index < len(body) and len(digits) < 3 and body[index] in "01234567":
                digits += body[index]
                index += 1
            out.append(chr(int(digits, 8)))
        else:
            raise ValueError("Unknown escape")
    return "".join(out)


def _parse_manager_environment(output):
    if not isinstance(output, str) or len(output) > MAX_OUTPUT:
        raise ValueError("Unexpected environment response size")
    result = {}
    for line in output.splitlines():
        key, separator, raw = line.partition("=")
        if not separator or key not in _GUI_KEYS or len(raw) > 8192:
            continue
        try:
            value = _shell_value(raw)
        except (ValueError, OverflowError):
            continue
        if len(value) <= 4096 and not any(ord(c) < 32 or ord(c) == 127 or
                                         0xD800 <= ord(c) <= 0xDFFF for c in value):
            result[key] = value
    return result


def _read_manager_environment():
    """Isolated read hook: tests replace this, never consult the owner's manager."""
    bootstrap = {key: os.environ[key] for key in (
        "HOME", "USER", "LOGNAME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
    ) if os.environ.get(key)}
    bootstrap.update(PATH="/usr/bin:/bin", LANG="C.UTF-8")
    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", "--user", "show-environment"],
            env=bootstrap, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            timeout=QUERY_TIMEOUT, check=False,
        )
        if result.returncode:
            return None
        return _parse_manager_environment(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def reset_cache():
    global _CACHE, _EXPIRES
    with _LOCK:
        _CACHE, _EXPIRES = None, -1.0


def _manager_environment():
    global _CACHE, _EXPIRES
    with _LOCK:
        if time.monotonic() >= _EXPIRES:
            values = _read_manager_environment()
            _CACHE = dict(values) if values is not None else None
            _EXPIRES = time.monotonic() + CACHE_SECONDS
        return dict(_CACHE) if _CACHE is not None else None


def environment():
    # Keep credentials and arbitrary service/manager variables out of GUI children.
    result = {key: os.environ[key] for key in SESSION_KEYS if os.environ.get(key)}
    managed = _manager_environment()
    if managed is not None:
        # A new GUI session must not be paired with an old display or authority.
        if any(key in managed for key in _SESSION_MARKERS):
            for key in _SESSION_SCOPED:
                result.pop(key, None)
        for key, value in managed.items():
            if key in _GUI_KEYS:
                if value:
                    result[key] = value
                else:
                    result.pop(key, None)
    result["PATH"] = "/usr/bin:/bin"
    return result
