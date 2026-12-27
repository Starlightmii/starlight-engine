"""Phase 5 J.A.R.V.I.S. daily-driver CLI commands.

All commands are thin single-request clients over the existing loopback owner
API (``cli.runtime.request_json``).  Writes use the local control nonce and
are never retried.  No prompt or phrase is passed through a shell.
"""
from __future__ import annotations

import os
import sys

from cli.runtime import CLIError, request_json

COMMANDS = ("power", "lock", "unlock", "canvas", "scan", "briefing", "look")

_POWER_MODES = {
    "save": "power_save", "power_save": "power_save", "power-save": "power_save",
    "power save": "power_save",
    "balanced": "balanced",
    "stt-off": "stt_off", "stt_off": "stt_off", "stt off": "stt_off",
    "boost": "boost",
}
_SCAN_SCOPES = ("quick", "full", "cpu", "memory", "disk", "gpu", "logs")
_BRIEFING_SCOPES = ("daily", "weekly", "news")
_CANVAS_SIMPLE = ("show", "hide", "attach", "detach")
_CANVAS_DOCKS = ("right", "bottom_right", "top_right", "center", "fullscreen")

_USAGE = {
    "power": "Usage: starlight power [save|balanced|stt-off|boost|status]",
    "lock": 'Usage: starlight lock "<phrase>"',
    "unlock": "Usage: starlight unlock",
    "canvas": "Usage: starlight canvas [show|hide|attach|detach|dock <pos>|open <file>]",
    "scan": "Usage: starlight scan [quick|full|cpu|memory|disk|gpu|logs]",
    "briefing": "Usage: starlight briefing [daily|weekly|news]",
    "look": "Usage: starlight look [window|screen]",
}


def _usage(command, message=None):
    if message:
        print(message, file=sys.stderr)
    print(_USAGE[command], file=sys.stderr)
    return 2


def _ok_receipt(receipt):
    return (isinstance(receipt, dict) and receipt.get("verified") is not False
            and receipt.get("status") in ("completed", "ok", None)
            and not receipt.get("error"))


def _print_receipt(receipt, *, print_report=False):
    if not isinstance(receipt, dict):
        print("Unexpected runtime response.", file=sys.stderr)
        return 1
    message = receipt.get("message")
    if isinstance(message, str) and message.strip():
        print(message)
    if print_report:
        report = receipt.get("report_markdown")
        if isinstance(report, str) and report.strip():
            print()
            print(report.rstrip())
    if receipt.get("error"):
        print(str(receipt["error"])[:500], file=sys.stderr)
    if not _ok_receipt(receipt):
        return 1
    canvas = receipt.get("canvas")
    if isinstance(canvas, dict) and canvas and canvas.get("verified") is False:
        detail = canvas.get("error")
        print("Canvas push not verified" + (f": {detail}" if detail else "."), file=sys.stderr)
        return 3
    return 0


def _power_status(receipt):
    if not isinstance(receipt, dict):
        print("Unexpected runtime response.", file=sys.stderr)
        return 1
    mode = receipt.get("power_mode") or receipt.get("requested_mode") or receipt.get("mode") or "unknown"
    line = f"Power: {mode}"
    if receipt.get("transitioning"):
        line += " (transitioning)"
    gpu = receipt.get("gpu") if isinstance(receipt.get("gpu"), dict) else {}
    used = gpu.get("used_mib")
    if isinstance(used, (int, float)) and not isinstance(used, bool):
        line += f" | GPU {int(used)} MiB"
    verified = receipt.get("verified_age_s")
    if isinstance(verified, (int, float)) and not isinstance(verified, bool):
        line += f" | verified {verified:.1f}s ago"
    print(line)
    rows = receipt.get("components")
    if isinstance(rows, dict):
        parts = []
        for key in ("stt", "tts", "llm"):
            value = rows.get(key)
            if isinstance(value, dict):
                if value.get("ready"):
                    label = "ready"
                elif value.get("state") == "inactive" or value.get("enabled") is False:
                    label = "off"
                else:
                    label = str(value.get("state") or "unknown")
                parts.append(f"{key}={label}")
            elif isinstance(value, bool):
                parts.append(f"{key}={'on' if value else 'off'}")
        if parts:
            print("Engines: " + ", ".join(parts))
    lock = receipt.get("wake_lock") if isinstance(receipt.get("wake_lock"), dict) else {}
    if lock.get("locked"):
        print("Wake lock: locked")
    persona = receipt.get("persona")
    if isinstance(persona, str) and persona:
        print(f"Persona: {persona}")
    canvas = receipt.get("canvas") if isinstance(receipt.get("canvas"), dict) else {}
    if canvas:
        state = "visible" if canvas.get("visible") else "hidden"
        print(f"Canvas: {state} ({canvas.get('mode') or 'unknown'})")
    for error in receipt.get("errors") or []:
        print(str(error), file=sys.stderr)
    return 0 if receipt.get("ok", True) else 1


def _power(args):
    if not args or args == ["status"]:
        return _power_status(request_json("/power/status", control=True))
    if len(args) != 1:
        return _usage("power")
    key = args[0].strip().lower()
    if key == "toggle":
        status = request_json("/power/status", control=True)
        current = (status.get("power_mode") if isinstance(status, dict) else None) or (
            status.get("requested_mode") if isinstance(status, dict) else None)
        target = "boost" if current == "power_save" else "power_save"
        result = request_json("/power/mode", payload={"mode": target},
                              control=True, timeout=180)
        return _print_receipt(result)
    mode = _POWER_MODES.get(key)
    if mode is None:
        return _usage("power", f"Unknown power action: {args[0]}")
    result = request_json("/power/mode", payload={"mode": mode},
                          control=True, timeout=180)
    return _print_receipt(result)


def _lock(args):
    toggle = bool(args and args[0] == "--toggle")
    words = args[1:] if toggle else args
    phrase = " ".join(words).strip()
    if toggle:
        status = request_json("/power/status", control=True)
        lock = status.get("wake_lock") if isinstance(status, dict) else None
        if isinstance(lock, dict) and lock.get("locked"):
            result = request_json("/power/unlock", payload={},
                                  control=True, timeout=180)
            return _print_receipt(result)
    if not phrase:
        return _usage("lock")
    result = request_json("/power/lock", payload={"phrase": phrase},
                          control=True, timeout=30)
    return _print_receipt(result)


def _unlock(args):
    if args:
        return _usage("unlock")
    result = request_json("/power/unlock", payload={},
                          control=True, timeout=180)
    return _print_receipt(result)


def _canvas(args):
    if not args or len(args) > 2:
        return _usage("canvas")
    action = args[0].strip().lower()
    if action in ("toggle-mode", "toggle-show"):
        if len(args) != 1:
            return _usage("canvas")
        status = request_json("/power/status", control=True)
        canvas = status.get("canvas") if isinstance(status, dict) else {}
        if not isinstance(canvas, dict):
            canvas = {}
        if action == "toggle-mode":
            target = "detach" if canvas.get("mode") == "attached" else "attach"
        else:
            target = "hide" if canvas.get("visible") else "show"
        receipt = request_json("/canvas/window", payload={"action": target},
                               control=True, timeout=15)
    elif action in _CANVAS_SIMPLE:
        if len(args) != 1:
            return _usage("canvas")
        receipt = request_json("/canvas/window", payload={"action": action},
                               control=True, timeout=15)
    elif action == "dock":
        if len(args) != 2 or args[1].strip().lower() not in _CANVAS_DOCKS:
            return _usage("canvas", "Choose a dock preset: " + ", ".join(_CANVAS_DOCKS))
        receipt = request_json("/canvas/window",
                               payload={"action": "dock", "dock": args[1].strip().lower()},
                               control=True, timeout=15)
    elif action == "open":
        if len(args) != 2 or not args[1].strip():
            return _usage("canvas")
        path = os.path.abspath(os.path.expanduser(args[1].strip()))
        receipt = request_json("/canvas/render",
                               payload={"kind": "file", "path": path},
                               control=True, timeout=30)
    else:
        return _usage("canvas", f"Unknown canvas action: {args[0]}")
    return _print_receipt(receipt)


def _scan(args):
    if len(args) > 1:
        return _usage("scan")
    scope = (args[0].strip().lower() if args else "quick")
    if scope not in _SCAN_SCOPES:
        return _usage("scan", f"Unknown scan scope: {scope}")
    receipt = request_json("/scan", payload={"scope": scope},
                           control=True, timeout=120)
    return _print_receipt(receipt, print_report=True)


def _briefing(args):
    if len(args) > 1:
        return _usage("briefing")
    scope = (args[0].strip().lower() if args else "daily")
    if scope not in _BRIEFING_SCOPES:
        return _usage("briefing", f"Unknown briefing scope: {scope}")
    receipt = request_json("/briefing", payload={"scope": scope},
                           control=True, timeout=120)
    return _print_receipt(receipt, print_report=True)


def _look(args):
    if len(args) > 1:
        return _usage("look")
    target = (args[0].strip().lower() if args else "window")
    if target not in ("window", "screen"):
        return _usage("look", f"Unknown look target: {target}")
    receipt = request_json("/look", payload={"target": target},
                           control=True, timeout=60)
    if not isinstance(receipt, dict):
        print("Unexpected runtime response.", file=sys.stderr)
        return 1
    status = receipt.get("status")
    text = receipt.get("text")
    if isinstance(text, str) and text.strip():
        print(text)
    elif isinstance(receipt.get("error"), str) and receipt["error"].strip():
        print(receipt["error"][:500], file=sys.stderr)
    elif isinstance(receipt.get("description"), str) and receipt["description"].strip():
        print(receipt["description"])
    if status == "completed":
        return 0
    if status == "empty":
        print("No readable text was found on the screen.", file=sys.stderr)
        return 3
    return 1


_DISPATCH = {
    "power": _power,
    "lock": _lock,
    "unlock": _unlock,
    "canvas": _canvas,
    "scan": _scan,
    "briefing": _briefing,
    "look": _look,
}


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("Usage: starlight <" + "|".join(COMMANDS) + "> ...", file=sys.stderr)
        return 2
    command, rest = args[0].strip().lower(), args[1:]
    handler = _DISPATCH.get(command)
    if handler is None:
        print(f"Unknown J.A.R.V.I.S. command: {args[0]}", file=sys.stderr)
        return 2
    if any(word in ("--help", "-h") for word in rest):
        print(_USAGE[command])
        return 0
    try:
        return handler(rest)
    except CLIError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
