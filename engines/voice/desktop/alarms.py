"""Persistent local alarms and a CPU-only scheduler for Starlight.

Alarms live in a small SQLite database (``data/starlight_alarms.db`` unless
``STARLIGHT_ALARMS_DB`` overrides it).  The optional scheduler thread wakes once
per second, claims due alarms atomically in SQLite so a due alarm fires once,
and reports missed/past alarms honestly instead of silently dropping them.

No network, model or GPU work happens here.  Alarm labels are user/local data
and are sanitized before returning in receipts.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

LOG = logging.getLogger("starlight.alarms")
ROOT = Path(__file__).resolve().parents[3]
MAX_LABEL = 120
MAX_LIST = 50
MISSED_AFTER_SECONDS = 24 * 60 * 60
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
_TIME = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*$", re.I)
_RELATIVE = re.compile(
    r"^\s*(?:in\s+)?(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)\s*(?:from\s+now)?\s*$",
    re.I)

_DB_LOCK = threading.RLock()
_SCHED_STOP = threading.Event()
_SCHED_THREAD = None
_CALLBACK = None
_CALLBACK_LOCK = threading.Lock()
_LAST_TICK = None


def alarms_db_path():
    explicit = os.environ.get("STARLIGHT_ALARMS_DB")
    if explicit:
        return Path(explicit)
    return ROOT / "data" / "starlight_alarms.db"


def _sanitize(text, limit=MAX_LABEL):
    value = str(text if text is not None else "")
    value = _ANSI.sub("", value)
    value = _CONTROL.sub(" ", value)
    value = " ".join(value.replace("\r", "\n").split())
    if len(value) > limit:
        value = value[: max(0, limit - 1)].rstrip() + "…"
    return value


def _receipt(status, verified, data=None, *, message=None, error=None, **extra):
    out = {
        "status": status,
        "verified": bool(verified),
        "data": data if isinstance(data, dict) else {},
    }
    if error is not None:
        out["error"] = _sanitize(error, 360)
    if message is not None:
        out["message"] = _sanitize(message, 360)
    for key, value in extra.items():
        if key not in out:
            out[key] = value
    if out["status"] == "error" and not out.get("error"):
        out["error"] = out.get("message") or "Alarm operation failed."
    return out


def _connect():
    path = alarms_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _init_db():
    with _DB_LOCK:
        conn = _connect()
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS alarms ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "label TEXT NOT NULL,"
                "due_at REAL NOT NULL,"
                "created_at REAL NOT NULL,"
                "status TEXT NOT NULL DEFAULT 'scheduled',"
                "fired_at REAL,"
                "snoozed_until REAL"
                ")")
            conn.commit()
        finally:
            conn.close()


def _iso(ts):
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")
    except (ValueError, OSError, OverflowError):
        return None


def parse_at(value, now=None):
    """Parse a relative or absolute local time string into a unix timestamp.

    Accepted forms include ISO-8601 timestamps, ``HH:MM`` / ``7:30 am``,
    ``tomorrow 7am`` and ``in 10 minutes`` / ``2 hours from now``.
    Returns ``None`` when the text cannot be interpreted.
    """
    if not isinstance(value, str):
        return None
    text = " ".join(value.strip().split())
    if not text or len(text) > 100:
        return None
    now_ts = time.time() if now is None else float(now)
    current = datetime.fromtimestamp(now_ts).astimezone()

    relative = _RELATIVE.match(text)
    if relative:
        amount = float(relative.group(1))
        if not math.isfinite(amount) or amount <= 0:
            return None
        unit = relative.group(2).lower()
        scale = (1 if unit.startswith("s") else
                 3600 if unit.startswith("h") else 60)
        return now_ts + amount * scale

    lowered = text.lower()
    tomorrow = False
    if lowered.startswith("tomorrow"):
        tomorrow = True
        text = text[8:].strip()
        if text.startswith("at "):
            text = text[3:].strip()
    if text.lower().startswith("at "):
        text = text[3:].strip()
    # ISO-8601 date or datetime.
    iso_candidate = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        if parsed.tzinfo is None:
            parsed = parsed.astimezone()
        timestamp = parsed.timestamp()
        if timestamp > now_ts or parsed.year > current.year:
            return timestamp
    except ValueError:
        pass
    match = _TIME.match(text)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        meridiem = (match.group(3) or "").lower()
        if not (0 <= minute <= 59):
            return None
        if meridiem:
            if not (1 <= hour <= 12):
                return None
            hour = hour % 12 + (12 if meridiem == "pm" else 0)
        if not (0 <= hour <= 23):
            return None
        target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if tomorrow:
            target += timedelta(days=1)
        elif target.timestamp() <= now_ts:
            target += timedelta(days=1)
        return target.timestamp()
    return None


def _row_to_dict(row):
    return {
        "alarm_id": int(row["id"]),
        "label": _sanitize(row["label"], MAX_LABEL) or "Alarm",
        "due_at": round(float(row["due_at"]), 3),
        "due_iso": _iso(row["due_at"]),
        "created_at": round(float(row["created_at"]), 3),
        "status": str(row["status"]),
        "fired_at": (round(float(row["fired_at"]), 3)
                     if row["fired_at"] is not None else None),
        "snoozed_until": (round(float(row["snoozed_until"]), 3)
                          if row["snoozed_until"] is not None else None),
    }


def set_alarm(seconds=None, at=None, label="Alarm", now=None):
    now_ts = time.time() if now is None else float(now)
    due = None
    if seconds is not None:
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            return _receipt("error", False, {"label": _sanitize(label)},
                            error="Alarm seconds must be a number.")
        if not math.isfinite(float(seconds)) or not (1 <= float(seconds) <= 86400):
            return _receipt("error", False, {"label": _sanitize(label)},
                            error="Alarm delay must be between 1 and 86400 seconds.")
        due = now_ts + float(seconds)
    elif at is not None:
        due = parse_at(at, now=now_ts)
        if due is None:
            return _receipt("error", False, {"at": _sanitize(at, 100)},
                            error="Could not understand the alarm time.")
        if due <= now_ts:
            return _receipt("error", False, {"at": _sanitize(at, 100)},
                            error="Alarm time must be in the future.")
    else:
        return _receipt("error", False, {}, error="Provide seconds or an at time.")
    text = _sanitize(label, MAX_LABEL) or "Alarm"
    try:
        _init_db()
        with _DB_LOCK:
            conn = _connect()
            try:
                cursor = conn.execute(
                    "INSERT INTO alarms(label, due_at, created_at, status) "
                    "VALUES (?, ?, ?, 'scheduled')", (text, due, now_ts))
                conn.commit()
                alarm_id = int(cursor.lastrowid)
                row = conn.execute("SELECT * FROM alarms WHERE id = ?",
                                   (alarm_id,)).fetchone()
            finally:
                conn.close()
    except sqlite3.Error as exc:
        return _receipt("error", False, {"label": text},
                        error=f"Could not save alarm: {exc}")
    if row is None:
        return _receipt("error", False, {"label": text},
                        error="Alarm was not readable after saving.")
    entry = _row_to_dict(row)
    remaining = max(0, int(round(due - now_ts)))
    return _receipt("completed", True,
                    {"alarm": entry, "alarm_id": alarm_id,
                     "seconds_remaining": remaining,
                     "scheduled": True},
                    message=f"Alarm '{text}' set for {entry['due_iso']} ({remaining} seconds from now).")


def list_alarms(include_finished=False, limit=MAX_LIST):
    try:
        limit_i = max(1, min(int(limit), MAX_LIST))
    except (TypeError, ValueError):
        limit_i = MAX_LIST
    try:
        _init_db()
        with _DB_LOCK:
            conn = _connect()
            try:
                if include_finished:
                    rows = conn.execute(
                        "SELECT * FROM alarms ORDER BY due_at ASC LIMIT ?",
                        (limit_i,)).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM alarms WHERE status IN ('scheduled','ringing','missed') "
                        "ORDER BY due_at ASC LIMIT ?", (limit_i,)).fetchall()
            finally:
                conn.close()
    except sqlite3.Error as exc:
        return _receipt("error", False, {}, error=f"Could not read alarms: {exc}")
    alarms = [_row_to_dict(row) for row in rows]
    next_alarm = next((a for a in alarms if a["status"] in ("scheduled", "ringing")), None)
    return _receipt("completed", True,
                    {"alarms": alarms, "count": len(alarms), "next_alarm": next_alarm},
                    message=(f"{len(alarms)} alarm(s). Next: {next_alarm['label']} at {next_alarm['due_iso']}."
                             if alarms else "No alarms scheduled."))


def _valid_id(alarm_id):
    if isinstance(alarm_id, bool) or not isinstance(alarm_id, int) or alarm_id <= 0:
        return None
    return alarm_id


def cancel_alarm(alarm_id):
    ident = _valid_id(alarm_id)
    if ident is None:
        return _receipt("error", False, {"alarm_id": alarm_id},
                        error="A valid alarm id is required.")
    try:
        _init_db()
        with _DB_LOCK:
            conn = _connect()
            try:
                row = conn.execute("SELECT * FROM alarms WHERE id = ?", (ident,)).fetchone()
                if row is None:
                    return _receipt("error", False, {"alarm_id": ident},
                                    error="No alarm with that id.")
                if row["status"] in ("cancelled", "completed"):
                    return _receipt("error", False,
                                    {"alarm_id": ident, "status": row["status"]},
                                    error=f"Alarm is already {row['status']}.")
                cursor = conn.execute(
                    "UPDATE alarms SET status = 'cancelled' "
                    "WHERE id = ? AND status IN ('scheduled','ringing','missed')", (ident,))
                conn.commit()
                after = conn.execute("SELECT * FROM alarms WHERE id = ?", (ident,)).fetchone()
            finally:
                conn.close()
    except sqlite3.Error as exc:
        return _receipt("error", False, {"alarm_id": ident},
                        error=f"Could not cancel alarm: {exc}")
    if cursor.rowcount != 1 or after is None or after["status"] != "cancelled":
        return _receipt("error", False, {"alarm_id": ident},
                        error="Cancellation could not be verified.")
    entry = _row_to_dict(after)
    return _receipt("completed", True, {"alarm_id": ident, "alarm": entry, "cancelled": True},
                    message=f"Alarm {ident} cancelled.")


def snooze_alarm(alarm_id, minutes=5, now=None):
    ident = _valid_id(alarm_id)
    if ident is None:
        return _receipt("error", False, {"alarm_id": alarm_id},
                        error="A valid alarm id is required.")
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
        return _receipt("error", False, {"alarm_id": ident},
                        error="Snooze minutes must be a number.")
    if not math.isfinite(float(minutes)) or not (1 <= float(minutes) <= 60):
        return _receipt("error", False, {"alarm_id": ident},
                        error="Snooze minutes must be between 1 and 60.")
    now_ts = time.time() if now is None else float(now)
    due = now_ts + float(minutes) * 60.0
    try:
        _init_db()
        with _DB_LOCK:
            conn = _connect()
            try:
                row = conn.execute("SELECT * FROM alarms WHERE id = ?", (ident,)).fetchone()
                if row is None:
                    return _receipt("error", False, {"alarm_id": ident},
                                    error="No alarm with that id.")
                if row["status"] in ("cancelled", "completed"):
                    return _receipt("error", False, {"alarm_id": ident},
                                    error=f"Alarm is {row['status']} and cannot be snoozed.")
                cursor = conn.execute(
                    "UPDATE alarms SET due_at = ?, snoozed_until = ?, status = 'scheduled' "
                    "WHERE id = ? AND status IN ('scheduled','ringing','missed')",
                    (due, due, ident))
                conn.commit()
                after = conn.execute("SELECT * FROM alarms WHERE id = ?", (ident,)).fetchone()
            finally:
                conn.close()
    except sqlite3.Error as exc:
        return _receipt("error", False, {"alarm_id": ident},
                        error=f"Could not snooze alarm: {exc}")
    if cursor.rowcount != 1 or after is None or after["status"] != "scheduled":
        return _receipt("error", False, {"alarm_id": ident},
                        error="Snooze could not be verified.")
    entry = _row_to_dict(after)
    return _receipt("completed", True,
                    {"alarm_id": ident, "alarm": entry, "snoozed_minutes": minutes,
                     "due_at": round(due, 3)},
                    message=f"Alarm {ident} snoozed for {minutes} minute(s).")


def status():
    listed = list_alarms(include_finished=False)
    if listed.get("status") != "completed":
        return listed
    scheduled = [a for a in listed["data"]["alarms"] if a["status"] == "scheduled"]
    ringing = [a for a in listed["data"]["alarms"] if a["status"] == "ringing"]
    data = {
        "scheduled": len(scheduled),
        "ringing": len(ringing),
        "next_alarm": listed["data"]["next_alarm"],
        "scheduler_running": bool(_SCHED_THREAD is not None and _SCHED_THREAD.is_alive()),
        "last_tick": _LAST_TICK,
    }
    return _receipt("completed", True, data,
                    message=(f"{len(scheduled)} scheduled alarm(s), {len(ringing)} ringing."
                             if scheduled or ringing else "No active alarms."))


def dispatch(args):
    """Execute one validated ``alarms`` tool call."""
    from control_state import locked_on_disk
    if locked_on_disk():
        return _receipt("skipped", False, {}, message="Assistant locked.")
    if not isinstance(args, dict):
        return _receipt("error", False, {}, error="alarms expects an argument object.")
    action = args.get("action")
    try:
        if action == "set":
            return set_alarm(seconds=args.get("seconds"), at=args.get("at"),
                             label=args.get("label") or "Alarm")
        if action == "list":
            return list_alarms(include_finished=bool(args.get("include_finished")))
        if action == "cancel":
            return cancel_alarm(args.get("alarm_id"))
        if action == "snooze":
            return snooze_alarm(args.get("alarm_id"), args.get("minutes", 5))
        if action == "status":
            return status()
        return _receipt("error", False, {"action": _sanitize(action, 40)},
                        error="Unsupported alarms action.")
    except Exception as exc:
        return _receipt("error", False, {"action": _sanitize(action, 40)},
                        error=f"{type(exc).__name__}: {exc}")


# ── scheduler ──────────────────────────────────────────────────
def _speech_locked():
    """True while wake lock (on disk or coordinated) must suppress speech."""
    try:
        from control_state import locked_on_disk
        if locked_on_disk():
            return True
    except Exception:
        pass
    try:
        import wake_lock
        return bool(wake_lock.locked())
    except Exception:
        return False


def announce(text):
    # Firing is recorded transactionally by tick(). Never speak or queue
    # a deferred alarm just because the owner unlocks later.
    if _speech_locked():
        LOG.info("[ALARMS] announcement suppressed while wake lock is active")
        return
    with _CALLBACK_LOCK:
        callback = _CALLBACK
    if callback is not None:
        try:
            callback(text)
        except Exception:
            pass
    try:
        from . import os_control
        os_control.play_sound("alarm")
    except Exception:
        pass


def tick(now=None, *, ring=True):
    """Fire (or mark missed) all scheduled alarms due at *now*."""
    global _LAST_TICK
    now_ts = time.time() if now is None else float(now)
    _LAST_TICK = round(now_ts, 3)
    fired = []
    missed = []
    try:
        _init_db()
    except sqlite3.Error as exc:
        return {"status": "error", "error": str(exc), "fired": [], "missed": []}
    try:
        with _DB_LOCK:
            conn = _connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM alarms WHERE status = 'scheduled' AND due_at <= ? "
                    "ORDER BY due_at ASC LIMIT 50", (now_ts,)).fetchall()
                for row in rows:
                    ident = int(row["id"])
                    due = float(row["due_at"])
                    if now_ts - due > MISSED_AFTER_SECONDS:
                        cursor = conn.execute(
                            "UPDATE alarms SET status = 'missed', fired_at = ? "
                            "WHERE id = ? AND status = 'scheduled'", (now_ts, ident))
                        if cursor.rowcount == 1:
                            missed.append({"alarm_id": ident,
                                           "label": _sanitize(row["label"]),
                                           "due_at": round(due, 3)})
                        continue
                    cursor = conn.execute(
                        "UPDATE alarms SET status = 'ringing', fired_at = ? "
                        "WHERE id = ? AND status = 'scheduled'", (now_ts, ident))
                    if cursor.rowcount == 1:
                        fired.append({"alarm_id": ident,
                                      "label": _sanitize(row["label"]) or "Alarm",
                                      "due_at": round(due, 3),
                                      "due_iso": _iso(due)})
                conn.commit()
            finally:
                conn.close()
    except sqlite3.Error as exc:
        return {"status": "error", "error": str(exc), "fired": [], "missed": []}
    if ring:
        for item in fired:
            announce(f"Alarm: {item['label']}.")
    return {"status": "completed", "fired": fired, "missed": missed}


def set_announce_callback(callback):
    global _CALLBACK
    with _CALLBACK_LOCK:
        _CALLBACK = callback if callable(callback) else None


def _loop():
    while not _SCHED_STOP.is_set():
        try:
            tick()
        except Exception:
            pass
        _SCHED_STOP.wait(1.0)


def start_scheduler(callback=None):
    """Start the 1-second alarm scheduler; idempotent."""
    global _SCHED_THREAD
    if callback is not None:
        set_announce_callback(callback)
    with _DB_LOCK:
        if _SCHED_THREAD is not None and _SCHED_THREAD.is_alive():
            return False
        _SCHED_STOP.clear()
        _SCHED_THREAD = threading.Thread(target=_loop, name="starlight-alarms",
                                         daemon=True)
        _SCHED_THREAD.start()
        return True


def stop_scheduler():
    global _SCHED_THREAD
    _SCHED_STOP.set()
    thread = _SCHED_THREAD
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=1.5)
    _SCHED_THREAD = None
    return True


def reset_for_tests():
    stop_scheduler()
    set_announce_callback(None)
    global _LAST_TICK
    _LAST_TICK = None
