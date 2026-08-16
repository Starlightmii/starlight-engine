#!/usr/bin/env python3
"""
Agent Bridge — see what Hermes, Pi, and Prime agents are doing, dependency-free.
================================================================================
Reads each agent's own storage directly (no agent process needed):

  Hermes  → ~/.hermes/state.db  (sqlite: sessions + messages tables)
  Pi      → ~/.pi/agent/sessions/<workdir>/<timestamp>_<uuid>.jsonl
  Prime   → ~/.prime/agent/sessions/

Plus a live view of running Starlight services + GPU. Everything is read-only.
"""
import os
import re
import json
import glob
import time
import sqlite3
import logging
import subprocess

logger = logging.getLogger("moonlight.agents")

HOME = os.path.expanduser("~")
HERMES_DB = os.path.join(HOME, ".hermes", "state.db")
PI_SESSIONS = os.path.join(HOME, ".pi", "agent", "sessions")
PRIME_SESSIONS = os.path.join(HOME, ".prime", "agent", "sessions")


def _run(cmd, timeout=6):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "").strip()
    except Exception as e:
        return 1, str(e)


def _ago(ts):
    """Human 'Xm ago' from a unix timestamp."""
    if not ts:
        return "?"
    d = time.time() - ts
    if d < 60:
        return f"{int(d)}s ago"
    if d < 3600:
        return f"{int(d/60)}m ago"
    if d < 86400:
        return f"{int(d/3600)}h ago"
    return f"{int(d/86400)}d ago"


# ── HERMES ───────────────────────────────────────────────────────────────────

def hermes_sessions(limit=8, live_only=False):
    """Recent Hermes sessions from state.db."""
    if not os.path.exists(HERMES_DB):
        return []
    try:
        con = sqlite3.connect(f"file:{HERMES_DB}?mode=ro", uri=True, timeout=2)
        q = ("SELECT id, title, display_name, last_activity_at, message_count, "
             "ended_at, model FROM sessions ORDER BY last_activity_at DESC LIMIT ?")
        rows = con.execute(q, (limit * 3,)).fetchall()
        con.close()
    except Exception as e:
        logger.warning(f"[AGENTS] hermes db read failed: {e}")
        return []
    out = []
    for sid, title, dn, act, mc, ended, model in rows:
        is_live = not ended
        if live_only and not is_live:
            continue
        # Skip cron noise unless it's recent
        if sid.startswith("cron_") and act and (time.time() - act) > 1800:
            continue
        out.append({
            "agent": "hermes",
            "id": sid,
            "title": (title or dn or sid)[:60],
            "messages": mc or 0,
            "live": is_live,
            "last_activity": _ago(act),
            "model": (model or "")[:30],
        })
        if len(out) >= limit:
            break
    return out


def hermes_last_message(session_id):
    """Last assistant message of a Hermes session."""
    try:
        con = sqlite3.connect(f"file:{HERMES_DB}?mode=ro", uri=True, timeout=2)
        row = con.execute(
            "SELECT content FROM messages WHERE session_id=? AND role='assistant' "
            "AND content IS NOT NULL ORDER BY id DESC LIMIT 1", (session_id,)).fetchone()
        con.close()
        return (row[0] or "")[:300] if row else ""
    except Exception:
        return ""


# ── PI ───────────────────────────────────────────────────────────────────────

def pi_sessions(limit=6):
    """Recent Pi sessions (JSONL files, newest first)."""
    if not os.path.isdir(PI_SESSIONS):
        return []
    files = []
    for d in os.listdir(PI_SESSIONS):
        full = os.path.join(PI_SESSIONS, d)
        if os.path.isdir(full):
            for f in glob.glob(os.path.join(full, "*.jsonl")):
                files.append((os.path.getmtime(f), f, d))
    files.sort(reverse=True)
    out = []
    for mtime, path, workdir in files[:limit]:
        # Workdir label: --home-starlight-- → ~/
        label = workdir.strip("-").replace("-home-starlight-", "~/").replace("-", "/")
        # Peek first user message for context
        first_user = ""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    if e.get("role") == "user" or (isinstance(e.get("message"), dict) and e["message"].get("role") == "user"):
                        c = e.get("content") or (e.get("message") or {}).get("content") or ""
                        if isinstance(c, list):
                            c = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
                        first_user = str(c)[:80]
                        break
        except Exception:
            pass
        out.append({
            "agent": "pi",
            "id": os.path.basename(path)[:36],
            "title": first_user or label,
            "workdir": label,
            "live": (time.time() - mtime) < 300,  # active in last 5 min
            "last_activity": _ago(mtime),
        })
    return out


# ── PRIME ────────────────────────────────────────────────────────────────────

def prime_sessions(limit=6):
    """Recent Prime agent sessions."""
    if not os.path.isdir(PRIME_SESSIONS):
        return []
    files = []
    for root, _, names in os.walk(PRIME_SESSIONS):
        for n in names:
            if n.endswith((".jsonl", ".json")):
                p = os.path.join(root, n)
                files.append((os.path.getmtime(p), p))
    files.sort(reverse=True)
    out = []
    for mtime, path in files[:limit]:
        out.append({
            "agent": "prime",
            "id": os.path.basename(path)[:36],
            "title": os.path.basename(path),
            "live": (time.time() - mtime) < 300,
            "last_activity": _ago(mtime),
        })
    return out


# ── RUNNING SERVICES + GPU ───────────────────────────────────────────────────

def running_services():
    """Starlight/Moonlight systemd services that are active right now."""
    svcs = ["moonlight-tts", "starlight-voice-loop", "starlight-asr",
            "starlight-llm", "starlight-engine", "pi-telegram", "kokoro-tts"]
    out = []
    for s in svcs:
        rc, state = _run(f"systemctl --user is-active {s} 2>/dev/null")
        out.append({"service": s, "state": state or "unknown"})
    return out


def gpu_snapshot():
    rc, out = _run("nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits")
    if rc != 0 or not out:
        return None
    used, total, util = [x.strip() for x in out.split(",")[:3]]
    return {"vram_used_mb": int(used), "vram_total_mb": int(total), "util_pct": int(util)}


# ── UNIFIED OVERVIEW ─────────────────────────────────────────────────────────

def overview():
    """Everything at once — for the /agents endpoint + voice 'what's running'."""
    return {
        "hermes": hermes_sessions(limit=6),
        "pi": pi_sessions(limit=4),
        "prime": prime_sessions(limit=4),
        "services": running_services(),
        "gpu": gpu_snapshot(),
        "ts": time.time(),
    }


def overview_speakable():
    """Short spoken summary of what's going on across all agents."""
    ov = overview()
    parts = []
    live_h = [s for s in ov["hermes"] if s["live"]]
    if live_h:
        parts.append(f"Hermes has {len(live_h)} live session" + ("s" if len(live_h) != 1 else "")
                     + ": " + ", ".join(s["title"][:30] for s in live_h[:3]))
    else:
        parts.append("Hermes has no live sessions right now")
    live_p = [s for s in ov["pi"] if s["live"]]
    if live_p:
        parts.append(f"Pi is active in {live_p[0]['workdir']}")
    active_svcs = [s["service"].replace("starlight-", "").replace("moonlight-", "")
                   for s in ov["services"] if s["state"] == "active"]
    parts.append(f"{len(active_svcs)} services running: " + ", ".join(active_svcs[:5]))
    if ov["gpu"]:
        g = ov["gpu"]
        parts.append(f"GPU at {g['vram_used_mb']} of {g['vram_total_mb']} megabytes")
    return ". ".join(parts) + "."


if __name__ == "__main__":
    import sys
    if "speak" in sys.argv:
        print(overview_speakable())
    else:
        print(json.dumps(overview(), indent=1)[:2000])
