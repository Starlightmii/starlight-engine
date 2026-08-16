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
import subprocess
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("moonlight.tools")

HOME = os.path.expanduser("~")
NOTES_DIR = os.path.expanduser("~/.hermes/moonlight-voice/notes")
TIMERS_FILE = os.path.expanduser("~/.hermes/moonlight-voice/timers.json")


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
    if not out.isdigit():
        return "No battery detected — probably plugged in."
    rc2, status = _run("cat /sys/class/power_supply/BAT*/status 2>/dev/null | head -1")
    state = "charging" if "Charging" in status else "on battery"
    return f"Battery at {out} percent, {state}."


def tool_services(args=""):
    """Starlight service status."""
    svcs = ["moonlight-tts", "starlight-voice-loop", "starlight-asr", "starlight-llm", "pi-telegram"]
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


def tool_weather(args=""):
    city = args.strip() or "Jaipur"
    rc, out = _run(f"curl -sf --max-time 8 'https://wttr.in/{urllib.parse.quote(city)}?format=%C,+%t,+humidity+%h,+wind+%w'")
    if out:
        return _speakable(f"In {city}: {out}")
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
}


def list_tools():
    """All tools with descriptions (for /tools endpoint + help)."""
    return [{"name": n, "description": d} for n, (_, d, _) in TOOLS.items()]


def run_tool(text):
    """Dispatch a natural-language request to a tool. Returns reply str or None."""
    text = (text or "").strip()
    if not text:
        return None
    low = text.lower()

    # 1) Trigger-phrase matching first (longest trigger wins) — so "time in
    #    tokyo" hits timezone, not the bare "time" tool.
    best = None
    best_len = 0
    for name, (handler, _, triggers) in TOOLS.items():
        for trig in triggers:
            if trig in low and len(trig) > best_len:
                best, best_len = (name, handler, trig), len(trig)
    if best:
        name, handler, trig = best
        # Args = text after the trigger (for tools that take them). If the
        # trigger consumed the whole phrase (e.g. "flip a coin"), fall back to
        # the full text so handlers still see the keywords they need.
        idx = low.find(trig)
        args = text[idx + len(trig):].strip() or text
        try:
            reply = handler(args)
            if reply is None:  # handler declined (e.g. calc pass-through)
                return None
            logger.info(f"[TOOLS] {name} -> {reply[:60]!r}")
            return _speakable(reply)
        except Exception as e:
            logger.warning(f"[TOOLS] {name} failed: {e}")
            return None

    # 2) Direct tool-name invocation: "time", "weather jaipur", "read ~/x.md"
    first = low.split()[0] if low.split() else ""
    if first in TOOLS:
        handler, _, _ = TOOLS[first]
        args = text[len(first):].strip()
        try:
            return _speakable(handler(args))
        except Exception as e:
            logger.warning(f"[TOOLS] {first} failed: {e}")
            return f"The {first} tool hit an error."

    return None


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "time"
    print(run_tool(q) or "(no tool matched)")
