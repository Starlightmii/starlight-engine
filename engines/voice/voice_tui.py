#!/usr/bin/env python3
"""Starlight Voice Loop — Beautiful Terminal UI Dashboard.

Shows real-time pipeline state:
  - Voice loop status (running/stopped)
  - GPU services + VRAM breakdown
  - CPU services
  - LLM mode (local/omni/both)
  - Live mic RMS meter
  - Wake word scores (moonlight + zero_two)
  - Recent events timeline
  - Last transcript + response

Usage:
  starlight voice ui          # Launch dashboard (Ctrl+C to exit)
"""
import os
import sys
import time
import json
import textwrap
import subprocess
import urllib.request
import shutil
import threading
from datetime import datetime
import collections
from collections import deque
import re
import termios
import tty

# ── Rich TUI ─────────────────────────────────────────────
try:
    from rich.console import Console
    from rich.layout import Layout
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    from rich.align import Align
    from rich.live import Live
    from rich.bar import Bar
    from rich import box
    from rich.columns import Columns
    from rich.console import Group
except ImportError:
    print("✗ rich not installed. Run: pip3 install --user rich")
    sys.exit(1)

# ── Constants ────────────────────────────────────────────
REFRESH_INTERVAL = 0.15  # 150ms base — keystrokes paint instantly via RENDER_NOW nudge
MODE_FILE = "/tmp/starlight_voice_mode"
WAKE_MODELS = ["moonlight", "zero_two"]

# ── Colors (TrueColor) ───────────────────────────────────
C_MOONLIGHT = "#C4B5FD"  # purple
C_ZERO_TWO = "#F472B6"   # pink
C_HEALTHY = "#86EFAC"    # green
C_FAILED = "#FCA5A5"     # red
C_WAITING = "#FDE047"    # yellow
C_DIM = "#6B7280"        # gray
C_ACCENT = "#67E8F9"     # cyan
C_BG = "#1E1B2E"         # dark bg (for borders)
C_MUTED = "#A1A1AA"      # secondary text (zinc-400)
C_TRACK = "#3F3F46"      # unfilled bar track (zinc-700)

console = Console()


def run(cmd, timeout=5):
    """Run a shell command, return stdout or empty."""
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else ""
    except:
        return ""


def curl_json(url, timeout=3):
    """GET a URL and return parsed JSON or None."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read())
    except:
        return None


def get_mode():
    try:
        with open(MODE_FILE) as f:
            return f.read().strip() or "both"
    except:
        return "both"


def is_active(svc):
    return run(f"systemctl --user is-active {svc}") == "active"


def get_vram():
    """Return (used_mb, total_mb, pct)."""
    out = run("nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits")
    if out:
        parts = out.split(",")
        if len(parts) >= 2:
            return int(parts[0].strip()), int(parts[1].strip())
    return 0, 6144


def get_gpu_procs():
    """Return list of (pid, name, vram_mb)."""
    out = run("nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader,nounits")
    procs = []
    for line in out.strip().split("\n"):
        if line.strip() and "," in line:
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 3:
                try:
                    procs.append((parts[0], parts[1], int(parts[2])))
                except:
                    pass
    return procs


def get_voice_stats():
    """One /stats fetch reused by MIC/HER-STATE/SYSTEM panels (0.5s cache)."""
    d = curl_json("http://127.0.0.1:8760/stats") or {}
    get_voice_stats.cache = (time.time(), d)  # type: ignore[attr-defined]
    return d


def get_cached_stats(max_age=0.5):
    t, d = getattr(get_voice_stats, "cache", (0, {}))
    if time.time() - t > max_age:
        return get_voice_stats()
    return d


def get_mic_rms():
    """Mic RMS + VAD + live ASR from /stats; wake scores/thresholds from /debug/wake."""
    s = get_cached_stats()
    cap = s.get("capture") or {}
    rms = float(cap.get("rms", 0) or 0)
    vad = s.get("vad") or {}
    lasr = s.get("live_asr") or {}
    w = curl_json("http://127.0.0.1:8760/debug/wake") or {}
    wk = w.get("wake") or {}
    wake = {
        "scores": wk.get("last_scores") or {},
        "threshold": wk.get("threshold") or {"moonlight": 0.3, "zero_two": 0.15},
        "models_loaded": wk.get("models_loaded") or [],
    }
    return rms, vad, lasr, wake


def get_voice_loop_stats():
    """Get recent events from voice loop debug."""
    data = curl_json("http://127.0.0.1:8760/stats")
    if data:
        return data
    return {}


def get_engine_metrics():
    """Get EventBus counters + history from engine."""
    data = curl_json("http://127.0.0.1:8771/metrics")
    if data:
        return data
    return {}


# ── UI Components ────────────────────────────────────────

def make_header(mode):
    """Title bar with mode + clock."""
    now = datetime.now().strftime("%H:%M:%S")
    title = Text()
    title.append("🌙 ", style="bold white")
    title.append("STARLIGHT", style=f"bold {C_MOONLIGHT}")
    title.append(" VOICE LIVE", style="bold white")
    title.append(f"  │  Mode: ", style=C_DIM)
    mode_color = {"local": C_HEALTHY, "omni": C_ACCENT, "both": C_MOONLIGHT}.get(mode, C_WAITING)
    title.append(mode.upper(), style=f"bold {mode_color}")
    title.append(f"  │  ", style=C_DIM)
    title.append(now, style=C_DIM)
    who = curl_json("http://127.0.0.1:8760/whoami")
    if who and who.get("is_starlight"):
        title.append("  │  ", style=C_DIM)
        title.append("🔒 Starlight", style=f"bold {C_HEALTHY}")
    # Dynamic page indicator — bright = active page (F1/F2/F3 switch)
    title.append("  │  ", style=C_DIM)
    for i, pg in enumerate(PAGES):
        if i:
            title.append(" ", style=C_DIM)
        if i == UI_STATE["page"]:
            title.append(f"[{pg}]", style=f"bold {C_ACCENT}")
        else:
            title.append(pg, style=C_DIM)
    # Live stat: engine uptime
    try:
        m = curl_json("http://127.0.0.1:8771/health") or {}
        up = m.get("uptime_s", 0)
        title.append(f"  │  up {int(up//60)}m", style=C_DIM)
    except Exception:
        pass
    return Panel(Align.center(title), border_style=C_MOONLIGHT, box=box.DOUBLE)


def make_vram_bar():
    """VRAM usage bar with per-service breakdown."""
    used, total = get_vram()
    pct = used / total * 100 if total else 0
    free = total - used

    # Color based on usage
    if pct > 90:
        bar_color = C_FAILED
        status = "⚠ CRITICAL"
    elif pct > 80:
        bar_color = C_WAITING
        status = "⚠ HIGH"
    else:
        bar_color = C_HEALTHY
        status = "✓ OK"

    # Build VRAM display
    content = Text()
    content.append(f"  VRAM: ", style=C_DIM)
    content.append(f"{used:,}", style=f"bold {bar_color}")
    content.append(f" / {total:,} MB ", style=C_DIM)
    content.append(f"({pct:.0f}%) ", style=bar_color)
    content.append(f"{status}\n", style=bar_color)

    # Visual bar
    content.append("  ")
    bar_width = 40
    filled = int(bar_width * pct / 100)
    content.append("█" * filled, style=bar_color)
    content.append("░" * (bar_width - filled), style=C_DIM)
    content.append(f"  {free:,} MB free\n", style=C_DIM)

    # Per-process breakdown
    procs = get_gpu_procs()
    if procs:
        seen_pids = set()
        for pid, name, vram in procs:
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
            name_lower = name.lower()
            # Match by process path — TTS runs from ~/.hermes/moonlight-tts/
            # ASR runs from /run/media/starlight/Data Storage/MOONLIGHT V2/
            # LLM is /usr/bin/llama-server
            if ".hermes/moonlight-tts" in name_lower or "moonlight-tts" in name_lower:
                label = "TTS (Qiqi+Mi FP16)"
            elif "llama-server" in name_lower or "llama_server" in name_lower:
                label = "LLM (Qwen3.5-0.8B GPU)"
            elif "parakeet_asr" in name_lower or "parakeet" in name_lower:
                label = "ASR (Parakeet-Unified FP16)"
            elif "moonlight v2" in name_lower or "starlight-venvs/moonlight" in name_lower:
                # Both ASR and TTS use the moonlight venvs — check actual cmdline
                cmdline = run(f"ps -p {pid} -o args= 2>/dev/null")
                if "parakeet" in cmdline.lower():
                    label = "ASR (Parakeet-Unified FP16)"
                elif "moonlight_server" in cmdline or "tts" in cmdline.lower():
                    label = "TTS (GPT-SoVITS FP16)"
                elif "asr" in cmdline.lower():
                    label = "ASR (Parakeet-Unified FP16)"
                elif vram > 2000:
                    label = "TTS (GPT-SoVITS FP16)"
                else:
                    label = "ASR (Parakeet-Unified FP16)"
            else:
                label = name[:30]
            content.append(f"    {label:<25} ", style=C_DIM)
            content.append(f"{vram} MB\n", style="white")

    return Panel(content, title="[bold]GPU[/]", border_style=bar_color, box=box.ROUNDED)


def make_services():
    """Service status table."""
    table = Table(box=box.SIMPLE, show_header=True, header_style=f"bold {C_MOONLIGHT}", expand=True)
    table.add_column("Service", style="white", no_wrap=True)
    table.add_column("Status", justify="center", no_wrap=True)
    table.add_column("Port", justify="center", style=C_DIM, no_wrap=True)
    table.add_column("VRAM", justify="right", no_wrap=True)

    services = [
        ("starlight-voice-loop", "Voice Loop", "bg"),
        ("parakeet-asr", "ASR Parakeet", "8765"),
        ("moonlight-tts", "TTS GPT-SoVITS", "9880"),
        ("pocket-persona-adapter", "TTS Pocket Adapter", "9881"),
        ("pocket-tts", "TTS Pocket (CPU fb)", "9890"),
        ("starlight-llm", "LLM Qwen3.5-0.8B", "8081"),
        ("starlight-engine", "Engine", "8771"),
    ]

    for svc, label, port in services:
        active = is_active(svc)
        status = Text("● RUNNING", style=f"bold {C_HEALTHY}") if active else Text("○ STOPPED", style=C_DIM)
        vram = ""
        if active and "asr" in svc:
            vram = "~1500 MB"
        elif active and "tts" in svc and "moonlight" in svc:
            vram = "~2900 MB"
        elif active and "llm" in svc:
            vram = "~780 MB"
        table.add_row(label, status, port, vram)

    # OmniRouter (check by port, not systemd)
    omni = curl_json("http://127.0.0.1:20128/v1/models")
    omni_status = Text("● RUNNING", style=f"bold {C_HEALTHY}") if omni else Text("○ STOPPED", style=C_DIM)
    table.add_row("OmniRouter", omni_status, "20128", "0 MB")

    return Panel(table, title="[bold]SERVICES[/]", border_style=C_ACCENT, box=box.ROUNDED)


def make_mic_meter():
    """Gemini-Live style listening panel: state ring, RMS, wake scores, live partial."""
    rms, vad, lasr, wake = get_mic_rms()
    s = get_cached_stats()
    cb = s.get("command_buffer") or {}
    bi = s.get("barge_in") or {}

    # Listening state machine (what the loop is doing RIGHT NOW)
    if s.get("worker_speaking"):
        state, state_col = f"WORKER {s['worker_speaking']}", C_ACCENT
    elif bi.get("is_playing"):
        state, state_col = "SPEAKING", C_HEALTHY
    elif cb.get("recording") and (cb.get("buffer_samples", 0) > 8000):
        state, state_col = "RECORDING", C_WAITING
    elif lasr.get("active") and (lasr.get("last_partial") or ""):
        state, state_col = "HEARING", C_ACCENT
    elif vad.get("is_speaking"):
        state, state_col = "LISTENING", C_WAITING
    else:
        state, state_col = "AWAKE · say 'moonlight'", C_DIM

    content = Text()
    # State ring — quarter-moon arcs brighten with state intensity
    ring_lvl = 1
    for k, v in (("AWAKE", 1), ("LISTENING", 2), ("HEARING", 3), ("RECORDING", 3), ("SPEAKING", 4), ("WORKER", 4)):
        if k in state:
            ring_lvl = v
    arcs = ["◔", "◑", "◒", "◓"]
    content.append("  ", style="")
    content.append(arcs[ring_lvl - 1], style=f"bold {state_col}")
    content.append("  LISTENING\n", style="dim")
    content.append(f"  {state}\n", style=f"bold {state_col}")

    # RMS bar (real capture.rms — 0..~0.3 range in this room)
    rms_norm = min(float(rms) / 0.3, 1.0)
    bw = 26
    filled = max(int(bw * rms_norm), 1)
    mic_color = C_FAILED if rms_norm > 0.85 else (C_HEALTHY if rms_norm > 0.25 else C_WAITING)
    content.append("  ", style="")
    content.append("█" * filled, style=mic_color)
    content.append("░" * (bw - filled), style=C_DIM)
    content.append(f"  {rms:.3f}  vad {float(vad.get('confidence', 0) or 0):.2f}\n",
                   style="white" if rms > 0.02 else C_DIM)

    # Wake scores with REAL thresholds from the live config
    for name in WAKE_MODELS:
        score = float((wake["scores"] or {}).get(name, 0) or 0)
        thr = float((wake["threshold"] or {}).get(name, 0.3))
        sw = 18
        sf = int(sw * min(score, 1.0))
        sc_color = C_HEALTHY if score >= thr else (C_WAITING if score > thr * 0.5 else C_DIM)
        content.append(f"  {name:<11}", style=C_MOONLIGHT if name == "moonlight" else C_ZERO_TWO)
        content.append("█" * sf, style=sc_color)
        content.append("░" * (sw - sf), style=C_DIM)
        content.append(f" {score:.2f} / {thr:.2f}\n", style=sc_color)

    # Live ASR partial — words appear as you speak (the Gemini-Live feel)
    partial = (lasr.get("last_partial") or "").strip()
    if partial:
        content.append("\n  🎙 ", style=C_ACCENT)
        content.append_text(wrap_text(partial, 40, 2, f"italic {C_ACCENT}"))

    return Panel(content, title="[bold]MIC & WAKE[/]", border_style=state_col, box=box.ROUNDED)


def make_events():
    """Live event stream from the voice loop (:8760/events) — the real bus."""
    d = curl_json("http://127.0.0.1:8760/events") or {}
    evs = list(d.get("events") or [])

    counts = {}
    for e in evs:
        counts[e.get("event", "?")] = counts.get(e.get("event", "?"), 0) + 1

    ICON = {"WakeDetected": "🔔", "SpeakerVerified": "🔐", "ASRCompleted": "🎧",
            "ASRPartial": "🎙", "LLMStarted": "🧠", "TTSStarted": "🔊",
            "TTSFinished": "✅", "VoiceLoopComplete": "🔄", "ConfigChanged": "⚙",
            "ChatText": "💬", "ASRHealthMiss": "⚠", "VoiceLoopError": "✗",
            "MicDeviceChanged": "🎚", "WakeTimeout": "💤", "BargeIn": "✋",
            "TTSSentencePlayed": "🎵"}
    content = Text()
    content.append("  BUS ", style=C_DIM)
    content.append(f"{sum(counts.values())}", style="bold white")
    content.append(f" recent · {len(counts)} kinds\n", style=C_DIM)
    content.append("  ─────────────────────────────\n", style=C_DIM)
    if not evs:
        content.append("  (waiting for events…)", style=C_DIM)
    for e in reversed(evs[-9:]):          # newest first, 9 rows
        name = e.get("event", "?")
        data = e.get("data") or {}
        summary = ""
        for k in ("persona", "text", "error", "misses", "confidence", "device"):
            if k in data:
                summary = f"{k}={str(data[k])[:18]}"
                break
        col = C_FAILED if name in ("VoiceLoopError", "ASRHealthMiss") else (
              C_HEALTHY if name in ("WakeDetected", "VoiceLoopComplete", "TTSFinished") else C_DIM)
        age = time.time() - float(e.get("timestamp", 0) or time.time())
        content.append(f"  {ICON.get(name, '·')} {name[:18]:<18}", style=col)
        if summary:
            content.append(f" {summary[:20]}", style=C_DIM)
        if age < 95:
            content.append(f"  {int(age)}s\n", style=C_DIM)
        else:
            content.append(f"  {int(age // 60)}m\n", style=C_DIM)
    return Panel(content, title="[bold]EVENT BUS[/]", border_style=C_HEALTHY, box=box.ROUNDED)


# ── Text-box chat state (shared with input thread) ──────────────
CHAT = {
    "buffer": "",
    "persona": "moonlight",
    "speak": True,
    "busy": False,
    "status": "",
}

# ── Ctrl+P palette state ──────────────────────────────────────
UI_STATE = {
    "mode": "dash",        # 'dash' | 'palette'
    "page": 0,             # Alt+1..3 panel page index
    "sel": 0,              # selected palette row
    "ack": "",             # last action feedback
    "ack_ts": 0.0,         # when the ack landed (auto-fade 3s)
}
PAGES = ["main", "system", "workers", "miclab"]
REFRESH_CYCLES = [100, 200, 300, 500, 800, 1000]

# ── Login gate ────────────────────────────────────────────────
LOGIN = {"ok": False, "buf": "", "tries": 0, "phase": "pass", "intro_t0": 0.0}
LOGIN_PASSWORD = "starlight"
INTRO_LINES = [
    ("╭──────────────────────────╮", "frame"),
    ("      🌙  STARLIGHT        ", "title"),
    ("        ENGINE  v2         ", "title"),
    ("╰──────────────────────────╯", "frame"),
    ("  initializing voice core", "dim"),
    ("  parakeet ASR · online", "dim"),
    ("  GPT-SoVITS voices · online", "dim"),
    ("  pocket workers · 26 strong", "dim"),
    ("  Qwen3.5 local · standby", "dim"),
    ("", ""),
    ("  all systems nominal", "ok"),
    ("  welcome home, Starlight.", "accent"),
]

# ── Render nudge — instant keystroke feedback ──────────────────
RENDER_NOW = threading.Event()


def wrap_text(text, width, max_lines, style):
    """Word-wrap to panel width, cap lines, ellipsis if longer."""
    lines = textwrap.wrap(str(text), width=width) or [""]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:width - 1] + "…"
    out = Text()
    for i, ln in enumerate(lines):
        out.append(ln, style=style)
        if i < len(lines) - 1:
            out.append("\n")
    return out


def send_chat(text: str):
    """POST typed text to the voice loop /chat endpoint (full persona pipeline)."""
    CHAT["busy"] = True
    CHAT["status"] = "thinking…"
    persona = CHAT["persona"]
    speak = CHAT["speak"]

    def _worker():
        try:
            body = json.dumps({"text": text, "persona": persona,
                               "speak": speak, "wait": True}).encode()
            req = urllib.request.Request(
                "http://127.0.0.1:8760/chat", data=body,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=90) as resp:
                json.loads(resp.read())
            CHAT["status"] = "replied — see LAST TURN"
        except Exception:
            CHAT["status"] = "error — is the voice loop running?"
        finally:
            CHAT["busy"] = False

    threading.Thread(target=_worker, daemon=True).start()


def _drain_escape(fd):
    """Consume a full escape sequence so arrow/mouse keys don't leak junk."""
    import select
    seq = ["\x1b"]
    for _ in range(6):
        r, _, _ = select.select([fd], [], [], 0.02)
        if not r:
            if len(seq) > 1:
                break
            continue
        try:
            ch = os.read(fd, 1)
        except OSError:
            break
        if not ch:
            break
        seq.append(ch.decode("utf-8", "ignore"))
        last = seq[-1]
        if len(seq) >= 2 and seq[1] == "[" and "@" <= last <= "~":
            break
        if len(seq) >= 2 and seq[1] == "O" and len(seq) == 3:
            break


def _input_thread():
    """Raw-mode keyboard: type-to-talk + Ctrl+P palette."""
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            # os.read (unbuffered) — sys.stdin.read(1) BUFFERS ahead and
            # swallows the [B of an arrow sequence before _palette_key's
            # select-peek can see it (the ^B leak).
            try:
                b = os.read(fd, 1)
            except OSError:
                time.sleep(0.05)
                continue
            if not b:
                time.sleep(0.05)
                continue
            try:
                ch = b.decode("utf-8", "ignore")
            except Exception:
                continue
            if not ch:
                continue
            # ── LOGIN GATE — everything below needs the password ──
            if not LOGIN["ok"]:
                if ch in ("\r", "\n"):
                    if LOGIN["buf"].strip() == LOGIN_PASSWORD:
                        LOGIN["ok"] = True
                        LOGIN["phase"] = "intro"
                        LOGIN["intro_t0"] = time.time()
                    else:
                        LOGIN["tries"] += 1
                        LOGIN["buf"] = ""
                    RENDER_NOW.set()
                elif ch in ("\x7f", "\x08"):
                    LOGIN["buf"] = LOGIN["buf"][:-1]
                    RENDER_NOW.set()
                elif ch == "\x03":
                    raise KeyboardInterrupt
                elif ch >= " " or ord(ch) > 127:
                    LOGIN["buf"] += ch
                    RENDER_NOW.set()
                continue
            # Ctrl+P → toggle palette
            if ch == "\x10":
                UI_STATE["mode"] = "palette" if UI_STATE["mode"] == "dash" else "dash"
                UI_STATE["sel"] = 0
                UI_STATE["ack"] = ""
                CHAT["buffer"] = ""   # no half-typed text leaks into palette nav
                RENDER_NOW.set()
                continue
            # palette mode: keys go to the palette
            if UI_STATE["mode"] == "palette":
                _palette_key(ch, fd)
                RENDER_NOW.set()
                continue
            # F1/F2/F3 → page switch (Alt+1..3 collided with Hyprland workspace
            # binds — F-keys are free at WM, foot (F5-F8 = pi), and kitty level,
            # and arrive as clean 3-4 byte ESC sequences the app can consume)
            if ch == "\x1b":
                import select as _sel
                r, _, _ = _sel.select([fd], [], [], 0.03)
                if r:
                    b2 = os.read(fd, 1).decode("utf-8", "ignore")
                    if b2 == "O":            # ESC O P/Q/R/S = F1/F2/F3/F4 (foot/kitty SS3)
                        f = os.read(fd, 1).decode("utf-8", "ignore")
                        m = {"P": 0, "Q": 1, "R": 2, "S": 3}.get(f)
                        if m is not None:
                            UI_STATE["page"] = m
                            RENDER_NOW.set()
                            continue
                    elif b2 == "[":          # ESC [ 11/12/13/14 ~ = F1/F2/F3/F4 (some terms)
                        b3 = os.read(fd, 1).decode("utf-8", "ignore")
                        if b3 in ("1",):
                            b4 = os.read(fd, 1).decode("utf-8", "ignore")
                            m = {"1": 0, "2": 1, "3": 2, "4": 3}.get(b4)
                            if m is not None:
                                UI_STATE["page"] = m
                                RENDER_NOW.set()
                                continue
                    # unknown sequence — drain quietly
                    while True:
                        r, _, _ = _sel.select([fd], [], [], 0.02)
                        if not r:
                            break
                        os.read(fd, 1)
                    continue
                # bare ESC (no continuation) — hand to the active page;
                # miclab owns it (back-stack: input→menu→lab→F1, 2026-09-03)
                if UI_STATE["mode"] == "palette":
                    UI_STATE["mode"] = "dash"
                    RENDER_NOW.set()
                    continue
                if UI_STATE["page"] == 3 and _miclab() is not None:
                    _miclab_key("\x1b")    # engine decides: back one level
                    RENDER_NOW.set()
                    continue
                _drain_escape(fd)
                continue
            # miclab page (F4): r/d/t/w/s/p/g act on the lab, ESC = back stack
            if UI_STATE["page"] == 3 and _miclab() is not None:
                if ch in ("\r", "\n"):
                    _miclab_key("\r")      # Enter submits path input
                    continue
                _miclab_key(ch)
                continue
            # dash mode: type-to-talk
            if ch in ("\r", "\n"):
                text = CHAT["buffer"].strip()
                CHAT["buffer"] = ""
                if text:
                    if text in ("/q", "/mute"):
                        CHAT["speak"] = not CHAT["speak"]
                        CHAT["status"] = "voice ON" if CHAT["speak"] else "voice MUTED (text only)"
                    elif text in ("/m", "/moonlight"):
                        CHAT["persona"] = "moonlight"
                        CHAT["status"] = "persona → moonlight"
                    elif text in ("/z", "/zero", "/zerotwo"):
                        CHAT["persona"] = "zero_two"
                        CHAT["status"] = "persona → zero_two"
                    elif CHAT["busy"]:
                        CHAT["status"] = "still thinking — one moment"
                        CHAT["buffer"] = text
                    else:
                        send_chat(text)
                RENDER_NOW.set()
            elif ch == "\t":
                CHAT["persona"] = "zero_two" if CHAT["persona"] == "moonlight" else "moonlight"
                CHAT["status"] = f"persona → {CHAT['persona']}"
                RENDER_NOW.set()
            elif ch in ("\x7f", "\x08"):
                CHAT["buffer"] = CHAT["buffer"][:-1]
                RENDER_NOW.set()
            elif ch == "\x03":
                raise KeyboardInterrupt
            elif ch >= " " or ord(ch) > 127:
                CHAT["buffer"] += ch
                RENDER_NOW.set()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def make_textbox():
    """The text box: live input buffer + persona/mute indicators."""
    persona = CHAT["persona"]
    pcolor = C_MOONLIGHT if persona == "moonlight" else C_ZERO_TWO
    prompt = "002" if persona == "zero_two" else "🌙"
    line = Text()
    line.append(f" {prompt} ", style=f"bold {pcolor}")
    line.append("│ ", style=C_DIM)
    if CHAT["busy"]:
        line.append("⠋ ", style=C_WAITING)
    line.append(CHAT["buffer"], style="bold white")
    line.append("▌", style=C_ACCENT)
    status = Text()
    status.append(" ", style=C_DIM)
    if CHAT["status"]:
        status.append(CHAT["status"], style=C_DIM)
    if not CHAT["speak"]:
        status.append("  🔇 muted", style=C_WAITING)
    content = Text()
    content.append_text(line)
    content.append("\n")
    content.append_text(status)
    border = C_WAITING if CHAT["busy"] else pcolor
    return Panel(content, title="[bold]TYPE TO TALK[/]", border_style=border, box=box.ROUNDED)


# ── Ctrl+P palette ────────────────────────────────────────────
def get_config():
    return curl_json("http://127.0.0.1:8760/config")


def palette_items():
    """Live registry: (section, label, value, kind, key). Values are REAL."""
    cfg = get_config() or {}
    try:
        cur_mode = open("/tmp/starlight_voice_mode").read().strip() or "both"
    except OSError:
        cur_mode = "both"
    wake_thr = (cfg.get("wake") or {}).get("threshold", {})
    wm = float(wake_thr.get("moonlight", 0.3))
    wz = float(wake_thr.get("zero_two", 0.3))
    vad = (cfg.get("vad") or {})
    bi = (cfg.get("barge_in") or {})
    mic_lbl = "analog"
    try:
        st = get_voice_loop_stats() or {}
        mic_lbl = (st.get("capture") or {}).get("device_label", "analog")
    except Exception:
        pass
    return [
        ("VOICE", "Wake words", "on" if wm <= 0.5 else "off", "toggle", "wake"),
        ("VOICE", "Wake sensitivity", "high" if wm <= 0.22 else ("normal" if wm <= 0.3 else "off"), "cycle", "wake_sens"),
        ("VOICE", "Wake thr · moonlight", f"{wm:.2f}", "cycle", "wake_moon"),
        ("VOICE", "Wake thr · zero_two", f"{wz:.2f}", "cycle", "wake_zt"),
        ("VOICE", "Semantic VAD", "on" if vad.get("semantic_enabled", True) else "off", "toggle", "semantic"),
        ("VOICE", "VAD silence", f"{float(vad.get('silence_threshold', 0.9)):.1f}s", "cycle", "vad_sil"),
        ("VOICE", "Barge-in RMS", f"{float(bi.get('rms_threshold', 0.06)):.2f}", "cycle", "bi_rms"),
        ("VOICE", "Backchannels", "on" if (cfg.get("backchannel") or {}).get("enabled", True) else "off", "toggle", "backchannel"),
        ("VOICE", "AEC", "on" if (cfg.get("aec") or {}).get("enabled", True) else "off", "toggle", "aec"),
        ("PIPELINE", "LLM mode", cur_mode, "cycle", "llm_mode"),
        ("PIPELINE", "ASR model (Parakeet)", "on" if is_active("parakeet-asr") else "off", "toggle", "asr_model"),
        ("PIPELINE", "TTS voices (GPU)", "on" if is_active("moonlight-tts") else "off", "toggle", "tts_restart"),
        ("PIPELINE", "Local LLM (Qwen)", "on" if is_active("starlight-llm") else "off", "toggle", "llm_model"),
        ("PIPELINE", "Pocket workers (CPU)", "on" if is_active("pocket-tts") else "off", "toggle", "pocket"),
        ("PIPELINE", "Mic input", mic_lbl, "cycle", "mic"),
        ("TEST", "Fire wake · moonlight", "→", "action", "test_moon"),
        ("TEST", "Fire wake · zero_two", "→", "action", "test_zt"),
        ("TEST", "Speak test (qiqi)", "→", "action", "speak_test"),
        ("TEST", "Worker · eponine joke", "→", "action", "worker_eponine"),
        ("UI", "Refresh interval", f"{int(REFRESH_INTERVAL*1000)}ms", "cycle", "refresh"),
    ]


def _post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=5)


def _cycle_f(cur, lo, hi, step):
    v = float(cur) + step
    return round(lo, 2) if v > hi else round(v, 2)


def _ack(msg):
    UI_STATE["ack"] = msg
    UI_STATE["ack_ts"] = time.time()


def do_palette_action(kind):
    """Execute the selected row: 'toggle' (Enter/Space) or 'cycle' (Tab)."""
    items = palette_items()
    if not items or UI_STATE["sel"] >= len(items):
        return
    sec, label, val, vkind, key = items[UI_STATE["sel"]]
    try:
        if key == "wake":
            on = not (val == "on")
            _post("http://127.0.0.1:8760/config", {"wake_enabled": on})
            _ack(f"wake {'on' if on else 'off'} ✓")
        elif key in ("wake_moon", "wake_zt"):
            who = "moonlight" if key == "wake_moon" else "zero_two"
            v = _cycle_f(val, 0.10, 0.90, 0.05) if kind == "cycle" else float(val)
            _post("http://127.0.0.1:8760/config",
                  {"wake": {"threshold": {who: v}}})
            _ack(f"{who} thr {v:.2f} ✓")
        elif key == "wake_sens":
            # Sensitivity presets: high (0.22/0.10) → normal (0.30/0.15) → strict (0.40/0.20)
            presets = {"high": ("normal", 0.30, 0.15),
                       "normal": ("strict", 0.40, 0.20),
                       "strict": ("high", 0.22, 0.10)}
            nxt, m, z = presets.get(val, ("high", 0.22, 0.10))
            _post("http://127.0.0.1:8760/config",
                  {"wake": {"threshold": {"moonlight": m, "zero_two": z}}})
            _ack(f"wake sensitivity → {nxt} (m {m}/zt {z}) ✓")
        elif key == "semantic":
            on = val != "on"
            _post("http://127.0.0.1:8760/config",
                  {"vad": {"semantic_enabled": on}})
            _ack(f"semantic vad {'on' if on else 'off'} ✓")
        elif key == "backchannel":
            on = val != "on"
            _post("http://127.0.0.1:8760/config",
                  {"backchannel": {"enabled": on}})
            _ack(f"backchannels {'on' if on else 'off'} ✓")
        elif key == "aec":
            on = val != "on"
            _post("http://127.0.0.1:8760/config",
                  {"aec": {"enabled": on}})
            _ack(f"aec {'on' if on else 'off'} ✓")
        elif key == "tts_restart":
            subprocess.run(["systemctl", "--user", "restart", "moonlight-tts"],
                           capture_output=True)
            _ack("tts engine restarting (voice back in ~60s) ✓")
        elif key == "vad_sil":
            v = _cycle_f(val.rstrip("s"), 0.3, 3.0, 0.1)
            _post("http://127.0.0.1:8760/config",
                  {"vad": {"silence_threshold": v}})
            _ack(f"vad silence {v:.1f}s ✓")
        elif key == "bi_rms":
            v = _cycle_f(val, 0.02, 0.20, 0.01)
            _post("http://127.0.0.1:8760/config",
                  {"barge_in": {"rms_threshold": v}})
            _ack(f"barge-in rms {v:.2f} ✓")
        elif key == "llm_mode":
            nxt = {"local": "omni", "omni": "both", "both": "local"}[val]
            with open("/tmp/starlight_voice_mode", "w") as f:
                f.write(nxt)
            _ack(f"llm mode → {nxt} ✓")
        elif key == "asr_model":
            on = val != "on"
            subprocess.run(["systemctl", "--user", "start" if on else "stop", "parakeet-asr"],
                           capture_output=True)
            _ack(f"asr model {'loading (~2min)' if on else 'off — VRAM freed'} ✓")
        elif key == "llm_model":
            on = val != "on"
            subprocess.run(["systemctl", "--user", "start" if on else "stop", "starlight-llm"],
                           capture_output=True)
            _ack(f"local llm {'on (~780MB)' if on else 'off'} ✓")
        elif key == "gpu":
            on = val != "loaded"
            for svc in ("parakeet-asr", "moonlight-tts"):
                subprocess.run(["systemctl", "--user", "start" if on else "stop", svc],
                               capture_output=True)
            _ack(f"gpu models {'loaded' if on else 'unloaded'} ✓")
        elif key == "pocket":
            on = val != "on"
            subprocess.run(["systemctl", "--user", "start" if on else "stop",
                            "pocket-tts", "pocket-persona-adapter"], capture_output=True)
            _ack(f"pocket workers {'on' if on else 'off'} ✓")
        elif key == "tts_restart":
            on = val != "on"
            if on:
                subprocess.run(["systemctl", "--user", "restart", "moonlight-tts"],
                               capture_output=True)
                _ack("tts voices restarting (~60s) ✓")
            else:
                subprocess.run(["systemctl", "--user", "stop", "moonlight-tts"],
                               capture_output=True)
                _ack("tts voices off — ~3GB VRAM freed ✓")
        elif key == "mic":
            dev = "analog" if val == "default" else "default"
            _post("http://127.0.0.1:8760/mic", {"device": dev})
            _ack(f"mic → {dev} (voice loop restarting)")
        elif key == "test_moon":
            _post("http://127.0.0.1:8760/wake/test", {"persona": "moonlight"})
            _ack("moonlight wake fired — speak now")
        elif key == "test_zt":
            _post("http://127.0.0.1:8760/wake/test", {"persona": "zero_two"})
            _ack("zero_two wake fired — speak now")
        elif key == "speak_test":
            threading.Thread(target=lambda: _post(
                "http://127.0.0.1:8760/chat",
                {"text": "say hello", "persona": "moonlight", "speak": True, "wait": False}),
                daemon=True).start()
            _ack("qiqi speaking — listen")
        elif key == "worker_eponine":
            threading.Thread(target=lambda: _post(
                "http://127.0.0.1:8760/chat",
                {"text": "have eponine tell me a joke", "persona": "moonlight", "speak": True, "wait": False}),
                daemon=True).start()
            _ack("eponine on the line — listen")
        elif key == "refresh":
            global REFRESH_INTERVAL
            i = REFRESH_CYCLES.index(int(REFRESH_INTERVAL * 1000)) if int(REFRESH_INTERVAL * 1000) in REFRESH_CYCLES else 0
            nxt = REFRESH_CYCLES[(i + 1) % len(REFRESH_CYCLES)] if kind == "cycle" else REFRESH_CYCLES[0]
            REFRESH_INTERVAL = nxt / 1000.0
            _ack(f"refresh {nxt}ms ✓")
    except Exception as e:
        _ack(f"✗ {e}")


def _palette_key(ch, fd):
    """Handle a key while the palette is open.

    Arrows arrive as 3-byte sequences (ESC [ A / ESC [ B). Consume the
    WHOLE sequence — treating the leading ESC as 'close' leaks the
    leftover [ / B bytes into the chat buffer (the '^B' bug). Bare ESC
    (no continuation within 30ms) = user pressed Esc → close.
    """
    import select
    n = len(palette_items())
    if ch == "\x1b":
        r, _, _ = select.select([fd], [], [], 0.03)
        if r:
            b2 = os.read(fd, 1)
            if b2 == b"[":
                b3 = os.read(fd, 1)
                f = b3.decode("utf-8", "ignore")
                if f == "A":
                    UI_STATE["sel"] = max(0, UI_STATE["sel"] - 1)
                elif f == "B":
                    UI_STATE["sel"] = min(n - 1, UI_STATE["sel"] + 1)
                return
            while True:  # unknown sequence — drain quietly
                r, _, _ = select.select([fd], [], [], 0.02)
                if not r:
                    break
                os.read(fd, 1)
            return
        UI_STATE["mode"] = "dash"  # bare ESC → close
        return
    if ch == "k":
        UI_STATE["sel"] = max(0, UI_STATE["sel"] - 1)
    elif ch == "j":
        UI_STATE["sel"] = min(n - 1, UI_STATE["sel"] + 1)
    elif ch == "q":
        UI_STATE["mode"] = "dash"
    elif ch in ("\r", "\n", " "):
        do_palette_action("toggle")
    elif ch == "\t":
        do_palette_action("cycle")


def build_palette():
    """The Ctrl+P overlay: a scrollable live-value control table."""
    items = palette_items()
    table = Table.grid(padding=(0, 2, 0, 1))
    table.add_column(width=2, justify="center")  # cursor
    table.add_column(min_width=24)               # label
    table.add_column(min_width=12, justify="right")  # value

    # 12-row scroll window around the selection
    win = items[max(0, UI_STATE["sel"] - 5):max(0, UI_STATE["sel"] - 5) + 12]
    offset = items.index(win[0]) if win else 0
    last_sec = None
    for i, (sec, label, val, vkind, key) in enumerate(win):
        idx = offset + i
        row = []
        if sec != last_sec:
            table.add_row(Text("─", style=C_DIM), Text(sec, style=f"bold {C_ACCENT}"), Text(""))
            last_sec = sec
        sel = idx == UI_STATE["sel"]
        cur = Text("●" if sel else "○", style=f"bold {C_MOONLIGHT}" if sel else C_DIM)
        lab = Text(label, style=f"bold white on {C_BG}" if sel else "white")
        if vkind == "toggle":
            col = C_HEALTHY if val == "on" or val == "loaded" else C_FAILED
        else:
            col = C_ACCENT
        valt = Text(val, style=f"{col} on {C_BG}" if sel else col)
        row = [cur, lab, valt]
        table.add_row(*row)

    hidden = len(items) - len(win)
    foot = Text()
    foot.append(" ↑↓/jk move · ⏎/space toggle · tab cycle · esc close ", style=C_DIM)
    if hidden > 0:
        foot.append(f"· {hidden} more ", style=C_WAITING)
    if UI_STATE["ack"] and (time.time() - UI_STATE["ack_ts"] < 3.0):
        foot.append(f"  {UI_STATE['ack']}", style=C_HEALTHY)

    content = Text.assemble(Text(" "))
    layout = Layout()
    layout.split_column(
        Layout(name="title", size=3),
        Layout(name="body"),
        Layout(name="foot", size=3),
    )
    layout["title"].update(Panel(
        Align.center(Text("⚙ CONTROL PALETTE", style=f"bold {C_MOONLIGHT}")),
        border_style=C_MOONLIGHT, box=box.ROUNDED))
    layout["body"].update(Panel(table, border_style=C_DIM, box=box.ROUNDED))
    layout["foot"].update(Align.center(foot))
    return layout


def make_tts_panel():
    """Persona voice registry — who speaks, on which engine, fallback state."""
    h = curl_json("http://127.0.0.1:9880/health") or {}
    loaded = h.get("voices_loaded", [])
    pocket = is_active("pocket-tts") and is_active("pocket-persona-adapter")
    content = Text()
    rows = [
        ("🌙 moonlight", "qiqi", C_MOONLIGHT, "qiqi"),
        ("🩷 zero_two", "mi* borrowed", C_ZERO_TWO, "mi"),
        ("✨ mi", "mi (Hu Tao)", C_WAITING, "mi"),
    ]
    for name, voice, col, check in rows:
        content.append(f"  {name}", style=col)
        resident = check in loaded
        content.append(f"  {voice:<14}", style=C_DIM)
        content.append("resident\n" if resident else "cold\n",
                       style=C_HEALTHY if resident else C_DIM)
    content.append("  fallback ", style=C_DIM)
    content.append("Pocket TTS ✓\n" if pocket else "Pocket TTS ✗\n",
                   style=C_HEALTHY if pocket else C_FAILED)
    return Panel(content, title="[bold]TTS VOICES[/]", border_style=C_ZERO_TWO, box=box.ROUNDED)


def make_her_mind(max_lines=2):
    """Live reasoning buffer — what she's thinking right now (word-wrapped)."""
    d = curl_json("http://127.0.0.1:8760/thinking")
    content = Text()
    txt = ""
    style = C_DIM
    if d and d.get("active") and d.get("text"):
        txt, style = str(d["text"]), f"italic {C_ACCENT}"
    elif d and d.get("last_text"):
        txt = str(d["last_text"])
    if txt:
        content.append_text(wrap_text(txt, 44, max_lines, style))
    else:
        content.append("  (quiet)", style=C_DIM)
    return Panel(content, title="[bold]HER MIND[/]", border_style=C_ACCENT, box=box.ROUNDED)


def make_last_turn():
    """Last transcript + response — FULL reply, word-wrapped to the panel."""
    data = curl_json("http://127.0.0.1:8760/last_result")

    content = Text()
    if data and data.get("transcript"):
        transcript = str(data.get("transcript", ""))
        response = str(data.get("response", ""))
        persona = data.get("persona", "")
        her_color = C_MOONLIGHT if persona == "moonlight" else C_ZERO_TWO
        content.append_text(wrap_text("you: " + transcript, 44, 1, C_DIM))
        content.append("\n")
        content.append_text(wrap_text("her: " + response, 44, 4, her_color))
    else:
        content.append("(no turns yet — say 'moonlight')\n", style=C_DIM)

    # Anticipation — her top prediction as a subtle next-up suggestion
    pred = curl_json("http://127.0.0.1:8760/predict")
    p = (pred or {}).get("predictions") or []
    if p:
        top = p[0]
        content.append(f"\n  ▶ next: {top.get('suggestion', '')[:40]}", style=f"dim {C_MOONLIGHT}")

    return Panel(content, title="[bold]LAST TURN[/]", border_style=C_ACCENT, box=box.ROUNDED)


def make_memory():
    """Per-persona memory context + persistent log stats."""
    data = curl_json("http://127.0.0.1:8760/memory")

    content = Text()
    if data:
        turns = data.get("turns_per_persona") or {}
        log_entries = data.get("log_entries", 0)
        content.append("  🌙 moonlight  ", style=C_MOONLIGHT)
        content.append(f"{turns.get('moonlight', 0)} in ctx\n", style=C_DIM)
        content.append("  🩷 zero_two   ", style=C_ZERO_TWO)
        content.append(f"{turns.get('zero_two', 0)} in ctx\n", style=C_DIM)
        content.append(f"  log {log_entries} turns · persists ✓\n", style=C_DIM)
    else:
        content.append("  memory offline\n", style=C_DIM)

    return Panel(content, title="[bold]MEMORY[/]", border_style=C_MOONLIGHT, box=box.ROUNDED)


def make_pipeline_flow():
    """Visual pipeline flow diagram with live state."""
    # Check each stage
    mic_ok = True  # mic is always on
    wake_ok = is_active("starlight-voice-loop")
    asr_ok = is_active("parakeet-asr")
    llm_local = is_active("starlight-llm")
    omni_ok = curl_json("http://127.0.0.1:20128/v1/models") is not None
    tts_q = is_active("moonlight-tts")
    tts_fb = is_active("pocket-tts") and is_active("pocket-persona-adapter")

    mode = get_mode()
    # Which LLM is active?
    if mode == "local":
        llm_active = llm_local
        llm_label = "LLM LOCAL"
    elif mode == "omni":
        llm_active = omni_ok
        llm_label = "LLM OMNI"
    else:
        llm_active = omni_ok or llm_local
        llm_label = "LLM BOTH"

    stages = [
        ("MIC", mic_ok, C_MOONLIGHT),
        ("WAKE", wake_ok, C_MOONLIGHT),
        ("VERIFY", wake_ok, C_ZERO_TWO),
        ("ASR", asr_ok, C_ACCENT),
        (llm_label, llm_active, C_WAITING),
        ("TTS", tts_q or tts_fb, C_ZERO_TWO),
        ("SPEAK", tts_q or tts_fb, C_HEALTHY),
    ]

    content = Text()
    content.append("  ")
    for i, (label, active, color) in enumerate(stages):
        if active:
            content.append(f" [{label}] ", style=f"bold {color} on {C_BG}")
        else:
            content.append(f" [{label}] ", style=f"{C_DIM} on {C_BG}")
        if i < len(stages) - 1:
            content.append("→", style=C_DIM if not (active and stages[i+1][1]) else C_HEALTHY)
            content.append(" ")
    content.append("\n")

    # PERF latency from voice loop
    perf = curl_json("http://127.0.0.1:8760/perf")
    if perf and perf.get("avg_total_ms", 0) > 0:
        stage_ms = perf.get("avg_stage_ms") or {}
        content.append(
            f"   ASR {stage_ms.get('asr', 0):.0f}ms"
            f" · LLM ttft {stage_ms.get('llm_ttft', 0):.0f}ms"
            f" · total {perf.get('avg_total_ms', 0):.0f}ms\n",
            style=C_DIM,
        )
    else:
        content.append("   Latency: no turns yet\n", style=C_DIM)

    # Latency estimate
    content.append(f"\n  Latency (warm): ", style=C_DIM)
    if wake_ok and asr_ok and llm_active and (tts_q or tts_f):
        content.append("~1.5s wake→speak\n", style=C_HEALTHY)
    else:
        content.append("pipeline incomplete\n", style=C_FAILED)

    return Panel(content, title="[bold]PIPELINE FLOW[/]", border_style=C_ACCENT, box=box.ROUNDED)


def make_llm_mode():
    """Current LLM mode panel."""
    mode = get_mode()
    content = Text()

    mode_info = {
        "both": ("CLOUD + LOCAL", C_MOONLIGHT, "OmniRouter primary · Qwen3.5-0.8B fallback"),
        "local": ("LOCAL ONLY", C_HEALTHY, "Qwen3.5-0.8B GPU · ~100ms short turns · zero cloud"),
        "omni": ("CLOUD ONLY", C_ACCENT, "OmniRouter, smart, zero VRAM"),
    }
    label, color, desc = mode_info.get(mode, ("???", C_WAITING, "unknown"))
    content.append(f"  Active: ", style=C_DIM)
    content.append(f"{label}\n", style=f"bold {color}")
    content.append(f"  {desc}\n", style=C_DIM)

    # Quick switch hint
    content.append(f"\n  Switch: ", style=C_DIM)
    content.append("starlight voice mode <local|omni|both>\n", style="white")

    # Organism vitality (from /body — the living self-model)
    body = curl_json("http://127.0.0.1:8760/body")
    if body:
        alive = len((body.get("cells") or {}).get("alive", []))
        content.append("\n  ❤ vitality ", style=C_DIM)
        content.append(f"{body.get('vitality', 0)}", style=f"bold {C_HEALTHY}")
        content.append(f" · {alive} cells", style=C_DIM)

    return Panel(content, title="[bold]HER STATE[/]", border_style=color, box=box.ROUNDED)


# ── SYSTEM page panels ─────────────────────────────────────────
def make_sys_alerts():
    """Live system alerts from /sysmon — what SystemMonitor is watching."""
    d = curl_json("http://127.0.0.1:8760/sysmon") or {}
    alerts = d.get("alerts") or []
    snap = d.get("snapshot") or {}
    content = Text()
    dp = float(snap.get("disk_pct", 0))
    rp = float(snap.get("ram_pct", 0))
    sp = float(snap.get("swap_pct", 0))
    content.append("  disk ", style=C_DIM)
    content.append(f"{dp:.0f}%", style=C_HEALTHY if dp < 85 else C_FAILED)
    content.append(" · RAM ", style=C_DIM)
    content.append(f"{rp:.0f}%", style=C_HEALTHY if rp < 85 else C_WAITING)
    content.append(" · swap ", style=C_DIM)
    content.append(f"{sp:.0f}%\n", style=C_WAITING if sp > 40 else C_DIM)
    content.append("  load ", style=C_DIM)
    content.append(f"{snap.get('load', 0):.1f}", style=C_DIM)
    content.append(f" · VRAM {snap.get('vram_used', 0)}/6144MB · disk free {snap.get('disk_free_gb', 0):.0f}G\n", style=C_DIM)
    if alerts:
        content.append("\n", style="")
        for a in alerts[:5]:
            lvl = a.get("level", "")
            col = C_FAILED if lvl == "crit" else C_WAITING
            content.append(f"  ▲ {a.get('key', '?')}: {str(a.get('msg', a.get('detail', '')))[:46]}\n", style=col)
    else:
        content.append("\n  ✓ no alerts", style=C_HEALTHY)
    return Panel(content, title="[bold]SYSTEM ALERTS[/]", border_style=C_HEALTHY, box=box.ROUNDED)


def make_organism():
    """The living self-model — vitality, heart, engine, mic."""
    body = curl_json("http://127.0.0.1:8760/body") or {}
    hb = curl_json("http://127.0.0.1:8760/heartbeat") or {}
    content = Text()
    vit = body.get("vitality", 0)
    alive = len((body.get("cells") or {}).get("alive", []))
    content.append("  ❤ vitality ", style=C_DIM)
    content.append(f"{vit}", style=f"bold {C_HEALTHY}")
    content.append(f" · {alive} cells alive\n", style=C_DIM)
    beats = len(hb.get("beats", []))
    content.append("  ♥ heart ", style=C_DIM)
    content.append(f"{beats} beats", style=C_HEALTHY if beats else C_DIM)
    content.append("\n\n  engine ", style=C_DIM)
    try:
        m = curl_json("http://127.0.0.1:8771/health") or {}
        up = m.get("uptime_s", 0)
        content.append(f"up {int(up//60)}m", style=C_HEALTHY)
    except Exception:
        content.append("offline", style=C_FAILED)
    try:
        st = get_voice_loop_stats() or {}
        dev = (st.get("capture") or {}).get("device_label", "?")
        content.append(f" · mic {dev}\n", style=C_DIM)
    except Exception:
        content.append("\n", style=C_DIM)
    return Panel(content, title="[bold]ORGANISM[/]", border_style=C_MOONLIGHT, box=box.ROUNDED)


def _load_workers():
    """Read the workers registry directly from voices.yaml."""
    try:
        import yaml
        with open(os.path.expanduser("~/.hermes/moonlight-tts/voices.yaml")) as f:
            return (yaml.safe_load(f) or {}).get("workers", {}) or {}
    except Exception:
        return {}


def make_workers():
    """The 26 Pocket voice workers — grouped by supervisor, roles, online state."""
    workers = _load_workers()
    try:
        avail = curl_json("http://127.0.0.1:9881/health") or {}
        avail_voices = set(avail.get("voices", []))
    except Exception:
        avail_voices = set()
    content = Text()
    sup_col = {"moonlight": C_MOONLIGHT, "zero_two": C_ZERO_TWO, "mi": C_WAITING}
    for sup in ("moonlight", "zero_two", "mi"):
        staff = {k: v for k, v in workers.items() if v.get("supervisor") == sup}
        if not staff:
            continue
        content.append(f"\n  {sup.upper()}'S STAFF ({len(staff)})\n", style=f"bold {sup_col.get(sup, C_DIM)}")
        for name, w in list(staff.items())[:14]:
            online = w.get("pocket_voice", "") in avail_voices
            content.append("  ● " if online else "  ○ ", style=C_HEALTHY if online else C_DIM)
            content.append(f"{name:<16}", style="white")
            content.append(f"{w.get('role', '')[:40]}\n", style=C_DIM)
    return Panel(content, title=f"[bold]WORKERS — {len(workers)} pocket voices[/]",
                 border_style=C_ACCENT, box=box.ROUNDED)


# ── Login + intro renderers ───────────────────────────────────
# ── Starfield + comet state (login + intro backdrop) ─────────────────────
import random as _random

STARS = []          # (x, y, brightness) — x advances right, wraps
for _ in range(60):
    STARS.append([_random.uniform(0, 1), _random.uniform(0, 1), _random.uniform(0.3, 1.0)])
COMET = {"x": -0.15, "y": 0.12, "active": False, "next": 3.0}


def _starfield_lines(width, height, t):
    """Animated backdrop: twinkling stars + occasional shooting star with tail.
    Returns a list of pre-rendered Text rows."""
    rows = []
    for ry in range(height):
        line = [" "] * width
        for sx, sy, sb in STARS:
            if abs(sy * height - ry) > 0.6:
                continue
            col = int(sx * width) % width
            tw = 0.55 + 0.45 * abs(_random.random())
            if (t * (0.4 + sb * 0.6)) % 2 < 1.4:
                line[col] = "·" if sb < 0.55 else ("✦" if sb > 0.85 else "•")
        rows.append(line)
    # shooting star: sweeps left→right every ~8s with a bright tail
    phase = (t % 8.0)
    if phase < 1.8:
        prog = phase / 1.8
        cx = int(prog * (width + 14)) - 12
        cy = int(0.12 * height + prog * height * 0.35)
        for tail in range(7):
            tx = cx - tail * 3
            if 0 <= tx < width and 0 <= cy < height:
                ch = "✹" if tail == 0 else ("★" if tail < 3 else ("·" if tail < 5 else " "))
                if ch != " ":
                    rows[cy][tx] = ch
    # moon: a bright disc drifting slowly near the top-right
    mx = int(width * 0.78)
    my = int(height * 0.28)
    if my < height and mx + 2 < width:
        rows[my][mx] = "☾"
    return rows


def _row_to_text(line, width, t):
    out = Text()
    for ch in line:
        if ch in "·":
            out.append(ch, style=f"dim {C_MOONLIGHT}")
        elif ch == "•":
            out.append(ch, style=C_MOONLIGHT)
        elif ch == "✦":
            out.append(ch, style=f"bold {C_ACCENT}")
        elif ch == "✹":
            out.append(ch, style=f"bold {C_ACCENT}")
        elif ch == "★":
            out.append(ch, style=C_MOONLIGHT)
        elif ch == "☾":
            out.append(ch, style=f"bold {C_MOONLIGHT}")
        else:
            out.append(" ", style="")
    return out


def make_login():
    """The access gate — starfield backdrop, shooting-star comet, moon, pulsing emblem."""
    try:
        w = console.size.width
        h = max(console.size.height - 6, 20)
    except Exception:
        w, h = 100, 24
    t = time.time()
    content = Text()
    rows = _starfield_lines(max(w - 4, 40), h, t)
    # overlay the login text into the middle rows (replace rows)
    mid = h // 2
    phase = "🌙" if int(t * 1.25) % 2 == 0 else "🌒"
    title_row = Text(f"  {phase}  STARLIGHT ENGINE", style=f"bold {C_MOONLIGHT}")
    pass_row = Text()
    pass_row.append("     password ", style=C_DIM)
    pass_row.append("●" * len(LOGIN["buf"]), style=C_ACCENT)
    pass_row.append("▌", style=C_DIM)
    # render rows list, then patch middle
    out_rows = [_row_to_text(l, max(w - 4, 40), t) for l in rows[:h]]
    if mid - 2 < h:
        out_rows[mid - 2] = title_row
    if mid - 1 < h:
        out_rows[mid - 1] = Text("")
    if mid < h:
        out_rows[mid] = pass_row
    if mid + 1 < h:
        warn = Text("")
        if LOGIN["tries"]:
            warn.append(f"      ⚠ access denied ×{LOGIN['tries']}", style=C_FAILED)
        out_rows[mid + 1] = warn
    if mid + 2 < h:
        out_rows[mid + 2] = Text("      [ password + Enter ]", style=C_DIM)
    for r in out_rows:
        content.append_text(r)
        content.append("\n")
    return Panel(content, title="[bold]ACCESS[/]", border_style=C_MOONLIGHT, box=box.DOUBLE)


def make_intro():
    """Ultron-style boot: starfield + moon + universe lines staggering in."""
    try:
        w = console.size.width
        h = max(console.size.height - 6, 20)
    except Exception:
        w, h = 100, 24
    t = time.time() - LOGIN.get("intro_t0", time.time())
    shown = int(t / 0.35)
    rows = _starfield_lines(max(w - 4, 40), h, time.time())
    out_rows = [_row_to_text(l, max(w - 4, 40), time.time()) for l in rows[:h]]
    # center the boot lines over the starfield
    start = max(h // 2 - len(INTRO_LINES) // 2, 1)
    for i, (line, kind) in enumerate(INTRO_LINES):
        if i > shown:
            break
        r = start + i
        if r >= h:
            break
        if not line:
            continue
        if kind == "frame":
            out_rows[r] = Text(line, style=C_DIM)
        elif kind == "title":
            out_rows[r] = Text(line, style=f"bold {C_MOONLIGHT}")
        elif kind == "ok":
            out_rows[r] = Text(line, style=f"bold {C_HEALTHY}")
        elif kind == "accent":
            out_rows[r] = Text(line, style=f"bold {C_ACCENT}")
        else:
            out_rows[r] = Text(line, style=C_DIM)
    if shown >= len(INTRO_LINES) and t > len(INTRO_LINES) * 0.35 + 1.2:
        LOGIN["phase"] = "dash"
    content = Text()
    for r in out_rows:
        content.append_text(r)
        content.append("\n")
    return Panel(content, title="[bold]BOOT[/]", border_style=C_MOONLIGHT, box=box.ROUNDED)


# ── Mic Lab page (F4) ─────────────────────────────────────────
try:
    from engines.voice.moon.miclab import MicLab as _MicLabEngine
    from engines.voice.moon.miclab import IMPORT_DIR as _MICLAB_IMPORT
except Exception:
    _MicLabEngine = None
    _MICLAB_IMPORT = None

_MICLAB = {"lab": None}


def _miclab():
    """Lazy singleton of the MicLab engine (import-safe if deps missing)."""
    if _MicLabEngine is None:
        return None
    if _MICLAB["lab"] is None:
        _MICLAB["lab"] = _MicLabEngine(notify=_ack)
    return _MICLAB["lab"]


def _miclab_reload():
    """Hot-reload the miclab engine (2026-09-02): x on the F4 page re-imports
    engines/voice/moon/miclab.py and rebuilds the singleton, so engine fixes
    land in a RUNNING voice UI with no relaunch."""
    global _MicLabEngine
    try:
        import importlib
        import engines.voice.moon.miclab as _m
        importlib.reload(_m)
        _MicLabEngine = _m.MicLab
        _MICLAB["lab"] = None
        _ack("miclab engine reloaded")
    except Exception as e:
        _ack(f"miclab reload failed: {e}")


def make_miclab_panel():
    """The F4 page: record → score → diagnose → autotune → promote → retrain."""
    lab = _miclab()
    if lab is None:
        body = Text(" miclab engine unavailable (engines/voice/moon/miclab.py)",
                    style=C_FAILED)
        return Panel(body, title="[bold]MIC LAB[/]", border_style=C_FAILED,
                     box=box.ROUNDED)
    if lab.mode == "menu" and not lab.lines:
        lab.lines = [
            "teach her to wake when YOU say the word.",
            "pick a section — ESC always goes back:",
            "",
            "r  RECORD — she counts down, you speak, she grades",
            "   every take ✓/✗ and re-asks the bad ones",
            "i  TRAIN — give her recordings (import files or",
            "   record new), then she practices (trains) on them",
            "d  DIAGNOSE — she's ignoring you? find out why:",
            "   checks mic, speech-gate and both word models",
            "t  AUTOTUNE — fixes mic loudness automatically",
            "",
            "new here? t once, then r a few takes, then i → g.",
        ]
    # inline ack (promote/retrain/reload notices) — visible ON the F4 page
    ack = ""
    if UI_STATE.get("ack") and (time.time() - UI_STATE.get("ack_ts", 0) < 6.0):
        ack = UI_STATE["ack"]

    grid = Table.grid(padding=(0, 2))
    grid.add_column(ratio=3)               # section body
    grid.add_column(ratio=1)               # live meters rail
    grid.add_row(_lab_body(lab, ack), _lab_rail(lab))

    title, border = _lab_chrome(lab)
    hint = _lab_hints(lab)
    body = Group(grid, Text(""), Align.center(hint))
    return Panel(body, title=title, border_style=border, box=box.ROUNDED,
                 padding=(0, 1))


def _lab_chrome(lab):
    """Breadcrumb title + state border. Orientation, not decoration."""
    dot, dstyle = "○", C_MOONLIGHT
    if lab.worker and lab.worker.is_alive():
        dot, dstyle = "●", C_ACCENT
    elif lab.lines and any(("✗" in l or "FAILED" in l) for l in lab.lines[-3:]):
        dot, dstyle = "●", C_FAILED
    t = Text()
    t.append(" MIC LAB", style="bold #FAFAFA")
    where = _lab_where(lab)
    if where != "MIC LAB":
        t.append(" ▸ ", style=C_DIM)
        t.append(where, style=f"bold {C_ACCENT}")
    t.append("  ●  ", style=C_DIM)
    if lab.sub is None and lab.input_buf is None:
        t.append("esc F1", style=C_DIM)
    else:
        t.append("esc back", style=C_DIM)
    return t, dstyle


def _lab_where(lab):
    if lab.input_buf is not None:
        return "path input"
    return {None: "MIC LAB", "record": "RECORD", "train": "TRAIN",
            "diagnose": "DIAGNOSE", "tune": "AUTOTUNE"}.get(lab.sub, "MIC LAB")


_SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧"


def _lab_body(lab, ack):
    """Left column: menus as key-tables, input as prompt, busy as wizard."""
    out = []
    if ack:
        out.append(Text(f"● {ack}", style=f"bold {C_HEALTHY}"))
    if lab.input_buf is not None:
        # path-entry prompt with blinking block cursor (12fps toggle)
        cur = "█" if int(time.time() * 2) % 2 else " "
        row = Text()
        row.append(" path ▸ ", style=C_DIM)
        row.append(lab.input_buf, style="bold #FAFAFA")
        row.append(cur, style=f"bold {C_ACCENT}")
        out.append(row)
        for ln in lab.lines[-6:]:
            out.append(Text(ln, style=C_MUTED))
    elif lab.worker and lab.worker.is_alive():
        # busy: wizard progress + spinning status + tail log
        if getattr(lab, "cycles", None) is not None and lab.cycles_target:
            done, bad = lab.cycles_done, lab.cycles_bad
            total = done + bad
            seg = 12
            fill = round(seg * min(1.0, done / max(1, lab.cycles_target)))
            bar = Text()
            bar.append("━" * fill, style=C_HEALTHY)
            bar.append("╸", style=C_HEALTHY if fill else C_TRACK)
            bar.append("─" * (seg - fill), style=C_TRACK)
            out.append(Text(f" take {min(done + 1, lab.cycles_target)}"
                            f"/{lab.cycles_target}   ", style=C_MUTED)
                       .append(bar))
            out.append(Text(
                f" good {done} · bad {bad} · accuracy "
                f"{done / max(1, total):.0%}", style=C_DIM))
        sp = _SPIN[int(time.time() * 8) % len(_SPIN)]
        if lab._countdown:
            out.append(Text(f" {sp} in {lab._countdown}…",
                            style=f"bold {C_WAITING}"))
        else:
            out.append(Text(f" {sp} working…", style=f"bold {C_ACCENT}"))
        for ln in lab.lines[-8:]:
            out.append(_lab_line(ln))
    else:
        # menu mode: engine copy, keys pulled into a bold key column
        rows = []
        key_re = re.compile(r"^(\s{0,2})([a-z0-9])\s{2,}(.*)$")
        for ln in lab.lines[-18:]:
            m = key_re.match(ln)
            if m:
                row = Text()
                row.append(f" {m.group(2)} ", style=f"bold {C_ACCENT}")
                row.append(" " * (2 - len(m.group(2))))
                row.append(m.group(3), style=C_MUTED)
                rows.append(row)
            elif ln.strip():
                rows.append(_lab_line(ln, indent=" "))
            else:
                rows.append(Text(""))
        out.extend(rows)
    return Group(*out)


def _lab_line(ln, indent=" "):
    """One engine log line, colored by verdict glyphs."""
    style = C_MUTED
    if "✓" in ln or "PASS" in ln or "FINISHED" in ln:
        style = C_HEALTHY
    elif "✗" in ln or "BROKEN" in ln or "FAILED" in ln:
        style = C_FAILED
    elif "↓ hot" in ln or "↑ low" in ln:
        style = C_WAITING
    elif ln.startswith("  ") and ("gate" in ln or "word" in ln):
        style = C_DIM
    return Text(f"{indent}{ln}", style=style)


def _lab_spark(hist, width=22):
    """Tiny braille waveform (no rich.sparkline in the venv's rich)."""
    if not hist:
        return Text(" " * width, style=C_DIM)
    data = list(hist)[-width:]
    if len(data) < width:
        data = [0.0] * (width - len(data)) + data
    levels = " ⡀⡄⡆⡇"      # 4 quantization steps per column
    out = Text()
    for v in data:
        idx = min(3, int(v * 4))
        out.append(levels[idx], style=C_ACCENT)
    return out


def _lab_rail(lab):
    """Right column: room-noise sparkline, wake-score bars, pool stats."""
    global _LAB_RMS_HIST
    try:
        rms, vad, lasr, wake = get_mic_rms()
        _LAB_RMS_HIST.append(max(0.0, min(1.0, rms * 4)))
    except Exception:
        rms, wake = 0.0, {}
    cards = []
    # room noise
    sp = _lab_spark(_LAB_RMS_HIST)
    band = Text()
    band.append(" band ", style=C_DIM)
    try:
        from engines.voice.moon.miclab import AMBIENT_LO, AMBIENT_HI
        ok = rms > 0 and (AMBIENT_LO <= rms <= AMBIENT_HI)
        band.append(f"{AMBIENT_LO:.2f}–{AMBIENT_HI:.2f} ",
                    style="bold #FAFAFA")
        band.append("✓" if ok else "·", style=C_HEALTHY if ok else C_DIM)
    except Exception:
        band.append(f"{rms:.2f}", style="bold #FAFAFA")
    cards.append(Panel(Group(Text(" live", style=C_DIM), sp, band),
                       title="mic", title_align="left",
                       border_style=C_DIM, box=box.SIMPLE))
    # wake scores (live, from the running loop — not takes)
    rows = Text()
    sc = (wake or {}).get("scores") or {}
    th = (wake or {}).get("threshold") or {}
    if sc:
        for w in ("moonlight", "zero_two"):
            v = float(sc.get(w) or 0)
            t_ = float(th.get(w, 0.3))
            seg = 8
            fill = round(seg * min(1.0, v / max(t_, 0.01)))
            style = C_HEALTHY if v >= t_ else C_WAITING
            rows.append(f"{w[:9]:<9}", style=C_MUTED)
            rows.append("█" * fill, style=style)
            rows.append("·" * (seg - fill), style=C_TRACK)
            rows.append(f" {v:.2f}\n", style="bold #FAFAFA")
    else:
        rows.append(" no wake events yet", style=C_DIM)
    cards.append(Panel(rows, title="wake scores", title_align="left",
                       border_style=C_DIM, box=box.SIMPLE))
    # dataset pool
    try:
        n, ready = lab._pool_count(), lab._ready_count()
        ptxt = Text()
        ptxt.append(f"{lab.word}", style="bold #FAFAFA")
        ptxt.append(f"_pos  {n} trained\n", style=C_MUTED)
        ptxt.append(f"{ready} ready to add",
                    style=C_HEALTHY if ready else C_DIM)
    except Exception:
        ptxt = Text(" pool: n/a", style=C_DIM)
    cards.append(Panel(ptxt, title="dataset", title_align="left",
                       border_style=C_DIM, box=box.SIMPLE))
    return Group(*cards)


def _lab_hints(lab):
    """Context-sensitive key hints — only keys valid right now."""
    t = Text()
    def k(name, label, last=False):
        t.append(name, style="bold #FAFAFA")
        t.append(" " + label + ("  │  " if not last else ""), style=C_DIM)
    if lab.input_buf is not None:
        k("enter", "run")
        k("esc", "cancel to menu", last=True)
    elif lab.worker and lab.worker.is_alive():
        k("x", "stop after this take")
        k("esc", "back", last=True)
    elif lab.sub is None:
        k("r", "record")
        k("i", "train")
        k("d", "diagnose")
        k("t", "autotune")
        k("x", "reload engine")
        k("esc", "F1", last=True)
    else:
        k("esc", "back")
        k("x", "back")
        k("g", "go", last=True)
    return t


_LAB_RMS_HIST = collections.deque(maxlen=48)


def _miclab_key(ch):
    """Route dash keys to miclab while page 4 is active. ESC = back stack."""
    lab = _miclab()
    if lab is None:
        return
    if ch == "\x1b":
        # ESC = back stack — checked FIRST: the input-mode branch below
        # swallows control chars, and ESC must always mean "go back".
        # At lab root (no submenu, no input) ESC leaves to F1; anywhere
        # else the engine steps back one level. (2026-09-03)
        if lab.sub is None and lab.input_buf is None and lab.mode == "menu":
            UI_STATE["page"] = 0     # already at lab root → leave to F1
        else:
            lab.key(27)              # engine steps back: input→menu→root
        RENDER_NOW.set()
        return
    if lab.input_buf is not None:
        # path-entry mode: feed every printable key + Enter/Backspace
        if ch in ("\r", "\n"):
            lab.key(13)
        elif ch in ("\x7f", "\x08"):
            lab.key(127)
        elif ch >= " " or ord(ch) > 127:
            for c in ch:
                lab.key(ord(c))
        RENDER_NOW.set()
        return
    if ch.lower() == "x":   # commands are case-insensitive (Mono §2.2);
        if lab.sub is None and lab.input_buf is None:
            _miclab_reload()      # reload only makes sense at root
        else:
            lab.key(ord("x"))     # inside a section: abort/back
        RENDER_NOW.set()
        return
    if ch.lower() in ("r", "d", "t", "i", "g", "v", "m", "l", "e", "w", "s",
                      "p", "1", "2", "3", "4", "5", "6", "7", "8", "9"):
        lab.key(ord(ch.lower()))
        RENDER_NOW.set()


def make_footer():
    """Footer with controls."""
    footer = Text()
    footer.append("  ", style=C_DIM)
    footer.append("type + Enter", style="bold white")
    footer.append(" send  │  ", style=C_DIM)
    footer.append("Tab", style="bold white")
    footer.append(" persona  │  ", style=C_DIM)
    footer.append("Ctrl+P", style="bold white")
    footer.append(" palette  │  ", style=C_DIM)
    footer.append("F1·2·3·4", style="bold white")
    footer.append(" pages  │  ", style=C_DIM)
    footer.append("Ctrl+C", style="bold white")
    footer.append(" exit", style=C_DIM)
    return Align.center(footer)


def build_dashboard():
    """Build the page layout for the active page (F1 main / F2 system / F3 workers)."""
    page = PAGES[UI_STATE["page"]] if UI_STATE["page"] < len(PAGES) else "main"
    mode = get_mode()

    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body"),
        Layout(name="footer", size=1),
    )

    if page == "workers":
        # Single full-width workers registry
        layout["body"].update(make_workers())
        layout["header"].update(make_header(mode))
        layout["footer"].update(make_footer())
        return layout

    if page == "miclab":
        # Single full-width Mic Lab — record/score/diagnose/autotune/train
        layout["body"].update(make_miclab_panel())
        layout["header"].update(make_header(mode))
        layout["footer"].update(make_footer())
        return layout

    if page == "system":
        # Left: VRAM + services; Right: alerts + organism + her mind (full width)
        layout["body"].split_row(
            Layout(name="left"),
            Layout(name="right"),
        )
        layout["left"].split_column(
            Layout(make_vram_bar(), name="vram"),
            Layout(make_services(), name="services"),
        )
        layout["right"].split_column(
            Layout(make_sys_alerts(), name="alerts"),
            Layout(make_organism(), name="organism"),
            Layout(make_her_mind(max_lines=4), name="her_mind"),
        )
        layout["header"].update(make_header(mode))
        layout["footer"].update(make_footer())
        return layout

    # ── MAIN page (the classic v1 dashboard) ──
    layout["body"].split_row(
        Layout(name="left"),
        Layout(name="center"),
        Layout(name="right"),
    )

    # Left: VRAM + Memory + TTS Voices + Services
    layout["left"].split_column(
        Layout(make_vram_bar(), name="vram"),
        Layout(make_memory(), name="memory"),
        Layout(make_tts_panel(), name="tts_voices"),
        Layout(make_services(), name="services"),
    )

    # Center: Pipeline + Mic + Last Turn + LLM mode + textbox
    layout["center"].split_column(
        Layout(make_pipeline_flow(), name="flow"),
        Layout(make_mic_meter(), name="mic"),
        Layout(make_last_turn(), name="last_turn"),
        Layout(make_llm_mode(), name="llm_mode"),
        Layout(make_textbox(), name="textbox"),
    )

    # Right: EventBus + Her Mind
    layout["right"].split_column(
        Layout(make_events(), name="events"),
        Layout(make_her_mind(), name="her_mind"),
    )

    layout["header"].update(make_header(mode))
    layout["footer"].update(make_footer())

    return layout


def main(page=None):
    """Run the login gate → intro → live dashboard (pages + palette + chat)."""
    console.clear()
    if page:                      # pty-test entry: skip login + intro
        LOGIN["ok"] = True
        LOGIN["phase"] = "dash"
        UI_STATE["page"] = PAGES.index(page) if page in PAGES else 0

    # Check voice loop is running (info only — UI works either way)
    if not is_active("starlight-voice-loop"):
        console.print(f"\n  [bold {C_FAILED}]⚠ Voice loop is not running![/]")
        console.print(f"  [{C_DIM}]Start it with: [white]starlight voice start[/]")
        time.sleep(1.5)

    console.clear()

    # Raw-mode input thread only on a real TTY
    if sys.stdin.isatty():
        threading.Thread(target=_input_thread, daemon=True).start()

    try:
        with Live(make_login(), console=console, refresh_per_second=12, screen=True) as live:
            while True:
                # Instant paint on keystrokes; else poll at refresh rate
                RENDER_NOW.wait(timeout=REFRESH_INTERVAL)
                RENDER_NOW.clear()
                if not LOGIN["ok"]:
                    live.update(make_login())
                elif LOGIN["phase"] == "intro":
                    live.update(make_intro())
                elif UI_STATE["mode"] == "palette":
                    live.update(build_palette())
                else:
                    live.update(build_dashboard())
    except KeyboardInterrupt:
        console.print(f"\n  [{C_MOONLIGHT}]🌙 Dashboard closed. Voice loop still running in background.[/]")
        console.print(f"  [{C_DIM}]Stop it with: [white]starlight voice stop[/]")
    except Exception as e:
        console.print(f"\n  [{C_FAILED}]Error: {e}[/]")
        console.print(f"  [{C_DIM}]The dashboard needs a terminal with at least 80x24 size.[/]")


if __name__ == "__main__":
    import argparse
    _ap = argparse.ArgumentParser()
    _ap.add_argument("--page", choices=None, default=None,
                     help="start on a page, skipping login (test helper)")
    _args, _ = _ap.parse_known_args()
    main(page=_args.page)
