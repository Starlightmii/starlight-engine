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
from collections import deque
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


def get_mic_rms():
    """Get current mic RMS from voice loop debug endpoint."""
    data = curl_json("http://127.0.0.1:8760/debug/wake")
    if data:
        return data.get("last_chunk_rms", 0), data.get("wake_scores", {})
    return 0, {}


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
                label = "LLM (MiniCPM5 GPU)"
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
    """Live mic RMS meter + wake scores."""
    rms, wake_scores = get_mic_rms()

    content = Text()
    content.append("  Mic RMS: ", style=C_DIM)

    # RMS bar (0 to ~1.0)
    rms_norm = min(float(rms) / 1.0, 1.0) if rms else 0
    bar_width = 30
    filled = int(bar_width * rms_norm)
    if rms_norm > 0.7:
        mic_color = C_FAILED
    elif rms_norm > 0.3:
        mic_color = C_HEALTHY
    else:
        mic_color = C_WAITING
    content.append("█" * filled, style=mic_color)
    content.append("░" * (bar_width - filled), style=C_DIM)
    content.append(f"  {rms:.4f}\n", style="white" if rms > 0.01 else C_DIM)

    # Wake word scores
    content.append("  Wake Words:\n", style=C_DIM)
    for name in WAKE_MODELS:
        score = wake_scores.get(name, 0)
        threshold = 0.4 if name == "moonlight" else 0.5
        # Score bar (0 to 1.0)
        score_norm = min(float(score), 1.0) if score else 0
        sw = 20
        sf = int(sw * score_norm)
        if score >= threshold:
            sc_color = C_HEALTHY
            trigger = " ← TRIGGERED!"
        elif score > threshold * 0.5:
            sc_color = C_WAITING
            trigger = ""
        else:
            sc_color = C_DIM
            trigger = ""

        persona_color = C_MOONLIGHT if name == "moonlight" else C_ZERO_TWO
        content.append(f"    {name:<12}", style=persona_color)
        content.append(f" score=", style=C_DIM)
        content.append(f"{score:.3f}", style=sc_color)
        content.append(f" thr={threshold:.1f}", style=C_DIM)
        content.append(" █" * sf, style=sc_color)
        content.append(" ░" * (sw - sf), style=C_DIM)
        content.append(f"{trigger}\n", style=f"bold {C_HEALTHY}" if trigger else "")

    return Panel(content, title="[bold]MIC & WAKE[/]", border_style=C_ZERO_TWO, box=box.ROUNDED)


def make_events():
    """Recent EventBus events from engine."""
    metrics = get_engine_metrics()
    counters = metrics.get("event_counters", {})
    history_len = metrics.get("history_len", 0)
    subscribers = metrics.get("subscribers", 0)

    content = Text()
    content.append(f"  EventBus: ", style=C_DIM)
    content.append(f"{history_len}", style="white")
    content.append(f" events / ", style=C_DIM)
    content.append(f"{subscribers}", style="white")
    content.append(f" subs\n\n", style=C_DIM)

    # Event counters
    if counters:
        for event_name in ["WakeDetected", "SpeakerVerified", "ASRCompleted",
                           "LLMStarted", "TTSStarted", "TTSFinished", "TurnComplete"]:
            count = counters.get(event_name, 0)
            icon = {"WakeDetected": "🔔", "SpeakerVerified": "🔐", "ASRCompleted": "🎧",
                    "LLMStarted": "🧠", "TTSStarted": "🔊", "TTSFinished": "✅",
                    "TurnComplete": "🔄"}.get(event_name, "•")
            color = {"WakeDetected": C_MOONLIGHT, "SpeakerVerified": C_HEALTHY,
                     "ASRCompleted": C_ACCENT, "LLMStarted": C_WAITING,
                     "TTSStarted": C_ZERO_TWO, "TTSFinished": C_HEALTHY,
                     "TurnComplete": C_DIM}.get(event_name, "white")
            content.append(f"  {icon} {event_name:<20}", style=C_DIM)
            content.append(f"{count}\n", style=f"bold {color}" if count > 0 else C_DIM)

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
PAGES = ["main", "system", "workers"]
REFRESH_CYCLES = [100, 200, 300, 500, 800, 1000]

# ── Login gate ────────────────────────────────────────────────
LOGIN = {"ok": False, "buf": "", "tries": 0, "phase": "pass", "intro_t0": 0.0}
LOGIN_PASSWORD = "starlight"
INTRO_LINES = [
    ("🌙 STARLIGHT ENGINE", "bold {c}"),
    ("voice core online · parakeet listening", "dim"),
    ("3 personas · 26 pocket workers · 2 TTS engines", "dim"),
    ("GPT-SoVITS + Pocket fallback · Qwen3.5-0.8B local", "dim"),
    ("", ""),
    ("welcome back, Starlight.", "accent"),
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
                    if b2 == "O":            # ESC O P/Q/R = F1/F2/F3 (foot/kitty SS3)
                        f = os.read(fd, 1).decode("utf-8", "ignore")
                        m = {"P": 0, "Q": 1, "R": 2}.get(f)
                        if m is not None:
                            UI_STATE["page"] = m
                            RENDER_NOW.set()
                            continue
                    elif b2 == "[":          # ESC [ 11/12/13 ~ = F1/F2/F3 (some terms)
                        b3 = os.read(fd, 1).decode("utf-8", "ignore")
                        if b3 in ("1",):
                            b4 = os.read(fd, 1).decode("utf-8", "ignore")
                            m = {"1": 0, "2": 1, "3": 2}.get(b4)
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
                # bare ESC (no continuation) — treat as palette close if open
                if UI_STATE["mode"] == "palette":
                    UI_STATE["mode"] = "dash"
                    RENDER_NOW.set()
                    continue
                _drain_escape(fd)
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
        ("VOICE", "Wake thr · moonlight", f"{wm:.2f}", "cycle", "wake_moon"),
        ("VOICE", "Wake thr · zero_two", f"{wz:.2f}", "cycle", "wake_zt"),
        ("VOICE", "VAD silence", f"{float(vad.get('silence_threshold', 0.9)):.1f}s", "cycle", "vad_sil"),
        ("VOICE", "Barge-in RMS", f"{float(bi.get('rms_threshold', 0.06)):.2f}", "cycle", "bi_rms"),
        ("PIPELINE", "LLM mode", cur_mode, "cycle", "llm_mode"),
        ("PIPELINE", "GPU models", "loaded" if is_active("parakeet-asr") else "off", "toggle", "gpu"),
        ("PIPELINE", "Pocket TTS fallback", "on" if is_active("pocket-tts") else "off", "toggle", "pocket"),
        ("PIPELINE", "Mic input", mic_lbl, "cycle", "mic"),
        ("TEST", "Fire wake · moonlight", "→", "action", "test_moon"),
        ("TEST", "Fire wake · zero_two", "→", "action", "test_zt"),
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
            _ack(f"pocket fallback {'on' if on else 'off'} ✓")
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
def make_login():
    """The access gate."""
    content = Text()
    content.append("\n\n\n  🔒  STARLIGHT ENGINE\n\n", style=f"bold {C_MOONLIGHT}")
    content.append("  password ", style=C_DIM)
    content.append("●" * len(LOGIN["buf"]), style=C_ACCENT)
    content.append("▌\n\n", style=C_DIM)
    if LOGIN["tries"]:
        content.append(f"     access denied ×{LOGIN['tries']}\n", style=C_FAILED)
    content.append("\n  (type the password + Enter)\n", style=C_DIM)
    return Panel(Align.center(content, vertical="middle"),
                 title="[bold]ACCESS[/]", border_style=C_MOONLIGHT, box=box.DOUBLE)


def make_intro():
    """Staggered intro lines — one appears every 0.5s, then flips to dash."""
    t = time.time() - LOGIN.get("intro_t0", time.time())
    shown = int(t / 0.5)
    content = Text()
    for i, (line, kind) in enumerate(INTRO_LINES):
        if i > shown:
            break
        if not line:
            content.append("\n")
            continue
        if "bold" in kind:
            content.append(f"  {line}\n", style=f"bold {C_MOONLIGHT}")
        elif kind == "accent":
            content.append(f"  {line}\n", style=f"bold {C_ACCENT}")
        else:
            content.append(f"  {line}\n", style=C_DIM)
    if shown >= len(INTRO_LINES) and t > len(INTRO_LINES) * 0.5 + 1.0:
        LOGIN["phase"] = "dash"
    return Panel(Align.center(content, vertical="middle"),
                 title="[bold]BOOT[/]", border_style=C_MOONLIGHT, box=box.ROUNDED)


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
    footer.append("F1·2·3", style="bold white")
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


def main():
    """Run the login gate → intro → live dashboard (pages + palette + chat)."""
    console.clear()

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
    main()
