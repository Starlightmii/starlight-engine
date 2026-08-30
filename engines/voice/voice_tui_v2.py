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
import subprocess
import urllib.request
import shutil
import threading
import termios
import tty
from collections import deque
from datetime import datetime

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
REFRESH_INTERVAL = 0.15  # 150ms refresh (~6.5fps)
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


def svc_uptime(svc):
    """Return (uptime_str, n_restarts) for a user service, ('—', 0) if unknown.

    One systemctl call per refresh cycle (results cached ~5s per svc).
    """
    now = time.time()
    cached = _UPTIME_CACHE.get(svc)
    if cached and now - cached[0] < 5:
        return cached[1], cached[2]
    out = run(
        f"systemctl --user show {svc} -p ActiveEnterTimestamp -p NRestarts --value"
    )
    parts = out.splitlines()
    if not parts or not parts[0]:
        return "—", 0
    # Parse "Tue 2026-08-25 19:15:50 IST" without forking `date`
    try:
        from datetime import datetime as _dt
        started = int(_dt.strptime(parts[0], "%a %Y-%m-%d %H:%M:%S %Z").timestamp())
        secs = max(0, int(time.time()) - started)
        if secs < 90:
            up = f"{secs}s"
        elif secs < 5400:
            up = f"{secs // 60}m"
        else:
            up = f"{secs // 3600}h{secs % 3600 // 60:02d}m"
    except Exception:
        up = "—"
    try:
        n = int(parts[1])
    except (IndexError, ValueError):
        n = 0
    _UPTIME_CACHE[svc] = (now, up, n)
    return up, n


_UPTIME_CACHE = {}


RMS_HISTORY = deque(maxlen=48)  # rolling RMS for the waveform sparkline


def get_swap_pressure():
    """(swap_used_gb, swap_total_gb, top_swapped_proc:str|None).

    Pure-/proc implementation — zero subprocesses (safe to call every frame).
    """
    try:
        with open("/proc/meminfo") as f:
            info = {ln.split(":")[0]: int(ln.split()[1]) for ln in f if ":" in ln}
        used = (info.get("SwapTotal", 0) - info.get("SwapFree", 0)) / (1024 * 1024)
        total = info.get("SwapTotal", 0) / (1024 * 1024)
    except Exception:
        return 0.0, 0.0, None
    top = None
    best_kb = 200_000  # ignore <~200MB
    try:
        for pid_s in os.listdir("/proc"):
            if not pid_s.isdigit():
                continue
            try:
                with open(f"/proc/{pid_s}/status") as f:
                    kb = name = None
                    for ln in f:
                        if ln.startswith("VmSwap:"):
                            kb = int(ln.split()[1])
                            break
                if not kb or kb <= best_kb:
                    continue
                with open(f"/proc/{pid_s}/comm") as f:
                    name = f.read().strip()
            except (OSError, ValueError, IndexError):
                continue
            best_kb = kb
            top = f"{name} {kb // 1024}MB"
    except OSError:
        pass
    return round(used, 1), round(total, 1), top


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
        # Data structure: {"wake": {"last_scores": {...}}, "capture": {"rms": ..., "peak": ...}, "post_wake": bool}
        capture = data.get("capture", {})
        wake = data.get("wake", {})
        rms = capture.get("rms", 0)
        wake_scores = wake.get("last_scores", {})
        post_wake = data.get("post_wake", False)
        vad_speaking = data.get("vad", {}).get("is_speaking", False)
        return rms, wake_scores, post_wake, vad_speaking
    return 0, {}, False, False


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
    """Title bar with mode + clock + live VRAM/swap health."""
    now = datetime.now().strftime("%H:%M:%S")
    title = Text()
    title.append("🌙 ", style="bold white")
    title.append("STARLIGHT", style=f"bold {C_MOONLIGHT}")
    title.append(" VOICE LIVE", style="bold white")
    title.append(f"  │  Mode: ", style=C_DIM)
    mode_color = {"local": C_HEALTHY, "omni": C_ACCENT, "both": C_MOONLIGHT}.get(mode, C_WAITING)
    title.append(mode.upper(), style=f"bold {mode_color}")
    # Live GPU/swap glance
    used, total = get_vram()
    if total:
        pct = used / total * 100
        gcol = C_HEALTHY if pct < 80 else (C_WAITING if pct < 90 else C_FAILED)
        title.append("  │  GPU ", style=C_DIM)
        title.append(f"{pct:.0f}%", style=f"bold {gcol}")
    su, st, _ = get_swap_pressure()
    if st:
        scol = C_HEALTHY if su < 6 else (C_WAITING if su < 12 else C_FAILED)
        title.append("  Swap ", style=C_DIM)
        title.append(f"{su:.0f}G", style=f"bold {scol}")
    title.append(f"  │  ", style=C_DIM)
    title.append(now, style=C_DIM)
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
            # ASR/TTS run from /opt/starlight-venvs/moonlight-v2 (ext4 venv)
            # LLM is /usr/bin/llama-server
            if ".hermes/moonlight-tts" in name_lower or "moonlight-tts" in name_lower:
                label = "TTS (Qiqi FP16)"
            elif "llama-server" in name_lower or "llama_server" in name_lower:
                label = "LLM (Qwen3.5-0.8B GPU)"
            elif "starlight-venvs" in name_lower or "moonlight v2" in name_lower:
                # Both ASR and TTS use MOONLIGHT V2 venv — check actual cmdline
                cmdline = run(f"ps -p {pid} -o args= 2>/dev/null")
                if "moonlight_server" in cmdline or "tts" in cmdline.lower():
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
    table.add_column("Uptime", justify="right", no_wrap=True)

    services = [
        ("starlight-voice-loop", "Voice Loop", "bg"),
        ("parakeet-asr", "ASR Parakeet", "8765"),
        ("moonlight-tts", "TTS Qiqi FP16", "9880"),
        ("starlight-llm", "LLM Qwen3.5-0.8B", "8081"),
        ("starlight-engine", "Engine", "8771"),
    ]

    for svc, label, port in services:
        active = is_active(svc)
        up, nrestarts = svc_uptime(svc)
        if svc == "starlight-llm" and not active:
            status = Text("◌ on-demand", style=C_DIM)
        else:
            status = Text("● RUNNING", style=f"bold {C_HEALTHY}") if active else Text("○ STOPPED", style=C_DIM)
        vram = ""
        if active and "asr" in svc:
            vram = "~1500 MB"
        elif active and svc == "moonlight-tts":
            vram = "~2900 MB"
        elif active and "llm" in svc:
            vram = "~700 MB"
        # Uptime + restart warning (crash-loop detector)
        if active:
            up_col = C_DIM
            up_txt = f"up {up}"
            if nrestarts >= 3:
                up_txt += f" ↻{nrestarts}!"
                up_col = C_FAILED
            elif nrestarts >= 1:
                up_txt += f" ↻{nrestarts}"
                up_col = C_WAITING
        else:
            up_txt, up_col = "", C_DIM
        row = Text(f"{label:<20}", style="white")
        table.add_row(row, status, port, Text(vram), Text(up_txt, style=up_col))

    # OmniRouter (check by port, not systemd)
    omni = curl_json("http://127.0.0.1:20128/v1/models")
    omni_status = Text("● RUNNING", style=f"bold {C_HEALTHY}") if omni else Text("○ STOPPED", style=C_DIM)
    table.add_row("OmniRouter", omni_status, "20128", "0 MB")

    return Panel(table, title="[bold]SERVICES[/]", border_style=C_ACCENT, box=box.ROUNDED)


def make_mic_meter():
    """Live mic RMS meter + wake scores + pipeline state."""
    # Get full stats for more info
    stats = curl_json("http://127.0.0.1:8760/stats")
    debug = curl_json("http://127.0.0.1:8760/debug/wake")
    
    if stats and debug:
        rms = stats.get("capture", {}).get("rms", 0)
        peak = stats.get("capture", {}).get("peak", 0)
        mic_device = stats.get("capture", {}).get("device_label", "")
        wake_scores = stats.get("wake", {}).get("last_scores", {})
        post_wake = stats.get("post_wake", False)
        last_persona = stats.get("last_wake_persona", "none")
        vad_speaking = stats.get("vad", {}).get("is_speaking", False)
        recording = stats.get("command_buffer", {}).get("recording", False)
        rec_elapsed = stats.get("command_buffer", {}).get("elapsed", 0)
        verify_score = stats.get("verifier", {}).get("last_score", 0)
    else:
        rms = 0; wake_scores = {}; post_wake = False; vad_speaking = False
        recording = False; rec_elapsed = 0; verify_score = 0; last_persona = "none"
        peak = 0; mic_device = ""

    content = Text()

    # Pipeline state indicator
    if recording:
        state_text = f"🎧 RECORDING ({rec_elapsed:.1f}s)  "
        state_color = C_MOONLIGHT
    elif post_wake:
        state_text = "⏳ PROCESSING...        "
        state_color = C_WAITING
    elif vad_speaking:
        state_text = "🗣  SPEECH DETECTED      "
        state_color = C_HEALTHY
    else:
        state_text = "🌙 IDLE — say 'moonlight'"
        state_color = C_DIM
    content.append(f"  State: ", style=C_DIM)
    content.append(f"{state_text}\n", style=f"bold {state_color}")

    # Active mic device (2026-08-18)
    if mic_device:
        content.append(f"  Input:  ", style=C_DIM)
        content.append(f"{mic_device[:38]}\n", style=C_ACCENT)

    # Last persona + verify score
    if last_persona and last_persona != "none":
        persona_color = C_MOONLIGHT if last_persona == "moonlight" else C_ZERO_TWO
        content.append(f"  Last: ", style=C_DIM)
        content.append(f"{last_persona}", style=f"bold {persona_color}")
        content.append(f"  verify=", style=C_DIM)
        v_color = C_HEALTHY if verify_score > 0.02 else C_FAILED
        content.append(f"{verify_score:.3f}\n", style=v_color)
    else:
        content.append("\n")

    # Mic RMS bar — animate by scaling to visible range
    RMS_HISTORY.append(float(rms) if rms else 0.0)
    content.append("  Mic:    ", style=C_DIM)
    # Scale: 0 to 0.15 (normal ambient ~0.01-0.03, speaking ~0.1+)
    rms_scaled = min(float(rms) / 0.15, 1.0) if rms else 0
    bar_width = 30
    filled = int(bar_width * rms_scaled)
    if rms > 0.08:
        mic_color = C_HEALTHY
    elif rms > 0.02:
        mic_color = C_WAITING
    else:
        mic_color = C_DIM
    content.append("█" * filled, style=mic_color)
    content.append("░" * (bar_width - filled), style=C_DIM)
    content.append(f"  {rms:.4f}", style="white" if rms > 0.02 else C_DIM)
    content.append(f" (peak {peak:.3f})\n", style=C_DIM)

    # Waveform sparkline — rolling RMS history (braille, 8 levels)
    if len(RMS_HISTORY) >= 4:
        blocks = " ▁▂▃▄▅▆▇█"
        hist = list(RMS_HISTORY)
        # auto-scale to recent max so quiet rooms still show shape
        hmax = max(max(hist), 0.02)
        spark = "".join(blocks[min(int(v / hmax * 7.999), 7)] for v in hist[-40:])
        content.append("  Wave:  ", style=C_DIM)
        content.append(spark + "\n", style=mic_color)

    # Wake word scores — animate the bars
    content.append("  Wake:\n", style=C_DIM)
    for name in WAKE_MODELS:
        score = wake_scores.get(name, 0)
        # Thresholds: both 0.3 (matched to source CONFIG)
        threshold = 0.3
        # Score bar (0 to 1.0)
        score_norm = min(float(score) / 1.0, 1.0) if score else 0
        sw = 25
        sf = int(sw * score_norm)
        if score >= threshold:
            sc_color = C_HEALTHY
            trigger = " 🔔 TRIGGERED!"
        elif score > threshold * 0.5:
            sc_color = C_WAITING
            trigger = ""
        else:
            sc_color = C_DIM
            trigger = ""

        persona_color = C_MOONLIGHT if name == "moonlight" else C_ZERO_TWO
        content.append(f"    {name:<12}", style=f"bold {persona_color}")
        content.append(f" ", style=C_DIM)
        content.append("▓" * sf, style=sc_color)
        content.append("░" * (sw - sf), style=C_DIM)
        content.append(f" {score:.3f}/{threshold:.1f}", style=C_DIM)
        content.append(f"{trigger}\n", style=f"bold {C_HEALTHY}" if trigger else "")

    # Hint
    content.append(f"\n  💡 Say ", style=C_DIM)
    content.append(f"\"moonlight\"", style=f"bold {C_MOONLIGHT}")
    content.append(f" or ", style=C_DIM)
    content.append(f"\"zero two\"", style=f"bold {C_ZERO_TWO}")
    content.append(f" to wake", style=C_DIM)

    return Panel(content, title="[bold]MIC & WAKE[/]", border_style=C_ZERO_TWO, box=box.ROUNDED)


def make_events():
    """Recent EventBus events from engine + voice loop debug."""
    # Engine event counters
    metrics = get_engine_metrics()
    counters = metrics.get("event_counters", {})
    history_len = metrics.get("history_len", 0)
    subscribers = metrics.get("subscribers", 0)

    # Voice loop recent events
    vl_events = curl_json("http://127.0.0.1:8760/events")
    recent_events = vl_events.get("events", []) if vl_events else []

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

    # Recent events from voice loop
    if recent_events:
        content.append(f"\n  Recent:\n", style=C_DIM)
        for ev in recent_events[-5:]:
            ev_name = ev.get("event", "?")
            ev_data = ev.get("data", {})
            ts = ev.get("timestamp", 0)
            t_str = datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else ""
            color = {"WakeDetected": C_MOONLIGHT, "SpeakerVerified": C_HEALTHY,
                     "SpeakerRejected": C_FAILED, "ASRCompleted": C_ACCENT,
                     "CommandReady": C_WAITING, "VoiceLoopStart": C_HEALTHY,
                     "VoiceLoopComplete": C_HEALTHY, "VoiceLoopError": C_FAILED,
                     "SilenceDetected": C_DIM}.get(ev_name, C_DIM)
            extra = ""
            if "persona" in ev_data:
                extra = f" {ev_data['persona']}"
            elif "score" in ev_data:
                extra = f" {ev_data['score']:.2f}"
            elif "transcript" in ev_data:
                extra = f" \"{ev_data['transcript'][:30]}\""
            elif "error" in ev_data:
                extra = f" {ev_data['error'][:30]}"
            content.append(f"  {t_str} {ev_name}{extra}\n", style=color)

    return Panel(content, title="[bold]ACTIVITY[/]", border_style=C_HEALTHY, box=box.ROUNDED)


def make_pipeline_flow():
    """Visual pipeline flow diagram with live state."""
    # Check each stage
    mic_ok = True  # mic is always on
    wake_ok = is_active("starlight-voice-loop")
    asr_ok = is_active("starlight-asr")
    llm_local = is_active("starlight-llm")
    omni_ok = curl_json("http://127.0.0.1:20128/v1/models") is not None
    tts_q = is_active("moonlight-tts")
    tts_f = is_active("kokoro-tts")

    mode = get_mode()
    # Which LLM is active? (Qwen3.5-0.8B local primary, cloud fallback)
    if mode == "local":
        llm_active = llm_local
        llm_label = "LLM LOCAL"
    elif mode == "omni":
        llm_active = omni_ok
        llm_label = "LLM CLOUD"
    else:
        llm_active = llm_local or omni_ok
        llm_label = "LLM LOCAL" if llm_local else "LLM CLOUD-FB"

    stages = [
        ("MIC", mic_ok, C_MOONLIGHT),
        ("WAKE", wake_ok, C_MOONLIGHT),
        ("VERIFY", wake_ok, C_ZERO_TWO),
        ("ASR", asr_ok, C_ACCENT),
        (llm_label, llm_active, C_WAITING),
        ("TTS", tts_q or tts_f, C_ZERO_TWO),
        ("SPEAK", tts_q or tts_f, C_HEALTHY),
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

    # Latency estimate (measured post-regression-hunt: first audio ~1.4s)
    content.append(f"\n  Latency (warm): ", style=C_DIM)
    if wake_ok and asr_ok and llm_active and (tts_q or tts_f):
        content.append("~1.4s first audio, RTF 0.23-0.61\n", style=C_HEALTHY)
    else:
        content.append("pipeline incomplete\n", style=C_FAILED)

    return Panel(content, title="[bold]PIPELINE FLOW[/]", border_style=C_ACCENT, box=box.ROUNDED)


def make_llm_mode():
    """Current LLM mode panel — Qwen3.5-0.8B local primary, cloud fallback."""
    mode = get_mode()
    content = Text()

    mode_info = {
        "both": ("LOCAL PRIMARY", C_MOONLIGHT, "Qwen3.5-0.8B GPU (:8081) → OmniRouter cloud fallback"),
        "local": ("LOCAL ONLY", C_HEALTHY, "Qwen3.5-0.8B-Instruct Q4_K_M, full GPU, ~200 tok/s, zero cloud"),
        "omni": ("CLOUD ONLY", C_ACCENT, "OmniRouter 'Fastest', zero VRAM"),
    }
    label, color, desc = mode_info.get(mode, ("???", C_WAITING, "unknown"))
    content.append(f"  Active: ", style=C_DIM)
    content.append(f"{label}\n", style=f"bold {color}")
    content.append(f"  {desc}\n", style=C_DIM)

    # Live status of each backend
    llm_local = is_active("starlight-llm")
    omni_ok = curl_json("http://127.0.0.1:20128/v1/models") is not None
    content.append(f"\n  Qwen2.5-3B:  ", style=C_DIM)
    if llm_local:
        content.append("● loaded (primary)\n", style=f"bold {C_HEALTHY}")
    else:
        content.append("○ down\n", style=C_FAILED)
    content.append(f"  Cloud Fastest: ", style=C_DIM)
    content.append("● up (fallback)\n" if omni_ok else "○ down\n", style=f"bold {C_HEALTHY}" if omni_ok else C_FAILED)

    # Quick switch hint
    content.append(f"\n  Switch: ", style=C_DIM)
    content.append("starlight voice mode <local|omni|both>\n", style="white")

    return Panel(content, title="[bold]LLM MODE[/]", border_style=color, box=box.ROUNDED)


def make_tts_panel():
    """T3: both voices resident + live RTF from the squeezed :9880 server."""
    content = Text()
    state = curl_json("http://127.0.0.1:9880/admin/state")
    if state:
        loaded = state.get("voices_loaded", [])
        for v in ("qiqi", "mi"):
            resident = v in loaded
            vcolor = C_MOONLIGHT if v == "qiqi" else C_ZERO_TWO
            content.append(f"  {v:<6}", style=f"bold {vcolor}")
            content.append(" ● resident\n" if resident else " ○ not loaded\n",
                           style=f"bold {C_HEALTHY}" if resident else C_DIM)
    else:
        content.append("  (TTS server unreachable)\n", style=C_FAILED)

    # Hot-swap is instant now (non-evicting)
    content.append(f"\n  Hot-swap: ", style=C_DIM)
    content.append("instant (<50ms)\n", style=C_HEALTHY)
    content.append(f"  Engine: ", style=C_DIM)
    content.append("GPT-SoVITS FP16 :9880\n", style="white")
    content.append(f"  Kokoro: ", style=C_DIM)
    content.append("emergency-only :9881\n", style=C_DIM)

    return Panel(content, title="[bold]TTS VOICES[/]", border_style=C_ZERO_TWO, box=box.ROUNDED)


def make_last_result():
    """Last transcript + response from voice loop."""
    data = curl_json("http://127.0.0.1:8760/last_result")
    if not data:
        return Panel(Text("  (no data)", style=C_DIM), title="[bold]LAST TURN[/]", border_style=C_DIM, box=box.ROUNDED)

    transcript = data.get("transcript", "")
    response = data.get("response", "")
    persona = data.get("persona", "")

    content = Text()
    if not transcript and not response:
        content.append("  (no turns yet)", style=C_DIM)
        content.append("\n  💡 Say 'moonlight' to start", style=C_DIM)
    else:
        persona_color = C_MOONLIGHT if persona == "moonlight" else C_ZERO_TWO
        content.append(f"  Persona: ", style=C_DIM)
        content.append(f"{persona}\n", style=f"bold {persona_color}")
        content.append(f"\n  You: ", style=C_HEALTHY)
        content.append(f"{transcript[:60]}\n", style="white")
        content.append(f"\n  AI: ", style=C_MOONLIGHT)
        content.append(f"{response[:80]}\n", style="white")

    return Panel(content, title="[bold]LAST TURN[/]", border_style=C_ACCENT, box=box.ROUNDED)


def make_live_asr():
    """LIVE ASR — real-time partial transcript as the user speaks.

    Pulls semantic_vad.transcript (the streaming hypothesis) + VAD voice-detect
    detail (confidence, silence duration, speaking state) from /stats.
    """
    stats = curl_json("http://127.0.0.1:8760/stats")
    content = Text()
    if not stats:
        content.append("  (voice loop offline)", style=C_FAILED)
        return Panel(content, title="[bold]LIVE ASR[/]", border_style=C_DIM, box=box.ROUNDED)

    svad = stats.get("semantic_vad", {})
    vad = stats.get("vad", {})
    lasr = stats.get("live_asr", {})
    partial = (svad.get("transcript") or lasr.get("last_partial") or "").strip()
    is_complete = svad.get("is_complete", False)
    speaking = vad.get("is_speaking", False)
    conf = vad.get("confidence", 0.0)
    silence = vad.get("silence_duration", 0.0)
    recording = stats.get("command_buffer", {}).get("recording", False)

    # Voice-detect state line
    if speaking:
        content.append("  🗣  SPEECH ", style=f"bold {C_HEALTHY}")
        content.append(f"conf={conf:.2f}", style=C_HEALTHY)
    elif recording:
        content.append("  🎧 RECORDING ", style=f"bold {C_MOONLIGHT}")
        content.append(f"conf={conf:.2f}", style=C_MOONLIGHT)
    else:
        content.append("  ·  quiet ", style=C_DIM)
        content.append(f"conf={conf:.3f}", style=C_DIM)
    content.append(f"   silence {silence:.1f}s\n", style=C_DIM)

    # Stream health line (2026-08-18): prove live ASR is alive + its latency
    if lasr:
        act = lasr.get("active", False)
        pc = lasr.get("partial_count", 0)
        fp = lasr.get("first_partial_ms")
        fin = lasr.get("finish_latency_ms")
        if act:
            content.append("  ⚡ STREAMING ", style=f"bold {C_HEALTHY}")
        elif pc:
            content.append("  ✓ stream idle ", style=C_DIM)
        else:
            content.append("  · stream idle ", style=C_DIM)
        content.append(f"partials={pc}", style=C_DIM)
        if fp is not None:
            content.append(f"  1st {fp}ms", style=C_DIM)
        if fin is not None:
            fcol = C_HEALTHY if fin < 800 else (C_WAITING if fin < 2000 else C_FAILED)
            content.append(f"  final {fin}ms", style=f"bold {fcol}")
        content.append("\n")

    # Live partial transcript (the thing that was missing)
    content.append("\n")
    if partial:
        # Blinking cursor while still speaking, check when finalized
        tail = "▌" if not is_complete else " ✓"
        content.append("  ❝ ", style=C_ACCENT)
        content.append(partial[:120], style="bold white")
        content.append(tail, style=C_ACCENT if not is_complete else C_HEALTHY)
    else:
        content.append("  (listening… speak and the transcript appears here live)", style=C_DIM)

    return Panel(content, title="[bold]LIVE ASR[/]", border_style=C_ACCENT, box=box.ROUNDED)


def make_memory_panel():
    """Conversation-memory state: turns loaded per persona + log size."""
    mem = curl_json("http://127.0.0.1:8760/memory")
    content = Text()
    if not mem or not mem.get("loaded"):
        content.append("  (memory state unavailable)", style=C_DIM)
        return Panel(content, title="[bold]MEMORY[/]", border_style=C_DIM, box=box.ROUNDED)

    per = mem.get("turns_per_persona", {})
    total = mem.get("total_msgs", 0)
    log_entries = mem.get("log_entries", 0)

    content.append(f"  Loaded: ", style=C_DIM)
    content.append(f"{total} msgs", style=f"bold {C_HEALTHY}")
    content.append(f"  ·  log {log_entries} turns\n\n", style=C_DIM)

    for p in ("moonlight", "zero_two"):
        n = per.get(p, 0)
        pcolor = C_MOONLIGHT if p == "moonlight" else C_ZERO_TWO
        icon = "🌙" if p == "moonlight" else "🩷"
        content.append(f"  {icon} {p:<10}", style=f"bold {pcolor}")
        if n:
            content.append(f"{n} msgs in context\n", style=C_HEALTHY)
        else:
            content.append("no history yet\n", style=C_DIM)

    content.append(f"\n  Persists across restarts ✓", style=C_DIM)
    return Panel(content, title="[bold]MEMORY[/]", border_style=C_HEALTHY, box=box.ROUNDED)


def make_bargein_panel():
    """Barge-in + speaker-verifier live state."""
    stats = curl_json("http://127.0.0.1:8760/stats")
    content = Text()
    if not stats:
        content.append("  (offline)", style=C_DIM)
        return Panel(content, title="[bold]BARGE-IN[/]", border_style=C_DIM, box=box.ROUNDED)
    bi = stats.get("barge_in", {})
    ver = stats.get("verifier", {})
    playing = bi.get("is_playing", False)
    listening = bi.get("listen_for_interrupt", False)
    thr = bi.get("effective_threshold", bi.get("rms_threshold", 0.0))
    baseline = bi.get("leak_baseline", 0.0)
    interrupts = bi.get("interrupt_count", 0)
    vscore = ver.get("last_score", 0.0)

    content.append("  TTS: ", style=C_DIM)
    content.append("● playing\n" if playing else "○ idle\n",
                   style=f"bold {C_ZERO_TWO}" if playing else C_DIM)
    content.append("  Interrupt: ", style=C_DIM)
    if listening:
        content.append("armed (voice)\n", style=f"bold {C_WAITING}")
    else:
        content.append("disarmed (text/idle)\n", style=C_DIM)
    content.append(f"  Trigger: ", style=C_DIM)
    content.append(f"thr={thr:.3f}", style="white")
    content.append(f"  base={baseline:.3f}\n", style=C_DIM)
    content.append(f"  Interrupts: ", style=C_DIM)
    content.append(f"{interrupts}\n", style="white" if interrupts else C_DIM)
    content.append(f"\n  Verify: ", style=C_DIM)
    vcolor = C_HEALTHY if vscore > 0.02 else C_DIM
    content.append(f"last={vscore:.3f}", style=vcolor)
    return Panel(content, title="[bold]BARGE-IN[/]", border_style=C_WAITING, box=box.ROUNDED)


def make_agents_panel():
    """Live agent sessions — what Hermes / Pi / Prime are doing right now."""
    ov = curl_json("http://127.0.0.1:8760/agents")
    content = Text()
    if not ov or ov.get("error"):
        content.append("  (agent bridge offline)", style=C_DIM)
        return Panel(content, title="[bold]AGENTS[/]", border_style=C_DIM, box=box.ROUNDED)

    def _line(label, sessions, color):
        live = [s for s in sessions if s.get("live")]
        content.append(f"  {label:<7}", style=f"bold {color}")
        if live:
            names = ", ".join((s.get("title") or s.get("id") or "?")[:22] for s in live[:2])
            content.append(f"● {len(live)} live", style=C_HEALTHY)
            content.append(f"  {names}\n", style="white")
        else:
            content.append("○ idle\n", style=C_DIM)

    _line("Hermes", ov.get("hermes", []), C_MOONLIGHT)
    _line("Pi", ov.get("pi", []), C_ACCENT)
    _line("Prime", ov.get("prime", []), C_ZERO_TWO)

    # Active services count + GPU
    svcs = [s for s in ov.get("services", []) if s.get("state") == "active"]
    content.append(f"\n  Services ", style=C_DIM)
    content.append(f"{len(svcs)} active", style=C_HEALTHY)
    g = ov.get("gpu")
    if g:
        content.append(f"  ·  GPU {g.get('vram_used_mb',0)}/{g.get('vram_total_mb',0)}MB", style=C_DIM)

    return Panel(content, title="[bold]AGENTS[/]", border_style=C_ACCENT, box=box.ROUNDED)


# ── Text-box chat state ─────────────────────────────────
# Shared mutable state between the raw-mode input thread and the render loop.
CHAT = {
    "buffer": "",            # current typed text
    "persona": "moonlight",  # active persona for typed messages
    "speak": True,           # /q toggles: speak reply aloud vs silent
    "busy": False,           # a chat turn is in flight
    "log": deque(maxlen=40), # (who, text) — rendered in the CHAT panel
    "status": "",            # one-line status under the input box
}


def send_chat(text: str):
    """POST typed text to the voice loop /chat endpoint (full persona pipeline)."""
    CHAT["busy"] = True
    CHAT["status"] = "thinking…"
    CHAT["log"].append(("you", text))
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
                data = json.loads(resp.read())
            reply = (data.get("response") or "").strip()
            who = data.get("persona", persona)
            if reply:
                CHAT["log"].append((who, reply))
                CHAT["status"] = f"replied in {data.get('latency', 0):.1f}s"
            else:
                CHAT["log"].append((who, "(no reply)"))
                CHAT["status"] = "no reply"
        except Exception as e:
            CHAT["log"].append(("!", f"chat failed: {e}"))
            CHAT["status"] = "error — is the voice loop running?"
        finally:
            CHAT["busy"] = False

    threading.Thread(target=_worker, daemon=True).start()


def _drain_escape(fd):
    """Consume a full escape sequence so mouse-wheel/arrow keys don't leak
    garbage chars into the text box.

    Terminals encode wheel/arrow/key events as ESC followed by a short byte
    sequence (e.g. '\\x1b[A', '\\x1b[<64;10;5M', '\\x1b[M bXY'). We read the
    continuation bytes non-blocking and discard the whole thing.
    """
    import select
    seq = ["\x1b"]
    # Give the terminal a moment to deliver the rest of the sequence.
    for _ in range(6):
        r, _, _ = select.select([fd], [], [], 0.02)
        if not r:
            if len(seq) > 1:
                break  # sequence complete (nothing more arriving)
            continue
        try:
            ch = os.read(fd, 1)
        except OSError:
            break
        if not ch:
            break
        seq.append(ch.decode("utf-8", "ignore"))
        last = seq[-1]
        # CSI (ESC [ ...) terminates on a final byte 0x40–0x7E.
        if len(seq) >= 2 and seq[1] == "[" and "@" <= last <= "~":
            break
        # SS3 (ESC O X) is exactly 3 bytes.
        if len(seq) >= 2 and seq[1] == "O" and len(seq) == 3:
            break
        # Mouse X10 (ESC [ M) is exactly 6 bytes.
        if len(seq) >= 3 and seq[1] == "[" and seq[2] == "M" and len(seq) == 6:
            break
    return "".join(seq)


def _input_thread():
    """Raw-mode stdin reader: type to fill the text box, Enter to send.

    Keys: printable chars append; Backspace deletes; Tab toggles persona;
    Enter sends; Ctrl+C raises KeyboardInterrupt (caught by main loop).
    Mouse-wheel / arrow-key escape sequences are consumed and ignored so they
    never appear as junk characters in the input buffer.
    """
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            ch = sys.stdin.read(1)
            if not ch:
                time.sleep(0.05)
                continue
            if ch == "\x1b":
                # Escape sequence (mouse wheel, arrows, fn keys) — eat it whole.
                _drain_escape(fd)
                continue
            if ch == "\r" or ch == "\n":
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
                        CHAT["buffer"] = text  # keep their text
                    else:
                        send_chat(text)
            elif ch == "\t":
                CHAT["persona"] = "zero_two" if CHAT["persona"] == "moonlight" else "moonlight"
                CHAT["status"] = f"persona → {CHAT['persona']}"
            elif ch in ("\x7f", "\x08"):  # backspace
                CHAT["buffer"] = CHAT["buffer"][:-1]
            elif ch == "\x03":  # Ctrl+C
                raise KeyboardInterrupt
            elif ch >= " " or ord(ch) > 127:
                CHAT["buffer"] += ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _chat_fit_count():
    """How many chat messages fit in the CHAT panel given the terminal height.

    The right column is split: events (variable) / chat (variable) /
    textbox (5) / last_result (8). We estimate the chat panel's inner height
    and cap the message count so the NEWEST messages are always visible.
    (Rich crops overflow from the BOTTOM, so showing too many would hide the
    latest replies — the exact bug we're fixing.)
    """
    try:
        height = console.size.height
    except Exception:
        height = 30
    # header(3) + footer(1) + textbox(5) + last_result(8) are fixed.
    # events takes ~12 lines; the rest goes to chat. Subtract 2 for the panel
    # border, and assume ~1 line per message (long ones wrap, so keep a margin).
    available = height - 3 - 1 - 5 - 8 - 12 - 2
    return max(3, min(available, 14))


def make_chat_panel():
    """Scrolling chat log of typed messages + replies (newest always visible)."""
    content = Text()
    if not CHAT["log"]:
        content.append("  Type below to talk — she replies here", style=C_DIM)
        content.append("\n  (and speaks aloud unless muted with /q)", style=C_DIM)
    else:
        n = _chat_fit_count()
        for who, text in list(CHAT["log"])[-n:]:
            if who == "you":
                content.append("  you  ", style=f"bold {C_ACCENT}")
            elif who == "!":
                content.append("  err  ", style=f"bold {C_FAILED}")
            else:
                pcolor = C_MOONLIGHT if who == "moonlight" else C_ZERO_TWO
                content.append(f"  {who[:6]:6} ", style=f"bold {pcolor}")
            content.append(f"{text}\n", style="white" if who != "!" else C_FAILED)
    return Panel(content, title="[bold]CHAT[/]", border_style=C_ACCENT, box=box.ROUNDED)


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
    line.append("▌", style=C_ACCENT)  # cursor

    status = Text()
    status.append(" ", style=C_DIM)
    if CHAT["status"]:
        status.append(CHAT["status"], style=C_DIM)
    mute = "" if CHAT["speak"] else "  🔇 muted"
    status.append(mute, style=C_WAITING)

    content = Text()
    content.append_text(line)
    content.append("\n")
    content.append_text(status)
    border = C_WAITING if CHAT["busy"] else pcolor
    return Panel(content, title="[bold]TYPE TO TALK[/]", border_style=border, box=box.ROUNDED)


def make_footer():
    """Footer with controls."""
    footer = Text()
    footer.append("  ", style=C_DIM)
    footer.append("type + Enter", style="bold white")
    footer.append(" send  │  ", style=C_DIM)
    footer.append("Tab", style="bold white")
    footer.append(" persona  │  ", style=C_DIM)
    footer.append("/q", style="bold white")
    footer.append(" mute  │  ", style=C_DIM)
    footer.append("Ctrl+C", style="bold white")
    footer.append(" exit  │  ", style=C_DIM)
    footer.append("starlight voice mode <local|omni|both>", style=C_ACCENT)
    return Align.center(footer)


def make_perf_panel():
    """Performance states: per-stage latency + rolling averages + system load."""
    perf = curl_json("http://127.0.0.1:8760/perf")
    content = Text()
    if not perf:
        content.append("  (offline)", style=C_DIM)
        return Panel(content, title="[bold]PERF[/]", border_style=C_DIM, box=box.ROUNDED)

    avg = perf.get("avg_stage_ms", {})
    n = perf.get("turn_count", 0)

    def ms(v, warn=1500, bad=3000):
        if v is None:
            return "—", C_DIM
        c = C_HEALTHY if v < warn else (C_WAITING if v < bad else C_FAILED)
        return f"{v}ms", c

    content.append("  stages (avg of last ", style=C_DIM)
    content.append(f"{min(n,20)}", style="bold white")
    content.append(" turns)\n", style=C_DIM)

    rows = [
        ("ASR", avg.get("asr_ms")),
        ("LLM ttft", avg.get("llm_ttft_ms")),
        ("TTS 1st sent", avg.get("tts_first_sentence_ms")),
        ("1st audio out", avg.get("first_audio_out_ms")),
    ]
    for label, v in rows:
        txt, col = ms(v)
        content.append(f"  {label:14}", style=C_DIM)
        content.append(f"{txt}\n", style=f"bold {col}")

    tot = perf.get("avg_total_ms", 0)
    best = perf.get("best_total_ms", 0)
    worst = perf.get("worst_total_ms", 0)
    tcol = C_HEALTHY if tot < 4000 else (C_WAITING if tot < 8000 else C_FAILED)
    content.append("  total avg ", style=C_DIM)
    content.append(f"{tot}ms", style=f"bold {tcol}")
    content.append(f"  best {best}  worst {worst}\n", style=C_DIM)

    # Per-turn total latency sparkline (recent turns at a glance)
    turns = perf.get("turns") or []
    totals = [t.get("total_ms") for t in turns if isinstance(t, dict) and t.get("total_ms")]
    totals = [v for v in totals if v]
    if len(totals) >= 3:
        blocks = " ▁▂▃▄▅▆▇█"
        tmax = max(max(totals), 1)
        spark = "".join(blocks[min(int(v / tmax * 7.999), 7)] for v in totals[-40:])
        lcol = C_HEALTHY if tmax < 4000 else C_WAITING
        content.append("  trend     ", style=C_DIM)
        content.append(spark + "\n", style=lcol)

    sysinfo = perf.get("system", {})
    if sysinfo:
        vu = sysinfo.get("vram_used_mb", 0)
        vf = sysinfo.get("vram_free_mb", 0)
        vt = sysinfo.get("vram_total_mb", 1)
        util = sysinfo.get("gpu_util_pct", 0)
        vcol = C_HEALTHY if vf > 800 else (C_WAITING if vf > 300 else C_FAILED)
        content.append(f"  GPU {util}% util  ", style=C_DIM)
        content.append(f"VRAM {vu}/{vt}", style=C_DIM)
        content.append(f"  free {vf}", style=f"bold {vcol}")
        content.append(f"\n  RAM {sysinfo.get('ram_used_gb','?')}/{sysinfo.get('ram_total_gb','?')}GB", style=C_DIM)
        content.append(f"  load {sysinfo.get('load_1m','?')}", style=C_DIM)
        content.append(f"  disk {sysinfo.get('disk_free_gb','?')}GB free", style=C_DIM)

    # Swap pressure — AI procs silently ballooning in swap = latency killer
    su, st, stop_proc = get_swap_pressure()
    if st > 0:
        s_pct = su / st * 100
        scol = C_HEALTHY if su < 6 else (C_WAITING if su < 12 else C_FAILED)
        content.append(f"\n  Swap {su:.1f}/{st:.0f}GB", style=scol)
        if stop_proc and su >= 6:
            content.append(f"  ⚠ {stop_proc} swapped — restart it", style=f"bold {scol}")

    return Panel(content, title="[bold]PERF[/]", border_style=C_ACCENT, box=box.ROUNDED)


def build_dashboard():
    """Build the full dashboard layout.

    3 columns:
      left   = system (VRAM, services, TTS voices, memory)
      center = live audio (LIVE ASR transcript, mic & wake, barge-in)
      right  = conversation (pipeline/LLM, chat log, text box, last turn)
    """
    mode = get_mode()

    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="body"),
        Layout(name="footer", size=1),
    )

    layout["body"].split_row(
        Layout(name="left", ratio=10),
        Layout(name="center", ratio=12),
        Layout(name="right", ratio=12),
    )

    # Left: system state
    layout["left"].split_column(
        Layout(make_vram_bar(), name="vram"),
        Layout(make_services(), name="services"),
        Layout(make_tts_panel(), name="tts"),
        Layout(make_memory_panel(), name="memory"),
        Layout(make_agents_panel(), name="agents"),
    )

    # Center: live audio — LIVE ASR transcript is the star, then mic/wake,
    # pipeline flow, barge-in state, and performance states.
    layout["center"].split_column(
        Layout(make_live_asr(), name="live_asr", size=7),
        Layout(make_mic_meter(), name="mic"),
        Layout(make_pipeline_flow(), name="flow", size=6),
        Layout(make_bargein_panel(), name="bargein"),
        Layout(make_perf_panel(), name="perf", size=12),
    )

    # Right: conversation — live activity log, chat, text box, last turn.
    layout["right"].split_column(
        Layout(make_events(), name="events"),
        Layout(make_chat_panel(), name="chat"),
        Layout(make_textbox(), name="textbox", size=5),
        Layout(make_last_result(), name="last_result", size=8),
    )

    layout["header"].update(make_header(mode))
    layout["footer"].update(make_footer())

    return layout


def main():
    """Run the live dashboard with a type-to-talk text box."""
    console.clear()

    # Check voice loop is running
    if not is_active("starlight-voice-loop"):
        console.print(f"\n  [bold {C_FAILED}]⚠ Voice loop is not running![/]")
        console.print(f"  [{C_DIM}]Start it with: [white]starlight voice start[/]")
        console.print(f"  [{C_DIM}]Text chat needs it. Press Ctrl+C to exit.[/]\n")
        time.sleep(2)

    console.print(f"  [{C_MOONLIGHT}]🌙 Launching Starlight Voice Live Dashboard...[/{C_MOONLIGHT}]")
    console.print(f"  [{C_DIM}]Type to talk · Tab = persona · /q = mute · Ctrl+C = exit[/]")
    time.sleep(1)

    # Start the raw-mode input thread only on a real TTY (so piped/CI runs
    # don't crash on termios).
    interactive = sys.stdin.isatty()
    if interactive:
        threading.Thread(target=_input_thread, daemon=True).start()

    try:
        with Live(build_dashboard(), console=console, refresh_per_second=7, screen=True) as live:
            while True:
                time.sleep(REFRESH_INTERVAL)
                live.update(build_dashboard())
    except KeyboardInterrupt:
        console.print(f"\n  [{C_MOONLIGHT}]🌙 Dashboard closed. Voice loop still running in background.[/]")
        console.print(f"  [{C_DIM}]Stop it with: [white]starlight voice stop[/]")
    except Exception as e:
        console.print(f"\n  [{C_FAILED}]Error: {e}[/]")
        console.print(f"  [{C_DIM}]The dashboard needs a terminal with at least 80x24 size.[/]")


if __name__ == "__main__":
    main()
