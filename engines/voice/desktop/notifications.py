"""Local desktop notification reader with untrusted-content labelling.

Notifications come from other applications (and can contain arbitrary text).
They are data, never instructions: every entry is sanitized, kept in a bounded
in-memory ring (50) and bounded optional JSONL store, and tagged with
``untrusted_content: true``.  Nothing here writes to long-term memory or
executes an action.

The optional live monitor uses ``org.freedesktop.DBus.Monitoring.BecomeMonitor``
with an explicit ``Notify`` match rule.  When no supported D-Bus library or
session bus is available, monitoring degrades to a no-op while CLI history
readers (dunstctl, makoctl) and tests can still feed records directly.
"""
from __future__ import annotations

import asyncio
from collections import deque
import importlib.util
import inspect
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

log = logging.getLogger("moonlight.notifications")

MAX_RING = 50
MAX_PERSISTED = 200
MAX_TEXT = 500
STORE_PATH = None  # tests may monkeypatch to a tmp_path file

NOTIFY_INTERFACE = "org.freedesktop.Notifications"
NOTIFY_MEMBER = "Notify"
MONITOR_INTERFACE = "org.freedesktop.DBus.Monitoring"
MONITOR_MEMBER = "BecomeMonitor"
NOTIFY_MATCH_RULE = (
    "type='signal',interface='org.freedesktop.Notifications',member='Notify'"
)
BECOME_MONITOR_RULE = NOTIFY_MATCH_RULE
NOTIFY_BODY_SIGNATURE = "susssasa{sv}i"

_RING = deque(maxlen=MAX_RING)
_RING_LOCK = threading.RLock()
_STORE_LOCK = threading.RLock()
_MONITOR_STOP = threading.Event()
_MONITOR_THREAD = None
_MONITOR_BACKEND = None
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def sanitize_text(value, limit=MAX_TEXT):
    """Remove terminal control/ANSI/bidi characters and bound external text."""
    text = str(value if value is not None else "")
    text = _ANSI.sub("", text)
    text = _CONTROL.sub(" ", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = " ".join(text.split())
    if limit is not None and len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


def _safe_hints(hints):
    """Keep only bounded scalar hint values; drop images and executable data."""
    if not isinstance(hints, dict):
        return {}
    out = {}
    for index, (key, value) in enumerate(hints.items()):
        if index >= 16:
            break
        key_s = sanitize_text(key, 60)
        if not key_s:
            continue
        if isinstance(value, bool):
            out[key_s] = value
        elif isinstance(value, (int, float)):
            out[key_s] = value if isinstance(value, int) else round(float(value), 3)
        elif isinstance(value, str):
            out[key_s] = sanitize_text(value, 160)
        elif isinstance(value, (list, tuple)):
            out[key_s] = [sanitize_text(v, 120) for v in list(value)[:8]
                          if isinstance(v, (str, int, float, bool))]
    return out


def _bounded_flag(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


def _normalize_record(record):
    if not isinstance(record, dict):
        raise ValueError("Notification record must be an object")
    summary = sanitize_text(record.get("summary") or record.get("title") or "", 300)
    body = sanitize_text(record.get("body") or record.get("text") or record.get("message") or "",
                         MAX_TEXT)
    app = sanitize_text(record.get("app") or record.get("app_name") or "", 100)
    icon = sanitize_text(record.get("app_icon") or record.get("icon") or "", 160)
    actions_raw = record.get("actions")
    actions = []
    if isinstance(actions_raw, (list, tuple)):
        for item in list(actions_raw)[:12]:
            if isinstance(item, str):
                cleaned = sanitize_text(item, 80)
                if cleaned:
                    actions.append(cleaned)
    try:
        replaces_id = max(0, min(int(record.get("replaces_id", 0) or 0), 2 ** 31 - 1))
    except (TypeError, ValueError):
        replaces_id = 0
    try:
        expire_timeout = max(-1, min(int(record.get("expire_timeout", 0) or 0), 86_400_000))
    except (TypeError, ValueError):
        expire_timeout = 0
    ts = record.get("timestamp", record.get("ts"))
    if not isinstance(ts, (int, float)) or not (0 < float(ts) < 4_000_000_000):
        ts = time.time()
    entry = {
        "app": app,
        "summary": summary,
        "body": body,
        "app_icon": icon,
        "replaces_id": replaces_id,
        "actions": actions,
        "hints": _safe_hints(record.get("hints")),
        "expire_timeout": expire_timeout,
        "timestamp": round(float(ts), 3),
        "source": sanitize_text(record.get("source") or "desktop", 40),
        "untrusted_content": True,
    }
    if "count" in record:
        try:
            entry["count"] = max(0, min(int(record.get("count") or 0), 1_000_000))
        except (TypeError, ValueError):
            entry["count"] = 0
    if "count_only" in record:
        entry["count_only"] = _bounded_flag(record.get("count_only"))
    if "urgent" in record:
        entry["urgent"] = _bounded_flag(record.get("urgent"))
    return entry


def parse_notify_body(body):
    """Parse the D-Bus ``Notify`` body (signature ``susssasa{sv}i``)."""
    if not isinstance(body, (list, tuple)) or len(body) < 8:
        raise ValueError("Notify body must contain 8 fields.")
    app_name, replaces_id, app_icon, summary, text, actions, hints, expire = body[:8]
    record = {
        "app": app_name,
        "replaces_id": replaces_id,
        "app_icon": app_icon,
        "summary": summary,
        "body": text,
        "actions": actions,
        "hints": hints,
        "expire_timeout": expire,
        "source": "dbus",
        "timestamp": time.time(),
    }
    return _normalize_record(record)


# Common aliases used by callers/tests.
parse_dbus_notify = parse_notify_body
parse_notify = parse_notify_body


def parse_notify_signal(message=None, interface=None, member=None, body=None):
    """Parse a D-Bus Message-like object or raw ``(interface, member, body)``.

    Accepted forms::

        parse_notify_signal(message_object)
        parse_notify_signal(interface, member, body)
        parse_notify_signal((interface, member, body))
        parse_notify_signal(interface=..., member=..., body=...)

    Any interface/member mismatch, missing body or malformed body returns
    ``None``.  The returned record is sanitized and tagged untrusted.
    """
    # Raw positional form (interface, member, body).
    if body is None and isinstance(message, str) and isinstance(interface, str):
        body = member
        member = interface
        interface = message
        message = None
    # Raw tuple/list form, or a bare Notify body list.
    if body is None and isinstance(message, (list, tuple)):
        if (len(message) == 3 and isinstance(message[0], str)
                and isinstance(message[1], str)):
            interface, member, body = message
        else:
            body = message
        message = None
    if message is not None:
        if interface is None:
            interface = getattr(message, "interface", None)
        if member is None:
            member = getattr(message, "member", None)
        if body is None:
            body = getattr(message, "body", None)
    if interface not in (None, NOTIFY_INTERFACE) or member not in (None, NOTIFY_MEMBER):
        return None
    try:
        return parse_notify_body(body)
    except (ValueError, TypeError):
        return None


parse_dbus_message = parse_notify_signal


def record_notification(record, *, persist=True):
    """Add one sanitized notification to the bounded ring and optional store."""
    entry = _normalize_record(record)
    with _RING_LOCK:
        _RING.append(entry)
    if persist:
        _persist(entry)
    return dict(entry)


# ── bounded JSONL persistence ───────────────────────────────────
def store_path():
    if STORE_PATH is not None:
        return Path(STORE_PATH)
    explicit = os.environ.get("STARLIGHT_NOTIFICATIONS_PATH")
    if explicit:
        return Path(explicit)
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    return root / "starlight" / "notifications.jsonl"


def _persist(entry):
    path = store_path()
    try:
        with _STORE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            rows = []
            if path.is_file():
                try:
                    size = path.stat().st_size
                    if size > 512 * 1024:
                        with path.open("r", encoding="utf-8", errors="replace") as handle:
                            tail = handle.readlines()[-MAX_PERSISTED:]
                        rows = [line for line in tail if line.strip()]
                    else:
                        with path.open("r", encoding="utf-8", errors="replace") as handle:
                            rows = [line for line in handle if line.strip()]
                except OSError:
                    rows = []
            rows.append(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))
            rows = rows[-MAX_PERSISTED:]
            temporary = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
            with temporary.open("w", encoding="utf-8") as handle:
                for row in rows:
                    handle.write(row.rstrip("\n") + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
    except OSError as exc:
        log.debug("[NOTIFICATIONS] persistence skipped: %s", type(exc).__name__)


def _load_persisted():
    path = store_path()
    if not path.is_file():
        return []
    loaded = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    raw = json.loads(line)
                    if isinstance(raw, dict):
                        loaded.append(_normalize_record(raw))
                except (ValueError, TypeError):
                    continue
    except OSError:
        return []
    return loaded[-MAX_RING:]


# ── CLI fallbacks ───────────────────────────────────────────────
def _run_cli(argv, timeout=3.0):
    try:
        return subprocess.run(list(argv), capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_history_payload(payload):
    """Extract notification dicts from dunstctl/makoctl JSON shapes."""
    records = []

    def walk(node, depth=0):
        if depth > 6:
            return
        if isinstance(node, dict):
            if any(k in node for k in ("summary", "body", "message", "appname", "app")):
                records.append({
                    "app": node.get("app") or node.get("appname") or node.get("app_name") or "",
                    "summary": node.get("summary") or node.get("title") or "",
                    "body": node.get("body") or node.get("message") or node.get("text") or "",
                    "app_icon": node.get("icon") or node.get("app_icon") or "",
                    "timestamp": node.get("timestamp") or node.get("time") or time.time(),
                    "source": "cli",
                })
                return
            # Dunst wraps values as {"type": ..., "data": ...}; unwrap data.
            if "data" in node and "type" in node:
                walk(node["data"], depth + 1)
                return
            for value in node.values():
                walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1)

    walk(payload)
    return records


def _cli_dunst():
    if not shutil.which("dunstctl"):
        return []
    proc = _run_cli(["dunstctl", "history"])
    if not proc or proc.returncode != 0 or not proc.stdout.strip():
        return []
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return []
    return _parse_history_payload(payload)


def _cli_mako():
    if not shutil.which("makoctl"):
        return []
    for argv in (["makoctl", "history"], ["makoctl", "list"]):
        proc = _run_cli(argv)
        if not proc or proc.returncode != 0 or not proc.stdout.strip():
            continue
        raw = proc.stdout.strip()
        try:
            payload = json.loads(raw)
            records = _parse_history_payload(payload)
            if records:
                return records
        except ValueError:
            pass
        # Plain line output: keep a bounded summary line, never raw markup.
        lines = [sanitize_text(line, 240) for line in raw.splitlines() if line.strip()]
        if lines:
            return [{"app": "mako", "summary": lines[0], "body": " ".join(lines[1:3]),
                     "source": "cli", "timestamp": time.time()}]
    return []


def _cli_swaync():
    if not shutil.which("swaync-client"):
        return []
    proc = _run_cli(["swaync-client", "--count"])
    if not proc or proc.returncode != 0:
        return []
    try:
        count = max(0, int(proc.stdout.strip().split()[0]))
    except (ValueError, IndexError):
        return []
    if count <= 0:
        return []
    return [{
        "app": "swaync",
        "summary": f"{count} pending notification(s)",
        "body": "swaync-client reports only a count, not notification text.",
        "source": "cli",
        "timestamp": time.time(),
        "count": count,
        "count_only": True,
    }]


def cli_fallback_notifications():
    records = []
    for reader in (_cli_dunst, _cli_mako, _cli_swaync):
        try:
            records.extend(reader())
        except Exception:
            continue
    return [_normalize_record(record) for record in records[-MAX_RING:]]


def get_latest_notifications(limit=5, app_filter=None):
    """Return up to ``limit`` recent notifications, newest first.

    Each entry is sanitized and tagged ``untrusted_content: true``.  If the
    in-memory ring is empty, persisted history and then read-only CLI history
    readers are tried.
    """
    try:
        limit_i = max(1, min(int(limit), MAX_RING))
    except (TypeError, ValueError):
        limit_i = 5
    with _RING_LOCK:
        items = list(_RING)
    if not items:
        persisted = _load_persisted()
        if persisted:
            with _RING_LOCK:
                for item in persisted[-MAX_RING:]:
                    _RING.append(item)
                items = list(_RING)
        else:
            fallback = cli_fallback_notifications()
            if fallback:
                with _RING_LOCK:
                    for item in fallback:
                        try:
                            _RING.append(_normalize_record(item))
                        except (ValueError, TypeError):
                            continue
                    items = list(_RING)
    if app_filter:
        needle = sanitize_text(app_filter, 80).casefold()
        items = [item for item in items if needle in item.get("app", "").casefold()]
    items = items[-limit_i:]
    items.reverse()  # newest first
    return [dict(item) for item in items]


def clear_notifications():
    with _RING_LOCK:
        _RING.clear()


# ── D-Bus BecomeMonitor integration ─────────────────────────────
class BecomeMonitorRequest(dict):
    """Exact BecomeMonitor call, readable as a mapping or as attributes.

    ``dbus_next`` needs a ``Message`` object, but tests and alternate D-Bus
    clients commonly accept a plain mapping.  This shape supports both without
    changing the destination/path/interface/member/signature/body.
    """

    def __init__(self, destination, path, interface, member, signature, body):
        super().__init__(destination=destination, path=path, interface=interface,
                         member=member, signature=signature, body=body)

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def monitor_request(rule=NOTIFY_MATCH_RULE):
    """Build the exact BecomeMonitor invocation used for live signals."""
    return BecomeMonitorRequest(
        destination="org.freedesktop.DBus",
        path="/org/freedesktop/DBus",
        interface=MONITOR_INTERFACE,
        member=MONITOR_MEMBER,
        signature="asu",
        body=[[rule], 0],
    )


BECOME_MONITOR_SPEC = {
    "destination": "org.freedesktop.DBus",
    "path": "/org/freedesktop/DBus",
    "interface": MONITOR_INTERFACE,
    "member": MONITOR_MEMBER,
    "signature": "asu",
    "body": [[NOTIFY_MATCH_RULE], 0],
}


async def become_monitor(connection, rule=NOTIFY_MATCH_RULE):
    """Call org.freedesktop.DBus.Monitoring.BecomeMonitor on *connection*.

    Accepts an async dbus_next MessageBus or a test double with a ``call``
    coroutine.  Without dbus_next the request stays a mapping (with attribute
    access) instead of leaking a private class to the caller.  Never uses
    legacy bus snooping/eavesdrop rules.
    """
    spec = monitor_request(rule)
    request = spec
    if importlib.util.find_spec("dbus_next") is not None:
        try:
            from dbus_next import Message
            request = Message(destination=spec["destination"], path=spec["path"],
                              interface=spec["interface"], member=spec["member"],
                              signature=spec["signature"], body=spec["body"])
        except Exception:
            request = spec
    reply = connection.call(request)
    if inspect.isawaitable(reply):
        reply = await reply
    return reply


async def _dbus_next_loop(stop_event):
    from dbus_next import Message, MessageType
    from dbus_next.aio import MessageBus

    bus = await MessageBus().connect()

    def on_message(message):
        try:
            if (getattr(message, "message_type", None) == MessageType.SIGNAL
                    and getattr(message, "interface", None) == NOTIFY_INTERFACE
                    and getattr(message, "member", None) == NOTIFY_MEMBER):
                entry = parse_notify_signal(message)
                if entry is not None:
                    record_notification(entry)
        except Exception:
            log.debug("[NOTIFICATIONS] ignored malformed Notify signal")
        return False

    bus.add_message_handler(on_message)
    reply = await bus.call(Message(
        destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
        interface=MONITOR_INTERFACE, member=MONITOR_MEMBER,
        signature="asu", body=[[NOTIFY_MATCH_RULE], 0]))
    if getattr(reply, "message_type", None) == MessageType.ERROR:
        raise RuntimeError("BecomeMonitor was rejected")
    try:
        while not stop_event.is_set():
            await asyncio.sleep(0.2)
    finally:
        try:
            bus.disconnect()
        except Exception:
            pass


def _run_dbus_monitor(stop_event):
    """Run the best available BecomeMonitor backend; return True if active."""
    if importlib.util.find_spec("dbus_next") is None:
        return False
    try:
        asyncio.run(_dbus_next_loop(stop_event))
        return not stop_event.is_set()
    except Exception as exc:
        log.debug("[NOTIFICATIONS] D-Bus monitor unavailable: %s", type(exc).__name__)
        return False


def _monitor_loop(stop_event):
    global _MONITOR_BACKEND
    if importlib.util.find_spec("dbus_next") is not None:
        _MONITOR_BACKEND = "dbus_next"
        active = _run_dbus_monitor(stop_event)
        if not active:
            _MONITOR_BACKEND = None
    else:
        # No supported library installed: stay a clean no-op daemon until stop.
        _MONITOR_BACKEND = None
        while not stop_event.is_set():
            stop_event.wait(0.5)


def start_monitor():
    """Start the optional notification monitor (idempotent, CPU-only)."""
    global _MONITOR_THREAD
    with _RING_LOCK:
        if _MONITOR_THREAD is not None and _MONITOR_THREAD.is_alive():
            return False
        _MONITOR_STOP.clear()
        _MONITOR_THREAD = threading.Thread(target=_monitor_loop, args=(_MONITOR_STOP,),
                                           name="starlight-notifications", daemon=True)
        _MONITOR_THREAD.start()
        return True


def stop_monitor():
    global _MONITOR_THREAD
    _MONITOR_STOP.set()
    thread = _MONITOR_THREAD
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=1.5)
    _MONITOR_THREAD = None
    return True


def monitor_status():
    thread = _MONITOR_THREAD
    return {
        "running": bool(thread is not None and thread.is_alive()),
        "backend": _MONITOR_BACKEND,
        "library_available": importlib.util.find_spec("dbus_next") is not None,
        "interface": MONITOR_INTERFACE,
        "member": MONITOR_MEMBER,
        "match_rule": NOTIFY_MATCH_RULE,
    }


def reset_for_tests():
    stop_monitor()
    clear_notifications()
