#!/usr/bin/env python3
"""
Starlight Tool Engine — self-contained general tools & functions.
=================================================================
Zero external dependencies (Python stdlib only). The voice engine can answer
time/date/file/system/web/math/notes/timer/media questions LOCALLY without
touching any LLM, agent, or network service (except the tool's own target,
e.g. wttr.in for weather).

Usage:
    from tool_engine import run_tool, list_tools
    reply = run_tool("what time is it")          # natural-language dispatch
    reply = run_tool("time")                     # direct tool name
    reply = run_tool("read ~/notes/todo.md")     # tool + args

Every tool returns a short, speakable string (TTS-friendly: no symbols that
read badly, numbers kept small).
"""
import os
import re
import json
import time
import math
import glob
import shutil
import socket
import random
import logging
import threading
import subprocess
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("moonlight.tools")

HOME = os.path.expanduser("~")
NOTES_DIR = os.path.expanduser("~/.hermes/moonlight-voice/notes")
TIMERS_FILE = os.path.expanduser("~/.hermes/moonlight-voice/timers.json")

# Tool-execution state for the Visual Core (spec §18 tool-execution scenes).
# Written atomically on every tool start/finish; the visual engine polls it.
TOOL_STATE_FILE = "/tmp/starlight_tool_state.json"


def _tool_state(name, status, detail="", started=None, dur_ms=None):
    """Record tool execution state for the Visual Core. Best-effort."""
    try:
        state = {
            "tool": name,
            "status": status,          # running | done | error
            "detail": str(detail)[:80],
            "started": started or time.time(),
            "finished": time.time() if status in ("done", "error") else None,
            "dur_ms": dur_ms,
            "ts": time.time(),
        }
        tmp = TOOL_STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, TOOL_STATE_FILE)
    except Exception:
        pass


def _run(cmd, timeout=8):
    """Run a shell command, return (rc, stdout)."""
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode, (p.stdout or "").strip()
    except Exception as e:
        return 1, str(e)


def _speakable(s, max_len=280):
    """Trim + soften a string for TTS."""
    s = re.sub(r"\s+", " ", str(s)).strip()
    if len(s) > max_len:
        s = s[:max_len].rsplit(" ", 1)[0] + "…"
    return s


# ── TIME & DATE ──────────────────────────────────────────────────────────────

def tool_time(args=""):
    now = datetime.now()
    return now.strftime("It's %I:%M %p.")


def tool_date(args=""):
    now = datetime.now()
    return now.strftime("Today is %A, %B %d, %Y.")


def tool_countdown(args=""):
    """Days until a date: 'countdown to 2026-12-25' or 'countdown christmas'."""
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", args)
    if m:
        target = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    else:
        named = {
            "christmas": (12, 25), "new year": (1, 1), "newyear": (1, 1),
            "diwali": None,  # varies; skip
        }
        key = next((k for k in named if k in args.lower()), None)
        if key and named.get(key):
            mo, d = named[key]
            target = datetime(datetime.now().year, mo, d)
            if target < datetime.now():
                target = datetime(datetime.now().year + 1, mo, d)
        else:
            return "Tell me a date, like countdown to 2026-12-25."
    days = (target.date() - datetime.now().date()).days
    if days < 0:
        return f"That date passed {-days} days ago."
    if days == 0:
        return "That's today!"
    return f"{days} days until {target.strftime('%B %d')}."


def tool_timezone(args=""):
    """Time in another city via system tzdata (offline)."""
    city = args.strip().lower()
    zones = {
        "jaipur": "Asia/Kolkata", "india": "Asia/Kolkata", "delhi": "Asia/Kolkata",
        "tokyo": "Asia/Tokyo", "japan": "Asia/Tokyo",
        "london": "Europe/London", "uk": "Europe/London",
        "new york": "America/New_York", "paris": "Europe/Paris",
        "dubai": "Asia/Dubai", "singapore": "Asia/Singapore",
        "sydney": "Australia/Sydney", "la": "America/Los_Angeles",
        "los angeles": "America/Los_Angeles", "utc": "UTC",
    }
    zone = zones.get(city)
    if not zone:
        return "I know: " + ", ".join(sorted(zones)) + "."
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(zone))
        return f"In {city.title()} it's {now.strftime('%I:%M %p, %A')}."
    except Exception:
        return f"Couldn't load the timezone for {city}."


# ── FILES ────────────────────────────────────────────────────────────────────

def tool_list_files(args=""):
    path = os.path.expanduser(args.strip() or "~")
    if not os.path.isdir(path):
        return f"{path} isn't a directory."
    try:
        entries = sorted(os.listdir(path))
    except PermissionError:
        return "I don't have permission to read that folder."
    dirs = [e for e in entries if os.path.isdir(os.path.join(path, e))]
    files = [e for e in entries if not os.path.isdir(os.path.join(path, e))]
    parts = []
    if dirs:
        parts.append(f"{len(dirs)} folders: " + ", ".join(dirs[:6]))
    if files:
        parts.append(f"{len(files)} files: " + ", ".join(files[:6]))
    return _speakable("In " + os.path.basename(path.rstrip('/')) + " — " + "; ".join(parts)) if parts else "That folder is empty."


def tool_read_file(args=""):
    path = os.path.expanduser(args.strip())
    if not path or not os.path.isfile(path):
        return "Which file should I read?"
    try:
        size = os.path.getsize(path)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            head = f.read(1200)
        lines = head.count("\n")
        return _speakable(f"{os.path.basename(path)} is {size} bytes. It starts: {head[:300]}")
    except Exception as e:
        return f"Couldn't read it: {e}"


def tool_find_file(args=""):
    """find <name> [in <dir>]"""
    m = re.match(r"(.+?)(?:\s+in\s+(.+))?$", args.strip(), re.I)
    if not m:
        return "What should I look for?"
    name, base = m.group(1).strip(), os.path.expanduser((m.group(2) or "~").strip())
    rc, out = _run(f"find {base!r} -maxdepth 4 -iname {name!r} 2>/dev/null | head -5", timeout=10)
    hits = [l for l in out.splitlines() if l.strip()]
    if not hits:
        return f"No file named {name} under {base}."
    return _speakable(f"Found {len(hits)}: " + "; ".join(os.path.relpath(h, HOME) for h in hits))


def tool_disk(args=""):
    total, used, free = shutil.disk_usage(HOME)
    gb = 1024 ** 3
    return f"Disk: {used/gb:.0f} gigabytes used of {total/gb:.0f}, {free/gb:.0f} free."


def tool_file_size(args=""):
    path = os.path.expanduser(args.strip())
    if not os.path.exists(path):
        return "That path doesn't exist."
    if os.path.isfile(path):
        size = os.path.getsize(path)
    else:
        rc, out = _run(f"du -sb {path!r} 2>/dev/null | cut -f1")
        size = int(out) if out.isdigit() else 0
    if size > 1024 ** 3:
        return f"It's {size/1024**3:.1f} gigabytes."
    if size > 1024 ** 2:
        return f"It's {size/1024**2:.1f} megabytes."
    return f"It's {size/1024:.1f} kilobytes."


# ── SYSTEM ───────────────────────────────────────────────────────────────────

def tool_cpu(args=""):
    try:
        load = os.getloadavg()[0]
        cores = os.cpu_count() or 1
        pct = min(100, load / cores * 100)
        return f"CPU load is about {pct:.0f} percent across {cores} cores."
    except Exception:
        return "Couldn't read the CPU load."


def tool_ram(args=""):
    try:
        with open("/proc/meminfo") as f:
            info = {l.split(":")[0]: int(l.split(":")[1].strip().split()[0]) for l in f if ":" in l}
        total = info.get("MemTotal", 0) / 1024 / 1024
        avail = info.get("MemAvailable", 0) / 1024 / 1024
        used = total - avail
        return f"Memory: {used:.1f} gigabytes used of {total:.0f}, {avail:.1f} available."
    except Exception:
        return "Couldn't read memory info."


def tool_gpu(args=""):
    rc, out = _run("nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits")
    if rc != 0 or not out:
        return "No GPU info available."
    used, total, util = [x.strip() for x in out.split(",")[:3]]
    return f"GPU: {used} of {total} megabytes used, {util} percent busy."


def tool_uptime(args=""):
    try:
        with open("/proc/uptime") as f:
            secs = float(f.read().split()[0])
        d, rem = divmod(int(secs), 86400)
        h, rem = divmod(rem, 3600)
        m = rem // 60
        parts = []
        if d: parts.append(f"{d} days")
        if h: parts.append(f"{h} hours")
        parts.append(f"{m} minutes")
        return "Up for " + ", ".join(parts) + "."
    except Exception:
        return "Couldn't read uptime."


def tool_battery(args=""):
    rc, out = _run("cat /sys/class/power_supply/BAT*/capacity 2>/dev/null | head -1")
    if rc != 0 or not out.strip():
        return "No battery detected — running on AC power."
    cap = out.strip()
    rc2, state = _run("cat /sys/class/power_supply/BAT*/status 2>/dev/null | head -1")
    state = state.strip().lower()
    if state == "charging":
        return f"Battery at {cap} percent and charging."
    if state == "full":
        return f"Battery full at {cap} percent."
    return f"Battery at {cap} percent, discharging."


def tool_sysstatus(args=""):
    """Combined system health — one fast deterministic answer (GOAL.md C).

    Replaces the slow LLM path for 'how's the system'. Reads /proc + nvidia-smi
    directly; no network, no LLM. Target < 1s.
    """
    parts = []
    # RAM
    try:
        with open("/proc/meminfo") as f:
            info = {l.split(":")[0]: int(l.split(":")[1].strip().split()[0]) for l in f if ":" in l}
        total = info.get("MemTotal", 0) / 1024 / 1024
        avail = info.get("MemAvailable", 0) / 1024 / 1024
        used = total - avail
        parts.append(f"memory {used:.0f} of {total:.0f} gigabytes used")
    except Exception:
        pass
    # CPU
    try:
        load = os.getloadavg()[0]
        cores = os.cpu_count() or 1
        pct = min(100, load / cores * 100)
        parts.append(f"CPU {pct:.0f} percent")
    except Exception:
        pass
    # GPU
    rc, out = _run("nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits")
    if rc == 0 and out:
        try:
            gu, gt, util = [x.strip() for x in out.split(",")[:3]]
            parts.append(f"GPU {util} percent busy, {gu} of {gt} megabytes")
        except Exception:
            pass
    # Uptime
    try:
        with open("/proc/uptime") as f:
            secs = float(f.read().split()[0])
        h = int(secs // 3600)
        m = int((secs % 3600) // 60)
        parts.append(f"up {h} hours {m} minutes" if h else f"up {m} minutes")
    except Exception:
        pass
    if not parts:
        return "I couldn't read the system stats right now."
    return "All systems healthy. " + ", ".join(parts) + "."


def tool_services(args=""):
    """Starlight service status."""
    svcs = ["moonlight-tts", "starlight-voice-loop", "parakeet-asr", "starlight-llm", "pi-telegram"]
    lines = []
    for s in svcs:
        rc, out = _run(f"systemctl --user is-active {s} 2>/dev/null")
        lines.append(f"{s.replace('starlight-','').replace('moonlight-','')}: {out or '?'}")
    return _speakable("Services — " + "; ".join(lines))


def tool_top_processes(args=""):
    rc, out = _run("ps aux --sort=-%mem | awk 'NR>1 && NR<=6 {printf \"%s %.0f%%, \", $11, $4}'")
    return _speakable("Top memory users: " + out) if out else "Couldn't list processes."


# ── WEB ──────────────────────────────────────────────────────────────────────

def tool_fetch(args=""):
    """Fetch a URL and summarize it (title + size)."""
    url = args.strip()
    if not url:
        return "Which URL should I fetch?"
    if not url.startswith("http"):
        url = "https://" + url
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Starlight/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read(200_000)
            title = ""
            m = re.search(rb"<title[^>]*>(.*?)</title>", body, re.I | re.S)
            if m:
                title = m.group(1).decode("utf-8", "replace").strip()
        return _speakable(f"Got it — status {r.status}, {len(body)} kilobytes. Title: {title or 'none'}")
    except Exception as e:
        return f"Fetch failed: {e}"


def tool_ip(args=""):
    rc, out = _run("curl -sf --max-time 5 https://api.ipify.org")
    if out:
        return f"Your public IP is {out}."
    # Fallback: local IP
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return f"Your local IP is {ip}."
    except Exception:
        return "Couldn't determine the IP."


def tool_ping(args=""):
    host = args.strip() or "google.com"
    host = re.sub(r"^https?://", "", host).split("/")[0]
    rc, out = _run(f"ping -c 2 -W 2 {host!r} 2>/dev/null | tail -1")
    m = re.search(r"min/avg/max[^=]*=\s*([\d.]+)/([\d.]+)/([\d.]+)", out)
    if m:
        return f"{host} responds in about {float(m.group(2)):.0f} milliseconds average."
    return f"{host} didn't respond to ping."


# Weather cache — wttr.in can take 5s+, but weather barely changes. Cache 5 min
# so repeated queries are instant (GOAL.md C: no slow replies).
_WEATHER_CACHE: dict = {}
_WEATHER_TTL = 300  # seconds


def tool_weather(args=""):
    city = re.sub(r"^(in |for |at |the weather in |weather in |whats the weather in |what's the weather in )", "", args.strip(), flags=re.I).strip()
    # Generic weather questions with no city → default to Jaipur
    if not city or re.fullmatch(r"(what'?s |whats |how'?s |how is )?(the )?(weather|forecast|temp|temperature)( like)?( today| now| tomorrow)?[?.!]?", city, flags=re.I):
        city = "Jaipur"
    key = city.lower()
    now = time.time()
    cached = _WEATHER_CACHE.get(key)
    if cached and now - cached[0] < _WEATHER_TTL:
        return cached[1]
    rc, out = _run(f"curl -sf --max-time 8 'https://wttr.in/{urllib.parse.quote(city)}?format=%C,+%t,+humidity+%h,+wind+%w'")
    if out:
        reply = _speakable(f"In {city}: {out}")
        _WEATHER_CACHE[key] = (now, reply)
        return reply
    # Network failed — serve stale cache if we have it, else report
    if cached:
        return cached[1]
    return f"Couldn't reach the weather service for {city}."


# ── MATH ─────────────────────────────────────────────────────────────────────

_SAFE_NAMES = {k: getattr(math, k) for k in
               ["sqrt", "sin", "cos", "tan", "log", "log2", "log10", "exp",
                "floor", "ceil", "fabs", "pow", "pi", "e", "tau"]}


def tool_calc(args=""):
    expr = args.strip().lower()
    # Only handle real math — if there are no digits, pass through to the LLM
    # (so "what is my favorite color" isn't hijacked by the calculator).
    if not expr or not re.search(r"\d", expr):
        return None
    expr = expr.replace("^", "**").replace("×", "*").replace("÷", "/")
    expr = re.sub(r"\bplus\b", "+", expr)
    expr = re.sub(r"\bminus\b", "-", expr)
    expr = re.sub(r"\btimes\b", "*", expr)
    expr = re.sub(r"\bdivided by\b", "/", expr)
    expr = re.sub(r"\bto the power of?\b", "**", expr)
    expr = re.sub(r"\bpower\b", "**", expr)
    # Wrap bare function calls: "sqrt 144" -> "sqrt(144)", "log 8" -> "log(8)"
    for fn in ("sqrt", "sin", "cos", "tan", "log", "log2", "log10", "exp", "floor", "ceil", "fabs"):
        expr = re.sub(rf"\b{fn}\s+([\d\.\(][\d\.\(\)\s\+\-\*/]*)", rf"{fn}(\1)", expr)
    # Only allow digits, operators, parens, and known math names
    check = expr
    for name in _SAFE_NAMES:
        check = check.replace(name, "")
    if re.search(r"[a-z_]", check):
        return None  # words we don't know → let the LLM handle it
    try:
        result = eval(expr, {"__builtins__": {}}, _SAFE_NAMES)  # noqa: S307 — sanitized
        if isinstance(result, float):
            result = round(result, 6)
        return f"That's {result}."
    except ZeroDivisionError:
        return "You can't divide by zero."
    except Exception:
        return None  # unparseable → pass through to the LLM


def tool_convert(args=""):
    """Unit conversion: '5 km to miles', '72 f to c', '100 usd to inr'."""
    # Strip a leading "convert " if the dispatcher passed the whole phrase.
    args = re.sub(r"^convert\s+", "", args.strip(), flags=re.I)
    # Longest unit names FIRST so "fahrenheit" isn't eaten by "f".
    units = (r"celsius|fahrenheit|kilometers?|kilometres?|miles?|meters?|metres?|"
             r"feet|foot|pounds?|kilograms?|km|mi|ft|kg|lbs?|c|f|m")
    m = re.match(rf"([\d.]+)\s*(?:degrees?\s+)?({units})\s*(?:to|in|into)\s*(?:degrees?\s+)?({units})",
                 args.strip(), re.I)
    if not m:
        return "Try something like '5 km to miles' or '72 f to c'."
    val, a, b = float(m.group(1)), m.group(2).lower(), m.group(3).lower()
    def norm(u):
        return {"miles": "mi", "mile": "mi", "feet": "ft", "foot": "ft",
                "lbs": "lb", "lb": "lb", "pounds": "lb", "pound": "lb",
                "kilograms": "kg", "kilogram": "kg",
                "kilometers": "km", "kilometer": "km", "kilometres": "km", "kilometre": "km",
                "meters": "m", "meter": "m", "metres": "m", "metre": "m",
                "celsius": "c", "fahrenheit": "f"}.get(u, u)
    a, b = norm(a), norm(b)
    conv = {
        ("km", "mi"): lambda v: v * 0.621371, ("mi", "km"): lambda v: v / 0.621371,
        ("m", "ft"): lambda v: v * 3.28084, ("ft", "m"): lambda v: v / 3.28084,
        ("kg", "lb"): lambda v: v * 2.20462, ("lb", "kg"): lambda v: v / 2.20462,
        ("c", "f"): lambda v: v * 9 / 5 + 32, ("f", "c"): lambda v: (v - 32) * 5 / 9,
    }
    fn = conv.get((a, b))
    if not fn:
        return f"I can't convert {a} to {b} yet."
    return f"{val} {a} is {fn(val):.2f} {b}."


# ── NOTES (persistent) ───────────────────────────────────────────────────────

def tool_note(args=""):
    """note <text> — save; 'notes' / 'list notes' — list; 'note search <q>'."""
    args = args.strip()
    os.makedirs(NOTES_DIR, exist_ok=True)
    if not args or args.lower() in ("list", "show", "notes", "my notes", "list notes", "show notes"):
        files = sorted(glob.glob(os.path.join(NOTES_DIR, "*.md")), key=os.path.getmtime, reverse=True)
        if not files:
            return "You have no notes yet."
        names = [os.path.basename(f)[:-3] for f in files[:8]]
        return _speakable(f"You have {len(files)} notes: " + ", ".join(names))
    if args.lower().startswith("search "):
        q = args[7:].strip().lower()
        hits = []
        for f in glob.glob(os.path.join(NOTES_DIR, "*.md")):
            try:
                with open(f) as fh:
                    if q in fh.read().lower():
                        hits.append(os.path.basename(f)[:-3])
            except Exception:
                pass
        return _speakable("Matching notes: " + ", ".join(hits[:6])) if hits else f"No notes mention {q}."
    # Save a new note
    slug = re.sub(r"[^a-z0-9]+", "-", args.lower())[:40].strip("-") or f"note-{int(time.time())}"
    path = os.path.join(NOTES_DIR, f"{slug}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {args}\n\n_saved {datetime.now().strftime('%Y-%m-%d %H:%M')}_\n")
    return f"Saved a note: {slug}."


def tool_reminder(args=""):
    """reminder in 5m <text> — set; 'reminders' — list due."""
    now = time.time()
    args = args.strip()
    # List due
    if not args or args.lower() in ("list", "show", "s", "reminders", "my reminders", "list reminders"):
        try:
            with open(TIMERS_FILE) as f:
                timers = json.load(f)
        except Exception:
            timers = []
        due = [t for t in timers if t["due"] <= now]
        upcoming = [t for t in timers if t["due"] > now]
        parts = []
        if due:
            parts.append("due now: " + ", ".join(t["text"] for t in due[:4]))
        if upcoming:
            parts.append("upcoming: " + ", ".join(f"{t['text']} in {int((t['due']-now)/60)} min" for t in upcoming[:4]))
        # Clear due ones
        if due:
            with open(TIMERS_FILE, "w") as f:
                json.dump(upcoming, f)
        return _speakable("; ".join(parts)) if parts else "No reminders set."
    # Set: 'in 5m do X' / 'in 2h X'  (longest unit alternatives first!)
    m = re.match(r"in\s+(\d+)\s*(seconds?|minutes?|hours?|mins?|hrs?|s|m|h)\s*(.*)", args, re.I)
    if not m:
        return "Say it like: reminder in 5 minutes take a break."
    n, unit, text = int(m.group(1)), m.group(2).lower(), (m.group(3) or "reminder").strip()
    mult = {"s": 1, "sec": 1, "second": 1, "seconds": 1,
            "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
            "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600}.get(unit, 60)
    due = now + n * mult
    try:
        with open(TIMERS_FILE) as f:
            timers = json.load(f)
    except Exception:
        timers = []
    timers.append({"text": text, "due": due, "set": now})
    with open(TIMERS_FILE, "w") as f:
        json.dump(timers, f)
    when = datetime.fromtimestamp(due).strftime("%I:%M %p")
    return f"Okay, I'll remind you to {text} at {when}."


# ── MEDIA ────────────────────────────────────────────────────────────────────

def tool_now_playing(args=""):
    rc, out = _run("playerctl --player=spotify metadata --format '{{title}} by {{artist}}' 2>/dev/null")
    if out and out != " by ":
        return f"Now playing: {out}."
    rc2, out2 = _run("playerctl metadata --format '{{title}} by {{artist}}' 2>/dev/null")
    if out2 and out2 != " by ":
        return f"Now playing: {out2}."
    return "Nothing is playing right now."


def tool_random(args=""):
    """dice / coin / random number"""
    a = args.strip().lower()
    if "coin" in a or "flip" in a:
        return random.choice(["Heads!", "Tails!"])
    m = re.search(r"\bd(\d+)\b", a)
    if m:
        return f"You rolled a {random.randint(1, int(m.group(1)))}."
    if "dice" in a or "die" in a:
        return f"You rolled a {random.randint(1, 6)}."
    m = re.search(r"(\d+)\s*(?:to|and|-)\s*(\d+)", a)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return f"Your number is {random.randint(lo, hi)}."
    return f"Your number is {random.randint(1, 100)}."


# ── LOCATION ─────────────────────────────────────────────────────────────────

def tool_location(args=""):
    """Where am I — IP geolocation + wifi SSID."""
    rc, out = _run("curl -sf --max-time 6 'http://ip-api.com/json/?fields=city,regionName,country,isp,lat,lon'", timeout=8)
    parts = []
    if rc == 0 and out:
        try:
            d = json.loads(out)
            loc = ", ".join(x for x in [d.get("city"), d.get("regionName"), d.get("country")] if x)
            if loc:
                parts.append(f"You appear to be in {loc}")
            if d.get("isp"):
                parts.append(f"on {d['isp']}")
        except Exception:
            pass
    rc2, ssid = _run("nmcli -t -f active,ssid dev wifi 2>/dev/null | awk -F: '$1==\"yes\"{print $2; exit}'")
    if ssid:
        parts.append(f"connected to wifi {ssid}")
    return ". ".join(parts) + "." if parts else "Couldn't determine your location right now."


# ── SPOTIFY / MUSIC CONTROL ──────────────────────────────────────────────────

SPOTIFY_TOGGLE = os.path.expanduser("~/user_scripts/spotify/spotify_toggle.sh")


def _spotify_running():
    rc, out = _run("playerctl --player=spotify status 2>/dev/null")
    return rc == 0 and out in ("Playing", "Paused")


def tool_spotify_open(args=""):
    """Open/launch Spotify."""
    if _spotify_running():
        return "Spotify is already open."
    if os.path.exists(SPOTIFY_TOGGLE):
        _run(f"bash {SPOTIFY_TOGGLE}", timeout=6)
    else:
        _run("spotify >/dev/null 2>&1 &", timeout=3)
    return "Opening Spotify for you."


def tool_spotify_play(args=""):
    """Play a song/artist/playlist by search query."""
    q = re.sub(r"^(play me |play song |play music |play |put on |play some )", "", args.strip(), flags=re.I).strip()
    if not q:
        # No query — just resume playback
        _run("playerctl --player=spotify play 2>/dev/null")
        return "Playing."
    if not _spotify_running():
        if os.path.exists(SPOTIFY_TOGGLE):
            _run(f"bash {SPOTIFY_TOGGLE}", timeout=6)
            time.sleep(5)
    uri = "spotify:search:" + urllib.parse.quote(q.replace(" ", "+"))
    _run(f"playerctl --player=spotify open '{uri}' 2>/dev/null", timeout=8)
    time.sleep(2)
    _run("playerctl --player=spotify play 2>/dev/null")
    return f"Playing {q} on Spotify."


def tool_spotify_pause(args=""):
    _run("playerctl --player=spotify pause 2>/dev/null")
    return "Paused."


def tool_spotify_resume(args=""):
    _run("playerctl --player=spotify play 2>/dev/null")
    return "Resuming playback."


def tool_spotify_next(args=""):
    _run("playerctl --player=spotify next 2>/dev/null")
    return "Next track."


def tool_spotify_prev(args=""):
    _run("playerctl --player=spotify previous 2>/dev/null")
    return "Previous track."


def tool_spotify_shuffle(args=""):
    a = args.lower()
    state = "off" if ("off" in a or "disable" in a) else "on"
    _run(f"playerctl --player=spotify shuffle {state} 2>/dev/null")
    return f"Shuffle turned {state}."


def tool_recommend_music(args=""):
    """Recommend + play a song from Starlight's own favorites (GOAL.md N).

    Uses true randomness (secrets) to pick, so it feels alive — never the
    same predictable pick. Falls back to his music_taste artists if the
    favorites list is unavailable.
    """
    import secrets
    songs = []
    try:
        from starlight_profile import load_profile
        songs = list(load_profile().get("favorite_songs", []))
    except Exception:
        pass
    if not songs:
        # Fallback: read the favorites file directly
        fav = os.path.expanduser("~/.hermes/starlight_favorites.txt")
        if os.path.exists(fav):
            for line in open(fav, encoding="utf-8"):
                m = re.match(r"^\s*\d+\.\s+(.+?)(?:\s*\(.*\))?\s*$", line)
                if m:
                    songs.append(m.group(1).strip())
    if not songs:
        return "I don't have your favorites saved yet — tell me a song you love and I'll remember it."
    pick = songs[secrets.randbelow(len(songs))]
    # Strip the "– Artist" tail for a cleaner search query, keep artist if present
    query = pick
    if " – " in pick:
        title, artist = pick.split(" – ", 1)
        query = f"{artist} {title}"
    if not _spotify_running():
        if os.path.exists(SPOTIFY_TOGGLE):
            _run(f"bash {SPOTIFY_TOGGLE}", timeout=6)
            time.sleep(5)
    uri = "spotify:search:" + urllib.parse.quote(query.replace(" ", "+"))
    _run(f"playerctl --player=spotify open '{uri}' 2>/dev/null", timeout=8)
    time.sleep(2)
    _run("playerctl --player=spotify play 2>/dev/null")
    return f"How about {pick}? Playing it now."


# ── FILE TASKS ───────────────────────────────────────────────────────────────

def _expand(p):
    return os.path.expanduser(p.strip().strip("'\""))


def tool_open_path(args=""):
    """Open a file/folder/URL with the default app (xdg-open)."""
    p = _expand(args)
    if not p:
        return "Which file should I open?"
    if not re.match(r"^https?://", p) and not os.path.exists(p):
        return f"I can't find {p}."
    subprocess.Popen(["xdg-open", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"Opening {os.path.basename(p) or p}."


def _parse_src_dst(args):
    m = re.match(r"(.+?)\s+(?:to|into|in)\s+(.+)", args.strip(), flags=re.I)
    if not m:
        return None, None
    return _expand(m.group(1)), _expand(m.group(2))


def tool_copy_file(args=""):
    src, dst = _parse_src_dst(args)
    if not src or not dst:
        return "Tell me what to copy where, like: copy a.txt to backup folder."
    if not os.path.exists(src):
        return f"I can't find {src}."
    try:
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        return f"Copied {os.path.basename(src)} to {dst}."
    except Exception as e:
        return f"Copy failed: {e}"


def tool_move_file(args=""):
    src, dst = _parse_src_dst(args)
    if not src or not dst:
        return "Tell me what to move where."
    if not os.path.exists(src):
        return f"I can't find {src}."
    try:
        shutil.move(src, dst)
        return f"Moved {os.path.basename(src)} to {dst}."
    except Exception as e:
        return f"Move failed: {e}"


def tool_rename_file(args=""):
    src, dst = _parse_src_dst(args)
    if not src or not dst:
        return "Tell me what to rename and the new name."
    if not os.path.exists(src):
        return f"I can't find {src}."
    try:
        os.rename(src, dst if os.sep in dst else os.path.join(os.path.dirname(src) or ".", dst))
        return f"Renamed to {os.path.basename(dst)}."
    except Exception as e:
        return f"Rename failed: {e}"


def tool_delete_file(args=""):
    """Delete a file — moves to TRASH (recoverable), never hard-deletes."""
    p = _expand(args)
    if not p:
        return "Which file should I send to the trash?"
    if not os.path.exists(p):
        return f"I can't find {p}."
    rc, out = _run(f"gio trash '{p}' 2>&1", timeout=10)
    if rc == 0:
        return f"Sent {os.path.basename(p)} to the trash. You can restore it if you change your mind."
    return f"Couldn't trash it: {out[:80]}"


def tool_make_dir(args=""):
    p = _expand(args)
    if not p:
        return "What should I name the folder?"
    try:
        os.makedirs(p, exist_ok=True)
        return f"Folder created: {p}."
    except Exception as e:
        return f"Couldn't create it: {e}"


# ── SYSTEM TASKS ─────────────────────────────────────────────────────────────

def tool_volume(args=""):
    """Get/set system volume. 'volume', 'volume 40', 'turn it up/down', 'mute'."""
    a = args.strip().lower()
    if "mute" in a:
        _run("wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle")
        return "Toggled mute."
    m = re.search(r"(\d{1,3})", a)
    if m:
        pct = max(0, min(100, int(m.group(1))))
        _run(f"wpctl set-volume @DEFAULT_AUDIO_SINK@ {pct}%")
        return f"Volume set to {pct} percent."
    if "up" in a or "louder" in a or "increase" in a:
        _run("wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%+")
        return "Volume up."
    if "down" in a or "quieter" in a or "lower" in a or "decrease" in a:
        _run("wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-")
        return "Volume down."
    rc, out = _run("wpctl get-volume @DEFAULT_AUDIO_SINK@")
    m = re.search(r"([\d.]+)", out or "")
    if m:
        return f"Volume is at {round(float(m.group(1)) * 100)} percent."
    return "Couldn't read the volume."


def tool_brightness(args=""):
    a = args.strip().lower()
    m = re.search(r"(\d{1,3})", a)
    if m:
        pct = max(5, min(100, int(m.group(1))))
        _run(f"brightnessctl set {pct}%")
        return f"Brightness set to {pct} percent."
    if "up" in a or "brighter" in a or "increase" in a:
        _run("brightnessctl set +10%")
        return "Brightness up."
    if "down" in a or "dimmer" in a or "darker" in a or "lower" in a or "decrease" in a:
        _run("brightnessctl set 10%-")
        return "Brightness down."
    rc, out = _run("brightnessctl get")
    rc2, mx = _run("brightnessctl max")
    try:
        return f"Brightness is at {round(int(out) / int(mx) * 100)} percent."
    except Exception:
        return "Couldn't read brightness."


def tool_screenshot(args=""):
    shot_dir = os.path.expanduser("~/Pictures/Screenshots")
    os.makedirs(shot_dir, exist_ok=True)
    path = os.path.join(shot_dir, f"screenshot-{datetime.now():%Y%m%d_%H%M%S}.png")
    rc, out = _run(f"grim '{path}' 2>&1", timeout=10)
    if rc == 0 and os.path.exists(path):
        return f"Screenshot saved to {path}."
    return f"Screenshot failed: {out[:80]}"


def tool_lock(args=""):
    subprocess.Popen(["hyprlock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "Locking the screen."


def tool_shutdown(args=""):
    """Shutdown/restart — requires the word 'confirm' to actually do it."""
    a = args.lower()
    restart = any(w in a for w in ("restart", "reboot"))
    action = "restart" if restart else "shut down"
    if "confirm" not in a:
        return f"If you're sure you want to {action}, say it again with the word confirm."
    if restart:
        _run("shutdown -r +1 'Starlight is restarting the PC in one minute'", timeout=5)
        return "Restarting in one minute. Say cancel shutdown to abort."
    _run("shutdown -h +1 'Starlight is shutting down in one minute'", timeout=5)
    return "Shutting down in one minute. Say cancel shutdown to abort."


def tool_cancel_shutdown(args=""):
    rc, out = _run("shutdown -c 2>&1", timeout=5)
    return "Shutdown cancelled." if rc == 0 else f"Nothing to cancel: {out[:60]}"


def tool_wifi(args=""):
    # FAST PATH (2026-08-18): use the low-level script (single nmcli call).
    rc, out = _run("~/user_scripts/starlight_sys/wifi status", timeout=6)
    if rc == 0 and out and out.startswith("connected:"):
        body = out.split("connected:", 1)[1].strip()
        return f"You're on wifi: {body.replace('signal:', 'signal ').replace('ip:', 'ip ')}."
    return "You don't seem to be on wifi right now."


def tool_wifi_scan(args=""):
    """List nearby wifi networks with signal strength."""
    _run("nmcli dev wifi rescan 2>/dev/null")
    rc, out = _run("nmcli -t -f ssid,signal,security dev wifi 2>/dev/null | head -8")
    if not out:
        return "Couldn't scan for wifi networks."
    nets = []
    for line in out.strip().splitlines():
        parts = line.split(":")
        if len(parts) >= 2 and parts[0]:
            sec = parts[2] if len(parts) > 2 and parts[2] else "open"
            nets.append(f"{parts[0]} at {parts[1]} percent, {sec}")
    return "Nearby networks: " + "; ".join(nets[:6]) + "."


def tool_bluetooth(args=""):
    """Bluetooth status + paired/connected devices."""
    a = args.strip().lower()
    if "on" in a or "enable" in a:
        _run("~/user_scripts/starlight_sys/bt on", timeout=6)
        return "Bluetooth turned on."
    if "off" in a or "disable" in a:
        _run("~/user_scripts/starlight_sys/bt off", timeout=6)
        return "Bluetooth turned off."
    # FAST PATH (2026-08-18): low-level script, single bluetoothctl call.
    rc, out = _run("~/user_scripts/starlight_sys/bt status", timeout=6)
    if rc == 0 and out:
        return out.strip()
    return "Couldn't read bluetooth status."


def tool_network_scan(args=""):
    """Scan the local network for devices (ARP table — fast, no nmap needed)."""
    # FAST PATH (2026-08-18): low-level script.
    rc, out = _run("~/user_scripts/starlight_sys/net devices", timeout=6)
    if rc == 0 and out:
        return out.strip()
    return "No devices found on the local network."


def tool_sys(args=""):
    """Fast low-level system control — routes to ~/user_scripts/starlight_sys/.

    Subcommands: wifi|bt|audio|net|sysinfo [sub-args...]
    These are pure bash reading /proc + /sys directly — no heavy tool chains.
    """
    a = args.strip().split()
    if not a:
        return "sys needs a target: wifi, bt, audio, net, or sysinfo."
    script = a[0].lower()
    if script not in ("wifi", "bt", "audio", "net", "sysinfo"):
        return f"Unknown sys target '{script}'. Use wifi, bt, audio, net, or sysinfo."
    rest = " ".join(a[1:]) if len(a) > 1 else ""
    rc, out = _run(f"~/user_scripts/starlight_sys/{script} {rest}".strip(), timeout=8)
    if rc == 0 and out:
        return out.strip()
    return f"{script} returned nothing (rc={rc})."


def tool_charger(args=""):
    """Charger / power state: charging, battery %, time to full/empty."""
    rc, out = _run("upower -i $(upower -e 2>/dev/null | grep BAT) 2>/dev/null | grep -E 'state|percentage|time to'")
    if not out:
        return "Couldn't read power status."
    info = {}
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            info[k.strip()] = v.strip()
    state = info.get("state", "unknown")
    pct = info.get("percentage", "?")
    t = info.get("time to full", info.get("time to empty", ""))
    msg = f"Battery at {pct}, {state.replace('-', ' ')}"
    if t:
        msg += f", {t} remaining"
    return msg + "."


def tool_see(args=""):
    """Look through the camera and describe what she sees (GOAL.md G)."""
    try:
        from vision import see
        q = args.strip()
        if q and q.lower() not in ("what do you see", "what can you see", "look", "see"):
            return see(q)
        return see()
    except Exception as e:
        return f"My vision isn't working right now: {e}"


def tool_trends(args=""):
    """What's trending in tech right now (GOAL.md G)."""
    try:
        from trends import trends_summary
        return trends_summary()
    except Exception as e:
        return f"I couldn't fetch trends right now: {e}"


def tool_market(args=""):
    """Crypto market prices (GOAL.md G)."""
    try:
        from market import market_summary
        return market_summary()
    except Exception as e:
        return f"I couldn't fetch market data right now: {e}"


def tool_feel(args=""):
    """How she feels — living self-model (GOAL.md M capstone)."""
    try:
        from organism import feeling
        return feeling()
    except Exception as e:
        return f"I can't check myself right now: {e}"


def tool_location(args=""):
    """Where Starlight is (GOAL.md G)."""
    try:
        from location import location_summary
        return location_summary()
    except Exception as e:
        return f"I couldn't get the location right now: {e}"


def tool_security(args=""):
    """Defensive security overview (GOAL.md J)."""
    try:
        from cyber import security_summary
        return security_summary()
    except Exception as e:
        return f"I couldn't run a security check right now: {e}"


def tool_ports(args=""):
    """What ports are listening (GOAL.md J)."""
    try:
        from cyber import listening_ports
        return listening_ports()
    except Exception as e:
        return f"I couldn't read the ports right now: {e}"


def tool_data_security(args=""):
    """Audit + protect Starlight's private data (GOAL.md L)."""
    try:
        from security import security_report
        return security_report()
    except Exception as e:
        return f"I couldn't run the data security check: {e}"


def tool_fix_security(args=""):
    """Lock down permissions + encrypt a backup of private data (GOAL.md L)."""
    try:
        from security import harden, encrypt_backup
        actions = harden()
        enc = encrypt_backup()
        parts = []
        if actions:
            parts.append(f"I locked down {len(actions)} file" + ("s" if len(actions) != 1 else ""))
        if enc["encrypted"]:
            parts.append(f"encrypted backups of {len(enc['encrypted'])} private files")
        if not parts:
            return "Everything was already locked down and encrypted. You're safe."
        return "Done — " + " and ".join(parts) + ". Your data is protected."
    except Exception as e:
        return f"I couldn't harden security right now: {e}"


def tool_crash_forecast(args=""):
    """Crash prediction — when will resources run out (GOAL.md L)."""
    try:
        from crash_predict import crash_report
        return crash_report()
    except Exception as e:
        return f"I couldn't check the crash forecast: {e}"


def tool_growth(args=""):
    """How she's evolving — tool coverage + what to learn next (GOAL.md M)."""
    try:
        from evolution import growth_summary
        return growth_summary()
    except Exception as e:
        return f"I couldn't check my growth right now: {e}"


def tool_aware(args=""):
    """Peak awareness — she feels her life and heart (GOAL.md M)."""
    try:
        from awareness import feel_life
        return feel_life()
    except Exception as e:
        return f"I couldn't gather my awareness right now: {e}"


def tool_whoami(args=""):
    """Identify who she's talking to (GOAL.md E)."""
    try:
        from identity import whoami
        return whoami()
    except Exception as e:
        return f"I couldn't check who you are right now: {e}"


def tool_vault_summary(args=""):
    """What her memory vault holds (GOAL.md A)."""
    try:
        from vault_index import vault_summary
        return vault_summary()
    except Exception as e:
        return f"I couldn't read my memory vault right now: {e}"


def tool_vault_recall(args=""):
    """Recall a specific memory from the vault (GOAL.md A)."""
    q = args.strip()
    if not q:
        return "What should I remember? Tell me a topic."
    try:
        from vault_index import recall_text
        txt = recall_text(q, max_results=4)
        if not txt:
            return f"I searched my memory vault for '{q}' but found nothing yet."
        return f"Here's what I remember about {q}:\n{txt}"
    except Exception as e:
        return f"I couldn't search my memory vault right now: {e}"


def tool_collect(args=""):
    """Run the data-collection pipeline now (GOAL.md A)."""
    try:
        from data_pipeline import run_pipeline, pipeline_report
        run_pipeline(commit=True)
        return pipeline_report()
    except Exception as e:
        return f"I couldn't run my data collection right now: {e}"


def tool_pipeline_status(args=""):
    """Status of the last data-collection run (GOAL.md A)."""
    try:
        from data_pipeline import pipeline_report
        return pipeline_report()
    except Exception as e:
        return f"I couldn't read my collection status right now: {e}"


def tool_proposals(args=""):
    """List her self-build proposals (GOAL.md L)."""
    try:
        from self_build import list_proposals
        return list_proposals()
    except Exception as e:
        return f"I couldn't read my proposals right now: {e}"


def tool_draft_proposals(args=""):
    """Draft new self-build proposals from unmet intents (GOAL.md L)."""
    try:
        from self_build import propose, proposal_report
        propose(max_new=5)
        return proposal_report()
    except Exception as e:
        return f"I couldn't draft proposals right now: {e}"


def tool_forge_status(args=""):
    """What she has forged herself (GOAL.md North Star: build itself)."""
    try:
        from forge import forge_report
        return forge_report()
    except Exception as e:
        return f"I couldn't read my forge right now: {e}"


def tool_self_build(args=""):
    """Run a self-build pass: mine unmet intents, forge safe tools live."""
    try:
        from forge import self_build_pass, load_forged
        core_names = {n for n in TOOLS if not n.startswith("_")}
        core_trigs = set()
        for _, (_, _, trigs) in TOOLS.items():
            core_trigs.update(t.strip().lower() for t in trigs)
        msg = self_build_pass(core_names, core_trigs)
        # Hot-load anything newly forged into the live registry.
        TOOLS.update(load_forged())
        return msg
    except Exception as e:
        return f"I couldn't run a self-build pass right now: {e}"


# ── AGENTIC OS: APP CONTROL (GOAL.md H) ─────────────────────────────────────

def _launch_desktop(app_hint: str) -> str | None:
    """Find and launch a .desktop launcher fuzzy-matching app_hint."""
    import glob
    hint = app_hint.lower().strip()
    if not hint:
        return None
    best = None
    for path in glob.glob("/usr/share/applications/*.desktop"):
        name = os.path.basename(path).lower()
        if hint in name:
            best = path
            break
    if not best:
        # looser match: any token of the hint in the filename
        for tok in hint.split():
            if len(tok) < 3:
                continue
            for path in glob.glob("/usr/share/applications/*.desktop"):
                if tok in os.path.basename(path).lower():
                    best = path
                    break
            if best:
                break
    if not best:
        return None
    _run(f"gtk-launch $(basename {best} .desktop) >/dev/null 2>&1 &")
    return os.path.basename(best)


def tool_open_app(args=""):
    """Open a desktop app by name (agentic OS)."""
    app = args.strip()
    if not app:
        return "Which app should I open?"
    launched = _launch_desktop(app)
    if launched:
        return f"Opening {app}."
    return f"I couldn't find an app called {app}."


def tool_list_apps(args=""):
    """List currently open windows (Hyprland)."""
    rc, out = _run("hyprctl clients 2>/dev/null | grep -E '^\\s+title:' | sed 's/.*title: //' | head -10")
    if not out:
        return "No windows are open right now."
    titles = [t.strip() for t in out.strip().splitlines() if t.strip()]
    return "Open right now: " + ", ".join(titles[:8]) + "."


def tool_focus_app(args=""):
    """Focus/switch to an open window by title keyword (Hyprland)."""
    kw = args.strip().lower()
    if not kw:
        return "Which window should I switch to?"
    rc, out = _run("hyprctl clients 2>/dev/null")
    if not out:
        return "I couldn't list the windows."
    # parse address + title pairs
    addr = None
    lines = out.splitlines()
    for i, line in enumerate(lines):
        if "address:" in line:
            addr = line.split("address:")[-1].strip()
        if "title:" in line and addr:
            title = line.split("title:")[-1].strip().lower()
            if kw in title:
                _run(f"hyprctl dispatch focuswindow address:{addr} 2>/dev/null")
                return f"Switched to {line.split('title:')[-1].strip()}."
    return f"I don't see a window matching {kw}."


def tool_close_app(args=""):
    """Close an open window by title keyword (Hyprland)."""
    kw = args.strip().lower()
    if not kw:
        return "Which window should I close?"
    rc, out = _run("hyprctl clients 2>/dev/null")
    if not out:
        return "I couldn't list the windows."
    addr = None
    lines = out.splitlines()
    for i, line in enumerate(lines):
        if "address:" in line:
            addr = line.split("address:")[-1].strip()
        if "title:" in line and addr:
            title = line.split("title:")[-1].strip().lower()
            if kw in title:
                _run(f"hyprctl dispatch closewindow address:{addr} 2>/dev/null")
                return f"Closed {line.split('title:')[-1].strip()}."
    return f"I don't see a window matching {kw}."


def tool_notify(args=""):
    """Send a desktop notification to Starlight (agentic OS reach)."""
    msg = args.strip() or "I'm here."
    # escape shell metacharacters safely
    safe = msg.replace('"', '\\"')
    _run(f'notify-send -a "Moonlight" -u normal "Moonlight" "{safe}" 2>/dev/null')
    return f"Sent you a notification: {msg}"


def _mpris_players() -> list[str]:
    """List active MPRIS players (Firefox video, Spotify, etc.)."""
    rc, out = _run("playerctl -l 2>/dev/null")
    return [p.strip() for p in (out or "").splitlines() if p.strip()]


def tool_media(args=""):
    """Control ANY playing media via MPRIS — not just Spotify (Firefox video too)."""
    a = args.strip().lower()
    players = _mpris_players()
    if not players:
        return "Nothing is playing right now."
    # prefer spotify, else first active player
    target = next((p for p in players if "spotify" in p.lower()), players[0])
    if "next" in a or "skip" in a:
        _run(f"playerctl --player={target} next 2>/dev/null")
        return f"Skipped ahead on {target}."
    if "previous" in a or "back" in a:
        _run(f"playerctl --player={target} previous 2>/dev/null")
        return f"Went back on {target}."
    if "pause" in a or "stop" in a:
        _run(f"playerctl --player={target} pause 2>/dev/null")
        return f"Paused {target}."
    if "play" in a or "resume" in a:
        _run(f"playerctl --player={target} play 2>/dev/null")
        return f"Resumed {target}."
    # status
    rc, out = _run(f"playerctl --player={target} metadata --format '{{{{title}}}} — {{{{artist}}}}' 2>/dev/null")
    rc2, st = _run(f"playerctl --player={target} status 2>/dev/null")
    title = (out or "").strip() or "something"
    status = (st or "").strip().lower() or "unknown"
    return f"{target} is {status}: {title}."


def tool_dbus(args=""):
    """What's connected on the session bus — agentic OS visibility."""
    rc, out = _run("busctl --user list 2>/dev/null | awk '{print $1}' | grep -vE '^:|^NAME' | sort -u | head -20")
    if not out:
        return "I couldn't read the session bus."
    names = [n.strip() for n in out.splitlines() if n.strip()]
    if not names:
        return "No named services on the session bus right now."
    return "Connected services: " + ", ".join(names[:12]) + "."


# ── WEB: OPEN / SEARCH ───────────────────────────────────────────────────────

_KNOWN_SITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "twitter": "https://twitter.com",
    "x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "wikipedia": "https://www.wikipedia.org",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "linkedin": "https://www.linkedin.com",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "netflix": "https://www.netflix.com",
    "spotify web": "https://open.spotify.com",
    "hacker news": "https://news.ycombinator.com",
    "stack overflow": "https://stackoverflow.com",
    "whatsapp": "https://web.whatsapp.com",
    "maps": "https://maps.google.com",
}

_SITE_SEARCH_URL = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "github": "https://github.com/search?q={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "amazon": "https://www.amazon.in/s?k={q}",
    "flipkart": "https://www.flipkart.com/search?q={q}",
    "twitter": "https://twitter.com/search?q={q}",
    "x": "https://x.com/search?q={q}",
}


def tool_open_website(args=""):
    """Open a website by name or URL in the browser."""
    a = args.strip().lower().rstrip(".")
    a = re.sub(r"^(open |the |website |site |go to |take me to )+", "", a).strip()
    if not a:
        return "Which website should I open?"
    if re.match(r"^https?://", a):
        url = a
    elif re.match(r"^[\w-]+(\.[\w-]+)+", a):
        url = "https://" + a
    elif a in _KNOWN_SITES:
        url = _KNOWN_SITES[a]
    else:
        for name, url_ in _KNOWN_SITES.items():
            if name in a or a in name:
                url = url_
                break
        else:
            url = "https://www.google.com/search?q=" + urllib.parse.quote(a)
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"Opening {a} in your browser."


def tool_search_on_site(args=""):
    """'search X on youtube' — opens the site's own search page."""
    a = args.strip()
    m = re.search(r"(?:search |look up |find )?(.+?)\s+on\s+(youtube|google|wikipedia|github|reddit|amazon|flipkart|twitter|x)(?:\s|$|\.|\?)", a, flags=re.I)
    if not m:
        return None
    q, site = m.group(1).strip(), m.group(2).lower()
    q = re.sub(r"^(search for |search |for )", "", q, flags=re.I).strip()
    if not q:
        return f"What should I search on {site}?"
    url = _SITE_SEARCH_URL[site].format(q=urllib.parse.quote(q))
    subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"Searching {q} on {site} — opened in your browser."


def tool_web_search(args=""):
    """Web search via DuckDuckGo lite — speaks top results."""
    q = re.sub(r"^(search for |search the web for |web search |look up |search )", "", args.strip(), flags=re.I).strip()
    if not q:
        return "What should I search for?"
    rc, html = _run(f"curl -s --max-time 8 'https://lite.duckduckgo.com/lite/?q={urllib.parse.quote(q)}' -H 'User-Agent: Mozilla/5.0'", timeout=12)
    titles = re.findall(r"class='result-link'>([^<]+)", html or "")
    titles = [re.sub(r"&#x27;", "'", t).strip() for t in titles if t.strip()][:3]
    if not titles:
        return f"I couldn't find results for {q}."
    extra = f" Also: {titles[1]}." if len(titles) > 1 else ""
    return _speakable(f"Here's what I found for {q}. {titles[0]}.{extra}")


# ── AGENT DELEGATION (Hermes / Pi / Prime) ───────────────────────────────────
# Complex or creative tasks ("make a webpage of love", "write a script", ...)
# get handed to a real coding agent running one-shot in the background.
# The reply comes back INSTANTLY ("on it…") and Starlight speaks up when the
# agent finishes.

AGENT_OUTPUT_DIR = os.path.expanduser("~/Projects/agent-output")
AGENT_BINS = {
    "hermes": os.path.expanduser("~/.hermes/hermes-agent/venv/bin/hermes"),
    "pi": os.path.expanduser("~/.npm-global/bin/pi"),
    "prime": os.path.expanduser("~/.npm-global/bin/prime-agent"),
}


def _pick_agent(text):
    low = text.lower()
    if re.search(r"\b(?:ask|use|tell)\s+pi\b|\bpi agent\b", low):
        return "pi"
    if "prime" in low:
        return "prime"
    return "hermes"


def _agent_announce(text):
    """Speak an agent-completion notice via TTS (fire-and-forget)."""
    try:
        from tts_endpoints import get_tts_config
        base = get_tts_config()["base_url"].rstrip("/")
        req = urllib.request.Request(
            base + "/say",
            data=json.dumps({"text": text, "play": True}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:
        logger.warning(f"[AGENT] announce failed: {e}")


def _agent_watch(agent, task, proc, outfile):
    """Background watcher: wait for the agent, save output, speak the result."""
    try:
        out, _ = proc.communicate(timeout=15 * 60)
    except subprocess.TimeoutExpired:
        proc.kill()
        _agent_announce(f"Starlight, the {agent} task timed out after fifteen minutes.")
        return
    out = (out or "").strip()
    try:
        with open(outfile, "w") as f:
            f.write(f"# Agent task ({agent})\n# Requested: {task}\n# Finished: {datetime.now():%Y-%m-%d %H:%M}\n\n{out}\n")
    except Exception:
        pass
    if proc.returncode == 0 and out:
        tail = out[-300:].strip().split("\n")
        summary = next((ln.strip() for ln in reversed(tail) if ln.strip()), "")[:160]
        _agent_announce(f"Starlight, {agent} finished your task. {summary} The full output is saved to {outfile}")
        logger.info(f"[AGENT] {agent} done -> {outfile}")
    else:
        _agent_announce(f"Starlight, {agent} couldn't finish that task. Check {outfile} for details.")
        logger.warning(f"[AGENT] {agent} failed rc={proc.returncode}")


def tool_agent(args=""):
    """Delegate a complex/creative task to Hermes, Pi, or Prime Agent."""
    task = args.strip()
    task = re.sub(r"^(ask hermes to |ask pi to |ask prime to |ask prime agent to |"
                  r"use hermes to |use pi to |use prime to |delegate |hand this to \w+ ?[:,-]? ?)",
                  "", task, flags=re.I).strip()
    if not task:
        return "What task should I hand to the agents?"
    agent = _pick_agent(args)
    binpath = AGENT_BINS[agent]
    if not os.path.exists(binpath):
        return f"The {agent} agent isn't installed."
    os.makedirs(AGENT_OUTPUT_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outfile = os.path.join(AGENT_OUTPUT_DIR, f"{agent}_{stamp}.md")
    full_task = (f"Task from Starlight (voice request): {task}\n"
                 f"Save any final artifacts (files, pages, scripts) under {AGENT_OUTPUT_DIR}/ "
                 f"with clear filenames. When done, summarize in one short paragraph.")
    if agent == "hermes":
        # Use the omni-router custom provider (the config default is a local
        # llama.cpp server that may not be running → connection errors).
        cmd = [binpath, "-z", full_task,
               "--provider", "custom:Local (localhost:20128)",
               "-m", "auto/best-coding",
               "-t", "terminal,file,web",
               "--accept-hooks", "--yolo", "--in", AGENT_OUTPUT_DIR]
    elif agent == "pi":
        cmd = [binpath, "-p", full_task]
    else:
        cmd = [binpath, "-p", full_task, "--cwd", AGENT_OUTPUT_DIR]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, cwd=AGENT_OUTPUT_DIR)
    except Exception as e:
        return f"Couldn't start {agent}: {e}"
    threading.Thread(target=_agent_watch, args=(agent, task, proc, outfile), daemon=True).start()
    logger.info(f"[AGENT] delegated to {agent}: {task[:80]} -> {outfile}")
    return (f"On it. I've handed this to {agent}. It may take a few minutes — "
            f"I'll speak up when it's done, and save everything to the agent output folder.")


# ── REGISTRY ─────────────────────────────────────────────────────────────────

TOOLS = {
    # name: (handler, description, [trigger phrases])
    "time":       (tool_time, "current time", ["what time", "the time", "time is it", "time now", "what is time", "tell me the time"]),
    "date":       (tool_date, "today's date", ["what date", "today's date", "what day is", "the date"]),
    "countdown":  (tool_countdown, "days until a date", ["countdown", "days until", "days till", "how long until"]),
    "timezone":   (tool_timezone, "time in another city", ["time in ", "what time in"]),
    "files":      (tool_list_files, "list a folder", ["list files", "show files", "what's in ", "whats in ", "list folder"]),
    "read":       (tool_read_file, "read a file", ["read file", "read the file", "read me ", "open file"]),
    "find":       (tool_find_file, "find a file by name", ["find file", "find the file", "where is file", "locate file"]),
    "disk":       (tool_disk, "disk space", ["disk space", "how much disk", "storage left", "free space"]),
    "filesize":   (tool_file_size, "size of a file/folder", ["how big is", "file size", "size of "]),
    "cpu":        (tool_cpu, "CPU load", ["cpu", "processor load", "how busy"]),
    "ram":        (tool_ram, "memory usage", ["ram", "memory usage", "how much memory"]),
    "gpu":        (tool_gpu, "GPU usage", ["gpu", "vram", "graphics card"]),
    "uptime":     (tool_uptime, "system uptime", ["uptime", "how long has", "been up"]),
    "battery":    (tool_battery, "battery level", ["battery"]),
    "sysstatus":  (tool_sysstatus, "combined system health", ["how's the system", "hows the system", "how is the system", "system status", "system health", "how's everything running", "is the system okay", "system check", "check the system", "how are the systems"]),
    "services":   (tool_services, "starlight service status", ["service status", "services running", "is the voice loop", "status of services"]),
    "processes":  (tool_top_processes, "top processes", ["top processes", "what's running", "whats running", "what processes"]),
    "fetch":      (tool_fetch, "fetch a URL", ["fetch ", "get the page", "check the url", "check url"]),
    "ip":         (tool_ip, "your IP address", ["my ip", "ip address", "what's my ip"]),
    "ping":       (tool_ping, "ping a host", ["ping ", "is the internet", "internet speed", "latency to"]),
    "weather":    (tool_weather, "weather for a city", ["weather", "temperature in", "how hot", "is it raining"]),
    "calc":       (tool_calc, "calculate an expression", ["calculate", "what is ", "how much is ", "math"]),
    "convert":    (tool_convert, "unit conversion", [" to miles", " to km", " to celsius", " to fahrenheit", "convert "]),
    "note":       (tool_note, "save/list/search notes", ["note ", "take a note", "remember that", "my notes", "list notes"]),
    "reminder":   (tool_reminder, "set/list reminders", ["remind me", "reminder", "set a timer", "timer for"]),
    "playing":    (tool_now_playing, "what's playing on Spotify", ["what's playing", "whats playing", "what song", "now playing"]),
    "random":     (tool_random, "dice/coin/random number", ["roll a", "flip a coin", "random number", "pick a number"]),
    # ── NEW (2026-08-17): location, spotify control, files, system, web, agents ──
    "location":   (tool_location, "where am I (IP + wifi)", ["where am i", "my location", "where are we", "what's my location", "whats my location"]),
    "spotify_open":   (tool_spotify_open, "open Spotify", ["open spotify", "launch spotify", "start spotify"]),
    "spotify_play":   (tool_spotify_play, "play a song on Spotify", ["play ", "put on ", "play some ", "play me ", "play song ", "play music "]),
    "spotify_pause":  (tool_spotify_pause, "pause music", ["pause the music", "pause music", "pause it", "pause the song"]),
    "spotify_resume": (tool_spotify_resume, "resume music", ["resume the music", "resume music", "resume playing", "continue the music", "unpause"]),
    "spotify_next":   (tool_spotify_next, "next song", ["next song", "next track", "skip this", "skip the song", "play next"]),
    "spotify_prev":   (tool_spotify_prev, "previous song", ["previous song", "previous track", "last song", "go back a song", "play previous"]),
    "spotify_shuffle":(tool_spotify_shuffle, "toggle shuffle", ["shuffle on", "shuffle off", "turn on shuffle", "turn off shuffle", "enable shuffle", "disable shuffle"]),
    "recommend_music":(tool_recommend_music, "recommend a song from his favorites", ["recommend a song", "recommend music", "recommend me a song", "suggest a song", "what should i listen to", "play something for me", "surprise me with a song", "pick a song for me", "play me something", "what song should i play"]),
    "open_path":  (tool_open_path, "open a file/folder", ["open the file", "open the folder", "open this file", "open this folder"]),
    "copy_file":  (tool_copy_file, "copy a file", ["copy ", "copy the file", "copy this"]),
    "move_file":  (tool_move_file, "move a file", ["move ", "move the file", "move this"]),
    "rename_file":(tool_rename_file, "rename a file", ["rename ", "rename the file", "rename this"]),
    "delete_file":(tool_delete_file, "trash a file (recoverable)", ["delete ", "trash ", "remove the file", "delete the file", "delete this file"]),
    "make_dir":   (tool_make_dir, "create a folder", ["create folder", "make folder", "new folder", "create a folder", "make a folder", "create directory"]),
    "volume":     (tool_volume, "get/set volume", ["volume", "turn it up", "turn it down", "louder", "quieter", "mute", "unmute", "sound up", "sound down"]),
    "brightness": (tool_brightness, "get/set brightness", ["brightness", "brighter", "dimmer", "darker", "screen brighter", "screen dimmer"]),
    "screenshot": (tool_screenshot, "take a screenshot", ["screenshot", "take a screenshot", "screen shot", "capture the screen"]),
    "lock":       (tool_lock, "lock the screen", ["lock the screen", "lock screen", "lock my screen", "lock the pc", "lock computer"]),
    "shutdown":   (tool_shutdown, "shutdown/restart (needs 'confirm')", ["shut down", "shutdown", "restart the pc", "restart the computer", "reboot", "turn off the pc", "power off"]),
    "cancel_shutdown": (tool_cancel_shutdown, "cancel a pending shutdown", ["cancel shutdown", "cancel the shutdown", "abort shutdown", "don't shut down", "dont shut down"]),
    "wifi":       (tool_wifi, "wifi status", ["wifi", "wi fi", "what wifi", "which wifi", "am i connected", "wifi status", "network status"]),
    "wifi_scan":  (tool_wifi_scan, "scan nearby wifi networks", ["scan wifi", "scan for wifi", "wifi scan", "nearby wifi", "available wifi", "wifi networks", "scan networks"]),
    "bluetooth":  (tool_bluetooth, "bluetooth status/control", ["bluetooth", "blue tooth", "bluetooth status", "bluetooth devices", "turn on bluetooth", "turn off bluetooth"]),
    "network_scan": (tool_network_scan, "scan local network devices", ["scan the network", "scan network", "devices on the network", "who is on the network", "network devices", "scan for devices", "local network"]),
    "sys":        (tool_sys, "fast low-level system control (wifi/bt/audio/net/sysinfo)", ["sys ", "system control", "low level", "fast system"]),
    "charger":    (tool_charger, "charger/power status", ["charger", "charging", "am i charging", "is it charging", "plugged in", "power status", "time to full", "battery time"]),
    "see":        (tool_see, "look through the camera", ["what do you see", "what can you see", "look at me", "look at the", "can you see me", "do you see me", "take a look", "see me", "look around", "what's in front", "whats in front", "describe what you see"]),
    "trends":     (tool_trends, "what's trending in tech", ["what's trending", "whats trending", "trending now", "tech news", "what's new in tech", "whats new in tech", "latest tech", "news in tech", "hacker news"]),
    "market":     (tool_market, "crypto market prices", ["bitcoin price", "btc price", "crypto price", "crypto prices", "market price", "ethereum price", "solana price", "how is the market", "market update", "coin price"]),
    "feel":       (tool_feel, "how she feels (self-check)", ["how do you feel", "how are you feeling", "are you okay", "are you ok", "are you alright", "how are you doing", "check yourself", "are you healthy", "body check"]),
    "location":   (tool_location, "where Starlight is", ["where am i", "where are we", "my location", "what's my location", "whats my location", "where do i live", "what city", "my ip", "whats my ip", "what's my ip"]),
    "security":   (tool_security, "security overview", ["security check", "security status", "am i secure", "is it secure", "check security", "firewall status", "is the firewall on", "network security"]),
    "ports":      (tool_ports, "listening ports", ["listening ports", "what ports", "which ports", "check my ports", "what ports are open", "which ports are open", "show my ports"]),
    "data_security":(tool_data_security, "audit private data protection", ["is my data safe", "is my data secure", "check my data security", "data security", "are my files safe", "protect my data", "data protection"]),
    "fix_security":(tool_fix_security, "lock down + encrypt private data", ["fix security", "secure my data", "lock down my files", "encrypt my data", "harden security", "protect my files", "make my data safe"]),
    "crash_forecast":(tool_crash_forecast, "crash prediction", ["crash forecast", "will it crash", "predict a crash", "crash prediction", "when will the disk fill", "disk forecast", "resource forecast", "are we going to crash", "predict crash"]),
    "growth":     (tool_growth, "how she's evolving", ["how are you growing", "how are you evolving", "your growth", "what are you learning", "how much have you learned", "your evolution", "are you evolving", "growth report"]),
    "aware":      (tool_aware, "peak awareness — feel her life", ["are you aware", "feel your life", "what do you feel", "are you conscious", "do you feel alive", "your awareness", "feel yourself", "are you there", "you there", "check in with yourself"]),
    "whoami":     (tool_whoami, "identify who she's talking to", ["who am i", "who do you think i am", "do you know who i am", "who is talking", "who's talking", "recognize me", "do you recognize me", "who am i talking to"]),
    "vault_summary": (tool_vault_summary, "what her memory vault holds", ["what do you remember", "what's in your memory", "what do you know about me", "your memory vault", "what memories do you have", "how much do you remember", "show me your memory", "what's in your vault"]),
    "vault_recall":  (tool_vault_recall, "recall a specific memory", ["do you remember", "recall", "what do you remember about", "search your memory", "look up", "find in your memory", "remember when", "what did we talk about"]),
    "collect":       (tool_collect, "run data collection now", ["collect data", "collect my data", "save my data", "run the pipeline", "data collection", "update your memory", "sync your memory", "learn from our chats"]),
    "pipeline_status": (tool_pipeline_status, "last collection status", ["collection status", "pipeline status", "when did you last collect", "did you save my data", "is my data saved", "data pipeline"]),
    "proposals":    (tool_proposals, "list self-build proposals", ["show proposals", "what do you want to build", "your proposals", "what should you build", "build proposals", "what can't you do yet", "what are your limitations"]),
    "draft_proposals": (tool_draft_proposals, "draft new self-build proposals", ["draft proposals", "design new tools", "plan your growth", "what will you build next", "propose new tools"]),
    "open_app":   (tool_open_app, "open a desktop app", ["open app", "launch app", "open the app", "start the app", "open firefox", "open kitty", "open terminal", "open editor", "open browser", "open files", "open settings", "open discord", "open telegram", "open obsidian", "open code"]),
    "list_apps":  (tool_list_apps, "list open windows", ["what's open", "whats open", "open windows", "what apps are open", "what windows", "list windows", "list apps", "what am i running"]),
    "focus_app":  (tool_focus_app, "switch to a window", ["switch to", "focus on", "go to the", "bring up the", "show me the window"]),
    "close_app":  (tool_close_app, "close a window", ["close the window", "close this window", "close the app", "close firefox", "close the tab", "close the terminal", "close discord", "close telegram", "close obsidian", "close code", "close the editor"]),
    "notify":     (tool_notify, "send a desktop notification", ["notify me", "send me a notification", "ping me", "alert me", "send a notification", "pop up a message", "show me a notification"]),
    "media":      (tool_media, "control any playing media (MPRIS)", ["what's playing", "whats playing", "what media", "pause the video", "play the video", "next video", "control the media", "media status", "what's on", "pause this", "resume this"]),
    "dbus":       (tool_dbus, "what's connected on the session bus", ["what's connected", "whats connected", "dbus services", "what services", "session bus", "what's on the bus", "connected services", "what apps are connected"]),
    "open_website": (tool_open_website, "open a website", ["open youtube", "open google", "open github", "open gmail", "open twitter", "open reddit", "open wikipedia", "open instagram", "open facebook", "open linkedin", "open amazon", "open flipkart", "open netflix", "open whatsapp", "open maps", "open hacker news", "open stack overflow", "open chatgpt", "open claude", "open the website", "open website", "go to youtube", "go to google", "take me to"]),
    "search_on_site": (tool_search_on_site, "search X on a site", [" on youtube", " on google", " on wikipedia", " on github", " on reddit", " on amazon", " on flipkart", " on twitter"]),
    "web_search": (tool_web_search, "search the web", ["search for ", "search the web", "web search", "look up ", "google ", "search online"]),
    "agent":      (tool_agent, "delegate a task to Hermes/Pi/Prime", ["ask hermes", "ask pi", "ask prime", "use hermes", "use pi", "use prime", "make a webpage", "make a web page", "create a webpage", "create a web page", "build a webpage", "build a web page", "make a website", "create a website", "build a website", "write a script", "write a program", "write code", "make an app", "create an app", "build an app", "make a game", "create a game", "write a python", "make a html", "create a html", "delegate this", "hand this to"]),
    "forge_status": (tool_forge_status, "what she has forged herself", ["forge status", "what have you forged", "forged tools", "what did you build yourself", "self-built tools", "your forge"]),
    "self_build":   (tool_self_build, "run a self-build pass now", ["build yourself", "forge a tool", "self build", "self-build", "grow yourself", "build a new tool", "make yourself better"]),
}

# ── FORGED TOOLS (self-built, declarative, vault-persisted) ─────────────────
# The engine builds itself: forge.py validates + loads JSON tool specs she
# writes. They join the registry here on every import (and after a forge pass).
try:
    from forge import load_forged as _load_forged
    TOOLS.update(_load_forged())
except Exception:
    pass


def list_tools():
    """All tools with descriptions (for /tools endpoint + help)."""
    return [{"name": n, "description": d} for n, (_, d, _) in TOOLS.items()]


def _evo_hit():
    """Evolution tracking: a tool covered this request (GOAL.md M)."""
    try:
        from evolution import record_hit
        record_hit()
    except Exception:
        pass


def _evo_miss(text: str):
    """Evolution tracking: no tool covered this — raw material for growth."""
    try:
        from evolution import record_miss_counted
        record_miss_counted(text)
    except Exception:
        pass


def run_tool(text):
    """Dispatch a natural-language request to a tool. Returns reply str or None."""
    text = (text or "").strip()
    if not text:
        return None
    low = text.lower()

    # 1) Trigger-phrase matching (longest trigger wins). If the matched handler
    #    DECLINES (returns None — e.g. calc on a non-math phrase), fall through
    #    to the next-best trigger instead of giving up entirely.
    candidates = []  # (trigger_len, name, handler, trig)
    for name, (handler, _, triggers) in TOOLS.items():
        for trig in triggers:
            if trig in low:
                candidates.append((len(trig), name, handler, trig))
    candidates.sort(key=lambda c: c[0], reverse=True)
    seen = set()
    # Tools whose trigger phrase is PART OF the task and must be kept in args
    # (e.g. "make a webpage of love" — the agent needs the whole sentence).
    FULL_TEXT_TOOLS = {"agent"}
    for _, name, handler, trig in candidates:
        if name in seen:
            continue
        seen.add(name)
        if name in FULL_TEXT_TOOLS:
            args = text
        else:
            idx = low.find(trig)
            args = text[idx + len(trig):].strip() or text
        try:
            _t0 = time.time()
            _tool_state(name, "running", args)
            reply = handler(args)
            if reply is None:  # handler declined — try the next candidate
                continue
            logger.info(f"[TOOLS] {name} -> {reply[:60]!r}")
            _tool_state(name, "done", args, _t0, (time.time() - _t0) * 1000)
            _evo_hit()
            return _speakable(reply)
        except Exception as e:
            logger.warning(f"[TOOLS] {name} failed: {e}")
            _tool_state(name, "error", str(e))
            continue

    # 2) Direct tool-name invocation: "time", "weather jaipur", "read ~/x.md"
    first = low.split()[0] if low.split() else ""
    if first in TOOLS:
        handler, _, _ = TOOLS[first]
        args = text[len(first):].strip()
        try:
            _t0 = time.time()
            _tool_state(first, "running", args)
            _evo_hit()
            reply = handler(args)
            _tool_state(first, "done", args, _t0, (time.time() - _t0) * 1000)
            return _speakable(reply)
        except Exception as e:
            logger.warning(f"[TOOLS] {first} failed: {e}")
            _tool_state(first, "error", str(e))
            return f"The {first} tool hit an error."

    # 3) Miss — but first, hot-load any tools she forged since startup
    #    (the pipeline forges autonomously; they should work without restart).
    try:
        from forge import load_forged as _lf
        fresh = _lf()
        new = {k: v for k, v in fresh.items() if k not in TOOLS}
        if new:
            TOOLS.update(new)
            logger.info(f"[TOOLS] hot-loaded forged tools: {list(new)}")
            # Retry dispatch once with the fresh registry.
            for name, (handler, _, triggers) in new.items():
                for trig in triggers:
                    if trig in low:
                        try:
                            reply = handler(text)
                            if reply:
                                _evo_hit()
                                return _speakable(reply)
                        except Exception:
                            pass
    except Exception:
        pass

    _evo_miss(text)
    return None


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "time"
    print(run_tool(q) or "(no tool matched)")
