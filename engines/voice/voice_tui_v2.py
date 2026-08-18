#!/usr/bin/env python3
"""Starlight Voice TUI v2 — Phase 1 foundation (spec: docs/TUI_SPEC.md).

Design (spec §1–§7, §39, §52–§59, §200):
  THREE information levels:
    L1 LIVE CONTROL   — pipeline strip, live ASR, current response, latency
    L2 PERFORMANCE    — GPU/VRAM/RAM, services, token row
    L3 DIAGNOSTICS    — events, chat log (moved out of primary weight)

  Screen: TOP BAR → PIPELINE STRIP → 3-col MAIN → PERF STRIP → INPUT → FOOTER
  Responsive: <100 compact · 100–140 normal · 140–180 wide · >180 expanded.
  Theme engine: semantic colors (meaning, not decoration) + status symbols.
  Data: tiered polling — voice 6Hz, system 0.5Hz (spec §73).

Replaces voice_tui.py once verified. Launch: `starlight ui` or
`python engines/voice/voice_tui_v2.py`.
"""

import json
import os
import subprocess
import sys
import termios
import threading
import time
import tty
import urllib.request
from collections import deque
from datetime import datetime

from rich import box
from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.panel import Panel
from rich.text import Text

# ════════════════════════════════════════════════════════════
# §52/§53 THEME ENGINE — semantic colors, meaning not decoration
# ════════════════════════════════════════════════════════════

THEMES = {
    # Moonlight signature: black + emerald + violet consciousness (spec Part B §14)
    "moonlight": {
        "primary": "#C4B5FD",   # voice/personality (violet)
        "accent": "#34D399",    # emerald — healthy/live
        "info": "#67E8F9",      # cyan — information
        "system": "#93C5FD",    # blue — system
        "warning": "#FDE047",   # yellow
        "error": "#FCA5A5",     # red
        "dim": "#6B7280",
        "text": "#E5E7EB",
        "border": "#3B3654",
        "border_active": "#34D399",
    },
    "jarvis": {  # teal/blue elegant (Part B §13)
        "primary": "#7DD3FC", "accent": "#2DD4BF", "info": "#67E8F9",
        "system": "#60A5FA", "warning": "#FCD34D", "error": "#F87171",
        "dim": "#64748B", "text": "#E2E8F0", "border": "#1E3A4C",
        "border_active": "#2DD4BF",
    },
    "ultron": {  # aggressive red/orange (Part B §12)
        "primary": "#FB923C", "accent": "#F87171", "info": "#FDBA74",
        "system": "#FCA5A5", "warning": "#FDE047", "error": "#EF4444",
        "dim": "#78716C", "text": "#FEF2F2", "border": "#4C1D1D",
        "border_active": "#EF4444",
    },
    "amber": {
        "primary": "#FCD34D", "accent": "#FBBF24", "info": "#FDE68A",
        "system": "#F59E0B", "warning": "#FB923C", "error": "#F87171",
        "dim": "#78716C", "text": "#FEF3C7", "border": "#44371D",
        "border_active": "#FBBF24",
    },
    "mono": {
        "primary": "#FFFFFF", "accent": "#D1D5DB", "info": "#9CA3AF",
        "system": "#9CA3AF", "warning": "#E5E7EB", "error": "#FFFFFF",
        "dim": "#6B7280", "text": "#F9FAFB", "border": "#374151",
        "border_active": "#FFFFFF",
    },
}

THEME_FILE = os.path.expanduser("~/.config/starlight/tui_theme")


def load_theme_name():
    try:
        with open(THEME_FILE) as f:
            name = f.read().strip()
        if name in THEMES:
            return name
    except Exception:
        pass
    return "moonlight"


THEME_NAME = load_theme_name()
T = THEMES[THEME_NAME]

# ════════════════════════════════════════════════════════════
# §57 STATUS SYMBOLS + §78 ASCII fallback
# ════════════════════════════════════════════════════════════

UNICODE_OK = os.environ.get("STARLIGHT_TUI_ASCII", "") == ""

SYM = {
    "running": "●" if UNICODE_OK else "*",
    "idle": "○" if UNICODE_OK else "o",
    "starting": "◐" if UNICODE_OK else ">",
    "paused": "◌" if UNICODE_OK else "-",
    "complete": "✓" if UNICODE_OK else "+",
    "warning": "▲" if UNICODE_OK else "!",
    "error": "✕" if UNICODE_OK else "x",
    "active": "⚡" if UNICODE_OK else ">",
    "processing": "→" if UNICODE_OK else ">",
    "arrow": "→" if UNICODE_OK else "->",
    "heart": "♥" if UNICODE_OK else "<3",
}

SPARK_CHARS = "▁▂▃▄▅▆▇█" if UNICODE_OK else "._-~*#%@"
BAR_FULL = "█" if UNICODE_OK else "#"
BAR_EMPTY = "░" if UNICODE_OK else "-"

# ════════════════════════════════════════════════════════════
# §58 NUMBER FORMATTING + §177/§179 data age & N/A
# ════════════════════════════════════════════════════════════


def fmt_mb(mb):
    """5355 MB → '5.36 GB'; small values stay MB."""
    if mb is None:
        return "N/A"
    if mb >= 1024:
        return f"{mb/1024:.2f} GB"
    return f"{int(mb)} MB"


def fmt_ms(ms):
    if ms is None:
        return "N/A"
    if ms >= 1000:
        return f"{ms/1000:.2f}s"
    return f"{int(ms)}ms"


def fmt_pct(p):
    return "N/A" if p is None else f"{p:.0f}%"


def fmt_age(ts):
    """Human age of a unix timestamp; None → 'N/A'."""
    if not ts:
        return "N/A"
    d = time.time() - ts
    if d < 60:
        return f"{d:.0f}s ago"
    if d < 3600:
        return f"{d/60:.0f}m ago"
    return f"{d/3600:.1f}h ago"


def percentile(vals, p):
    """p-th percentile (0–100) of a list; None if empty."""
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def mask(text):
    """§80 privacy mode: mask transcript content, keep length shape."""
    if not CHAT.get("privacy") or not text:
        return text
    return "".join("•" if not c.isspace() else " " for c in text)


def bar(pct, width, color=None):
    """Horizontal gauge bar. pct 0–100."""
    if pct is None:
        return Text("N/A", style=T["dim"])
    pct = max(0.0, min(100.0, pct))
    n = int(round(width * pct / 100))
    c = color or _pct_color(pct)
    t = Text()
    t.append(BAR_FULL * n, style=c)
    t.append(BAR_EMPTY * (width - n), style=T["dim"])
    return t


def _pct_color(pct, warn=75, crit=90):
    if pct >= crit:
        return T["error"]
    if pct >= warn:
        return T["warning"]
    return T["accent"]


def sparkline(values, width=16):
    """▁▂▃▄▆▇ sparkline from a numeric deque (spec §20/§27/§72)."""
    vals = list(values)[-width:]
    if not vals:
        return Text("·" * width, style=T["dim"])
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1.0
    t = Text()
    for v in vals:
        idx = int((v - lo) / rng * (len(SPARK_CHARS) - 1))
        t.append(SPARK_CHARS[idx], style=T["info"])
    # pad left so the line is stable-width as history fills
    pad = width - len(vals)
    if pad > 0:
        t = Text(" " * pad) + t
    return t


def kv(label, value, unit="", vstyle=None):
    """'LABEL  value' row: dim label, bright value (spec §56 typography)."""
    t = Text()
    t.append(f"{label:<9}", style=T["dim"])
    t.append(str(value), style=vstyle or f"bold {T['text']}")
    if unit:
        t.append(f" {unit}", style=T["dim"])
    return t


# ════════════════════════════════════════════════════════════
# §131/§134 STATE — structured data, tiered polling (§73)
# ════════════════════════════════════════════════════════════

MODE_FILE = "/tmp/starlight_voice_mode"
HIST = 60  # samples kept per metric


def _curl_json(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _run(cmd, timeout=4):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


class State:
    """All TUI data in one place; widgets never touch backends directly."""

    def __init__(self):
        self.mode = "both"
        self.ts_stats = 0.0      # freshness stamps (§177)
        self.ts_sysmon = 0.0
        self.ts_gpu = 0.0
        # voice (fast)
        self.stats = {}
        # system (slow)
        self.sysmon = {}
        self.memory = {}          # §19 /memory endpoint
        self.last_result = {}     # §16 /last_result (streaming response source)
        self.perf = {}            # §7 /perf — real per-stage voice-turn latencies
        self.gpu_util = None
        self.gpu_temp = None
        self.gpu_power = None
        self.vram_used = None
        self.vram_total = None
        self.gpu_procs = []
        self.services = {}
        # histories (§60/§72)
        self.h_vram = deque(maxlen=HIST)
        self.h_gpu = deque(maxlen=HIST)
        self.h_ram = deque(maxlen=HIST)
        self.h_temp = deque(maxlen=HIST)
        self.h_rms = deque(maxlen=HIST)
        self.h_latency = deque(maxlen=HIST)  # total turn latency
        self.h_cpu = deque(maxlen=HIST)
        self.h_net = deque(maxlen=HIST)      # net kB/s
        self._cpu_prev = None                # (idle, total) jiffies
        self._net_prev = None                # (bytes, ts)
        # session metrics (§64/§99)
        self.turns = 0
        self.lat_sum = 0.0
        self.wake_count = 0
        self.interrupts = 0
        self.errors = 0
        self.started = time.time()
        self.alerts_seen = set()
        self._post_wake_prev = False   # edge-detect wake triggers
        self._ints_prev = 0            # edge-detect barge-in interrupts
        self.last_wake_ts = 0.0
        self.last_wake_persona = ""

    # ── polling ────────────────────────────────────────────
    def sample_cpu(self):
        """CPU% from /proc/stat delta (no psutil dependency)."""
        try:
            with open("/proc/stat") as f:
                parts = f.readline().split()[1:]
            vals = [int(x) for x in parts]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)  # idle + iowait
            total = sum(vals)
            if self._cpu_prev:
                pidle, ptotal = self._cpu_prev
                dt = total - ptotal
                if dt > 0:
                    pct = 100.0 * (1.0 - (idle - pidle) / dt)
                    self.h_cpu.append(max(0.0, min(100.0, pct)))
            self._cpu_prev = (idle, total)
        except Exception:
            pass

    def sample_net(self):
        """Network throughput kB/s from /proc/net/dev delta."""
        try:
            rx = tx = 0
            with open("/proc/net/dev") as f:
                for line in f.readlines()[2:]:
                    if ":" not in line:
                        continue
                    iface = line.split(":")[0].strip()
                    if iface == "lo":
                        continue
                    cols = line.split(":")[1].split()
                    rx += int(cols[0])
                    tx += int(cols[8])
            now = time.time()
            if self._net_prev:
                pbytes, pts = self._net_prev
                dt = now - pts
                if dt > 0:
                    kbs = (rx + tx - pbytes) / dt / 1024.0
                    self.h_net.append(max(0.0, kbs))
            self._net_prev = (rx + tx, now)
        except Exception:
            pass

    def poll_fast(self):
        """/stats — voice pipeline state (~6Hz)."""
        d = _curl_json("http://127.0.0.1:8760/stats", timeout=1)
        if d:
            self.stats = d
            self.ts_stats = time.time()
            cap = d.get("capture", {})
            self.h_rms.append(cap.get("rms", 0.0))
            # §10 wake trigger edge-detection (count real triggers)
            pw = bool(d.get("post_wake"))
            if pw and not self._post_wake_prev:
                self.wake_count += 1
                self.last_wake_ts = time.time()
                self.last_wake_persona = d.get("last_wake_persona", "")
                notify(f"wake: {self.last_wake_persona or '?'}", "ok")
            self._post_wake_prev = pw
            # §14 barge-in interrupt edge-detection
            ints = d.get("barge_in", {}).get("interrupt_count", 0) or 0
            if ints > self._ints_prev:
                self.interrupts += ints - self._ints_prev
                notify("barge-in: interrupted", "warn")
            self._ints_prev = ints
        # §16 streaming/last response (cheap, same host)
        lr = _curl_json("http://127.0.0.1:8760/last_result", timeout=1)
        if lr:
            self.last_result = lr

    def poll_slow(self):
        """/sysmon + nvidia-smi + services (~0.5Hz)."""
        self.sample_cpu()
        self.sample_net()
        # §7 real per-stage voice-turn latencies
        pf = _curl_json("http://127.0.0.1:8760/perf", timeout=1)
        if pf:
            self.perf = pf
        d = _curl_json("http://127.0.0.1:8760/sysmon", timeout=2)
        if d:
            self.sysmon = d
            self.ts_sysmon = time.time()
            snap = d.get("snapshot", {})
            self.services = snap.get("services", {})
            if snap.get("vram_used") is not None:
                self.vram_used = snap["vram_used"]
                self.vram_total = (snap["vram_used"] + snap.get("vram_free", 0)) or 6144
                self.h_vram.append(self.vram_used)
            if snap.get("ram_pct") is not None:
                self.h_ram.append(snap["ram_pct"])

        out = _run("nvidia-smi --query-gpu=utilization.gpu,temperature.gpu,power.draw,"
                   "memory.used,memory.total --format=csv,noheader,nounits")
        if out:
            p = [x.strip() for x in out.split(",")]
            if len(p) >= 5:
                try:
                    self.gpu_util = int(p[0])
                    self.gpu_temp = int(p[1])
                    self.gpu_power = int(float(p[2]))
                    self.vram_used = int(p[3])
                    self.vram_total = int(p[4])
                    self.h_gpu.append(self.gpu_util)
                    self.h_temp.append(self.gpu_temp)
                    self.ts_gpu = time.time()
                except ValueError:
                    pass

        procs = _run("nvidia-smi --query-compute-apps=pid,process_name,used_memory "
                     "--format=csv,noheader,nounits")
        gp = []
        for line in procs.splitlines():
            if "," in line:
                parts = [x.strip() for x in line.split(",")]
                if len(parts) >= 3:
                    try:
                        gp.append((parts[1].split("/")[-1][:24], int(parts[2])))
                    except ValueError:
                        pass
        self.gpu_procs = sorted(gp, key=lambda x: -x[1])

        # §19 conversation memory
        mem = _curl_json("http://127.0.0.1:8760/memory", timeout=1)
        if mem:
            self.memory = mem

        try:
            with open(MODE_FILE) as f:
                self.mode = f.read().strip() or "both"
        except Exception:
            self.mode = "both"

    # ── derived (§4 health model) ─────────────────────────
    def svc_active(self, name):
        return self.services.get(name) == "active" or \
            _run(f"systemctl --user is-active {name}") == "active"

    def pipeline_ok(self):
        """Which core legs are up, for health + pipeline strip."""
        mode = self.mode
        llm_up = (self.svc_active("starlight-llm") if mode == "local"
                  else _curl_json("http://127.0.0.1:20128/v1/models", timeout=1) is not None
                  if mode == "omni" else True)
        return {
            "voice_loop": self.svc_active("starlight-voice-loop"),
            "asr": self.svc_active("starlight-asr"),
            "tts": self.svc_active("moonlight-tts"),
            "llm": llm_up,
        }

    def health(self):
        """§4: NOMINAL / DEGRADED / WARNING / CRITICAL / OFFLINE + reasons."""
        reasons = []
        legs = self.pipeline_ok()
        if not legs["voice_loop"]:
            return "OFFLINE", ["voice loop down"]
        down = [k for k, v in legs.items() if not v]
        vram_pct = (self.vram_used / self.vram_total * 100) if self.vram_total else None
        snap = self.sysmon.get("snapshot", {})
        ram_pct = snap.get("ram_pct")

        level = "NOMINAL"
        if vram_pct is not None and vram_pct >= 95:
            level, reasons = "CRITICAL", [f"VRAM {vram_pct:.0f}%"]
        elif down:
            level = "DEGRADED"
            reasons.append(f"{', '.join(down)} down")
        if vram_pct is not None and vram_pct >= 90 and level == "NOMINAL":
            level = "WARNING"
            reasons.append(f"VRAM {vram_pct:.0f}%")
        if ram_pct is not None and ram_pct >= 90 and level in ("NOMINAL",):
            level = "WARNING"
            reasons.append(f"RAM {ram_pct:.0f}%")
        # crash-prediction alerts from sysmon (§62)
        for a in self.sysmon.get("alerts", [])[-3:]:
            if a.get("level") in ("warn", "critical") and level == "NOMINAL":
                level = "WARNING"
            if a.get("level") == "warn":
                msg = a.get("message", "")[:44]
                if msg and msg not in reasons:
                    reasons.append(msg)
        return level, reasons

    # ── voice helpers ──────────────────────────────────────
    @property
    def capture(self):
        return self.stats.get("capture", {})

    @property
    def wake(self):
        return self.stats.get("wake", {})

    @property
    def live_asr(self):
        return self.stats.get("live_asr", {})

    @property
    def barge(self):
        return self.stats.get("barge_in", {})

    @property
    def vad(self):
        return self.stats.get("vad", {})

    def stage_now(self):
        """Active pipeline stage for the strip (§5)."""
        s = self.stats
        if s.get("post_wake"):
            if self.live_asr.get("active"):
                return "ASR"
            return "VERIFY"
        if self.barge.get("is_playing"):
            return "SPEAK"
        if CHAT["busy"]:
            return "LLM"
        return "MIC"


STATE = State()

# ════════════════════════════════════════════════════════════
# CHAT / INPUT state (kept from v1, spec §15/§44)
# ════════════════════════════════════════════════════════════

CHAT = {
    "buffer": "",
    "persona": "moonlight",
    "speak": True,
    "busy": False,
    "log": deque(maxlen=60),
    "status": "",
    "response_stream": "",   # §16 streaming response view
    "last_latency": None,
    "history": deque(maxlen=100),   # §46 persisted command history
    "hist_idx": None,               # position while arrow-key browsing
    "privacy": False,               # §80 privacy mode — mask transcript text
}

HIST_FILE = os.path.expanduser("~/.config/starlight/tui_history")


def load_history():
    try:
        with open(HIST_FILE) as f:
            for line in f:
                line = line.rstrip("\n")
                if line:
                    CHAT["history"].append(line)
    except Exception:
        pass


def save_history_entry(text):
    CHAT["history"].append(text)
    CHAT["hist_idx"] = None
    try:
        os.makedirs(os.path.dirname(HIST_FILE), exist_ok=True)
        with open(HIST_FILE, "a") as f:
            f.write(text + "\n")
        # trim file to last 100
        with open(HIST_FILE) as f:
            lines = f.readlines()[-100:]
        with open(HIST_FILE, "w") as f:
            f.writelines(lines)
    except Exception:
        pass


load_history()

NOTIFY = deque(maxlen=8)  # §95 bottom notifications


def notify(msg, level="info"):
    NOTIFY.append((time.time(), level, msg))


def send_chat(text):
    CHAT["busy"] = True
    CHAT["status"] = "thinking…"
    CHAT["log"].append(("you", text))
    persona, speak = CHAT["persona"], CHAT["speak"]

    def _worker():
        t0 = time.time()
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
            lat = data.get("latency") or (time.time() - t0)
            CHAT["last_latency"] = lat
            STATE.h_latency.append(lat * 1000)
            STATE.turns += 1
            STATE.lat_sum += lat
            CHAT["log"].append((who, reply or "(no reply)"))
            CHAT["status"] = f"replied in {lat:.1f}s"
        except Exception as e:
            CHAT["log"].append(("!", f"chat failed: {e}"))
            CHAT["status"] = "error — is the voice loop running?"
            STATE.errors += 1
        finally:
            CHAT["busy"] = False

    threading.Thread(target=_worker, daemon=True).start()


# ════════════════════════════════════════════════════════════
# §3 TOP BAR
# ════════════════════════════════════════════════════════════

def make_topbar(width):
    level, reasons = STATE.health()
    hcol = {"NOMINAL": T["accent"], "DEGRADED": T["warning"],
            "WARNING": T["warning"], "CRITICAL": T["error"],
            "OFFLINE": T["error"]}[level]
    now = datetime.now().strftime("%H:%M:%S")
    mode = STATE.mode.upper()
    mode_col = {"LOCAL": T["accent"], "OMNI": T["info"],
                "BOTH": T["primary"], "CLOUD": T["info"]}.get(mode, T["warning"])

    l1 = Text()
    l1.append("★ ", style=f"bold {T['primary']}")
    l1.append("STARLIGHT VOICE", style=f"bold {T['text']}")
    l1.append("   ")
    l1.append(mode, style=f"bold {mode_col}")
    l1.append("   ")
    l1.append(f"{SYM['running']} {level}", style=f"bold {hcol}")
    if reasons:
        l1.append(f"  {SYM['warning']} {reasons[0][:40]}", style=T["warning"])

    r1 = Text()
    r1.append(now, style=T["dim"])
    r1.append("  ")
    if CHAT.get("privacy"):
        r1.append("PRIVACY ", style=f"bold {T['warning']}")
    mic = "ON" if CHAT["speak"] else "MUTED"  # §158 mute always visible
    r1.append(f"🎙 {mic}", style=T["accent"] if CHAT["speak"] else T["error"])

    l2 = Text()
    gu = STATE.gpu_util
    l2.append("GPU ", style=T["dim"])
    l2.append(fmt_pct(gu), style=f"bold {_pct_color(gu or 0)}")
    l2.append("   VRAM ", style=T["dim"])
    if STATE.vram_used is not None:
        vp = STATE.vram_used / STATE.vram_total * 100 if STATE.vram_total else 0
        l2.append(f"{fmt_mb(STATE.vram_used)}/{fmt_mb(STATE.vram_total)}",
                  style=f"bold {_pct_color(vp)}")
    else:
        l2.append("N/A", style=T["dim"])
    snap = STATE.sysmon.get("snapshot", {})
    l2.append("   RAM ", style=T["dim"])
    rp = snap.get("ram_pct")
    l2.append(fmt_pct(rp), style=f"bold {_pct_color(rp or 0)}")
    l2.append("   DISK ", style=T["dim"])
    l2.append(f"{snap.get('disk_free_gb', 'N/A')}G free", style=T["dim"])

    # justify: l1 left, r1 right on line 1
    pad = max(1, width - len(l1.plain) - len(r1.plain) - 2)
    line1 = Text.assemble(l1, " " * pad, r1)
    return Group(line1, l2)


# ════════════════════════════════════════════════════════════
# §5/§6 PIPELINE STRIP — live stage highlight
# ════════════════════════════════════════════════════════════

PIPE_STAGES = ["MIC", "WAKE", "VERIFY", "ASR", "LLM", "TTS", "SPEAK"]


def make_pipeline_strip():
    active = STATE.stage_now()
    legs = STATE.pipeline_ok()
    up = {
        "MIC": STATE.capture.get("running", False),
        "WAKE": legs["voice_loop"],
        "VERIFY": legs["voice_loop"],
        "ASR": legs["asr"],
        "LLM": legs["llm"],
        "TTS": legs["tts"],
        "SPEAK": legs["tts"],
    }
    t = Text()
    t.append("  ")
    for i, st in enumerate(PIPE_STAGES):
        is_active = st == active
        ok = up[st]
        if is_active:
            t.append(f" {st} ", style=f"bold white on {T['border_active']}")
            t.append(" ", style=T["dim"])
            t.append(f"{SYM['active']}", style=T["border_active"])
            t.append(" ", style=T["dim"])
        elif ok:
            t.append(f" {st} ", style=f"bold {T['dim']}")
            t.append(f"{SYM['complete']}", style=T["accent"])
            t.append(" ", style=T["dim"])
        else:
            t.append(f" {st} ", style=T["dim"])
            t.append(f"{SYM['error']}", style=T["error"])
            t.append(" ", style=T["dim"])
        if i < len(PIPE_STAGES) - 1:
            t.append("→ ", style=T["dim"])
    # voice-activity state on the right (§160)
    vad = STATE.vad
    if vad.get("is_speaking"):
        va, vc = "SPEECH", T["accent"]
    elif STATE.live_asr.get("active"):
        va, vc = "LISTENING", T["info"]
    elif CHAT["busy"]:
        va, vc = "PROCESSING", T["warning"]
    elif STATE.barge.get("is_playing"):
        va, vc = "SPEAKING", T["primary"]
    else:
        va, vc = "SILENCE", T["dim"]
    t.append(f"    {va}", style=f"bold {vc}")
    return t


# ════════════════════════════════════════════════════════════
# LEFT COLUMN — SYSTEM (§25/§26/§23 compact)
# ════════════════════════════════════════════════════════════

def make_gpu_panel():
    rows = []
    gu = STATE.gpu_util
    rows.append(Text.assemble(
        Text("UTIL ", style=T["dim"]),
        Text(fmt_pct(gu), style=f"bold {_pct_color(gu or 0)}"),
        Text("  "), bar(gu, 14)))
    vp = (STATE.vram_used / STATE.vram_total * 100) if STATE.vram_total else None
    rows.append(Text.assemble(
        Text("VRAM ", style=T["dim"]),
        Text(f"{fmt_mb(STATE.vram_used)}", style=f"bold {_pct_color(vp or 0)}"),
        Text(f"/{fmt_mb(STATE.vram_total)} ", style=T["dim"]),
        bar(vp, 14)))
    rows.append(Text.assemble(
        Text("TEMP ", style=T["dim"]),
        Text(f"{STATE.gpu_temp}°C" if STATE.gpu_temp is not None else "N/A",
             style=f"bold {_pct_color((STATE.gpu_temp or 0) - 20, warn=65, crit=80)}"),
        Text("  PWR ", style=T["dim"]),
        Text(f"{STATE.gpu_power}W" if STATE.gpu_power is not None else "N/A",
             style=T["text"]),
        Text("  "), sparkline(STATE.h_temp, 8)))
    # §26 VRAM breakdown per process
    if STATE.gpu_procs:
        rows.append(Text(" "))
        tot = STATE.vram_total or 6144
        for name, mb in STATE.gpu_procs[:4]:
            w = max(1, int(mb / tot * 14))
            rows.append(Text.assemble(
                Text(f"{name[:10]:<10}", style=T["dim"]),
                Text(BAR_FULL * w, style=T["system"]),
                Text(f" {fmt_mb(mb)}", style=T["text"])))
    return Panel(Group(*rows), title=f"[bold {T['system']}]GPU[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


def make_services_panel():
    legs = STATE.pipeline_ok()
    rows = []
    items = [
        ("Voice Loop", legs["voice_loop"], "starlight-voice-loop"),
        ("ASR", legs["asr"], "starlight-asr"),
        ("LLM", legs["llm"], "starlight-llm"),
        ("TTS", legs["tts"], "moonlight-tts"),
    ]
    for name, ok, unit in items:
        rows.append(Text.assemble(
            Text(f"{SYM['running'] if ok else SYM['error']} ",
                 style=T["accent"] if ok else T["error"]),
            Text(f"{name:<11}", style=T["text"] if ok else T["error"]),
            Text("RUNNING" if ok else "DOWN",
                 style=T["dim"] if ok else f"bold {T['error']}")))
    # §97 stale detection — data freshness, "updated Xs ago" never silent 0
    age = time.time() - STATE.ts_stats if STATE.ts_stats else None
    rows.append(Text.assemble(
        Text("data ", style=T["dim"]),
        Text(fmt_age(STATE.ts_stats) if STATE.ts_stats else "N/A",
             style=T["accent"] if (age or 99) < 5 else T["warning"]),
        Text("  svc ", style=T["dim"]),
        Text(fmt_age(STATE.ts_sysmon) if STATE.ts_sysmon else "N/A",
             style=T["dim"])))
    return Panel(Group(*rows), title=f"[bold {T['system']}]SERVICES[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


def make_system_left():
    snap = STATE.sysmon.get("snapshot", {})
    cpu = STATE.h_cpu[-1] if STATE.h_cpu else None
    net = STATE.h_net[-1] if STATE.h_net else None
    rows = [
        Text.assemble(Text("CPU      ", style=T["dim"]),
                      Text(fmt_pct(cpu), style=f"bold {_pct_color(cpu or 0)}"),
                      Text("  "), sparkline(STATE.h_cpu, 10)),
        Text.assemble(Text("RAM      ", style=T["dim"]),
                      Text(fmt_pct(snap.get("ram_pct")),
                           style=f"bold {_pct_color(snap.get('ram_pct') or 0)}"),
                      Text("  "), sparkline(STATE.h_ram, 10)),
        Text.assemble(Text("NET      ", style=T["dim"]),
                      Text(f"{net:.0f}kB/s" if net is not None else "N/A",
                           style=T["text"]),
                      Text("  "), sparkline(STATE.h_net, 10)),
        kv("Load", f"{snap.get('load', 'N/A')}"),
        kv("Swap", fmt_pct(snap.get("swap_pct")),
           vstyle=_pct_color(snap.get("swap_pct") or 0)),
        kv("Disk", f"{snap.get('disk_free_gb', 'N/A')}G free",
           vstyle=_pct_color(snap.get("disk_pct") or 0, warn=80, crit=92)),
    ]
    return Panel(Group(*rows), title=f"[bold {T['system']}]SYSTEM[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


def make_latency_stats():
    """§60/§64 real voice-turn latency stats from /perf (AVG/P50/P95/P99)."""
    turns = STATE.perf.get("turns", [])
    totals = [t.get("total_ms", 0) for t in turns if t.get("total_ms")]
    rows = []
    if totals:
        rows.append(Text.assemble(
            Text("Turns ", style=T["dim"]), Text(str(len(totals)), style=f"bold {T['text']}"),
            Text("  AVG ", style=T["dim"]), Text(fmt_ms(sum(totals)/len(totals)), style=f"bold {T['accent']}"),
            Text("  P50 ", style=T["dim"]), Text(fmt_ms(percentile(totals, 50)), style=T["text"]),
            Text("  P95 ", style=T["dim"]), Text(fmt_ms(percentile(totals, 95)), style=T["warning"]),
            Text("  P99 ", style=T["dim"]), Text(fmt_ms(percentile(totals, 99)), style=T["error"])))
        rows.append(Text.assemble(Text("hist ", style=T["dim"]), sparkline(totals, 20)))
    else:
        rows.append(Text("no voice turns yet", style=T["dim"]))
    # per-stage rolling averages from /perf
    avg = STATE.perf.get("avg", {})
    if avg:
        st = Text()
        for k in ("asr_ms", "llm_ttft_ms", "tts_first_sentence_ms", "first_audio_out_ms"):
            if k in avg:
                label = {"asr_ms": "ASR", "llm_ttft_ms": "TTFT",
                         "tts_first_sentence_ms": "TTS1", "first_audio_out_ms": "AUD"}[k]
                st.append(f"{label} ", style=T["dim"])
                st.append(fmt_ms(avg[k]), style=T["text"])
                st.append("  ")
        rows.append(st)
    return Panel(Group(*rows), title=f"[bold {T['info']}]VOICE LATENCY[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


# ════════════════════════════════════════════════════════════
# CENTER COLUMN — CURRENT INTERACTION (§8/§10/§11/§16)
# ════════════════════════════════════════════════════════════

def make_live_asr():
    """§8: STATE / AUDIO / PARTIAL / FINAL — the star of the show."""
    la = STATE.live_asr
    vad = STATE.vad
    active = la.get("active", False)

    rows = []
    st = Text()
    if active:
        st.append(f"{SYM['running']} STREAMING", style=f"bold {T['info']}")
    else:
        st.append(f"{SYM['idle']} IDLE", style=T["dim"])
    st.append(f"   silence {vad.get('silence_duration', 0):.1f}s", style=T["dim"])
    if la.get("first_partial_ms") is not None:
        st.append(f"   first {fmt_ms(la['first_partial_ms'])}", style=T["dim"])
    if la.get("finish_latency_ms") is not None:
        st.append(f"   final {fmt_ms(la['finish_latency_ms'])}", style=T["dim"])
    rows.append(st)

    rows.append(Text.assemble(Text("AUDIO ", style=T["dim"]),
                              sparkline(STATE.h_rms, 24)))

    partial = la.get("last_partial") or ""
    final = la.get("last_final") or ""
    p = Text()
    p.append("PARTIAL ", style=T["dim"])
    p.append(f'"{mask(partial)[:48]}"' if partial else "—",
             style=T["info"] if partial else T["dim"])
    rows.append(p)
    f = Text()
    f.append("FINAL   ", style=T["dim"])
    f.append(f'"{mask(final)[:48]}"' if final else "—",
             style=f"bold {T['text']}" if final else T["dim"])
    rows.append(f)
    return Panel(Group(*rows), title=f"[bold {T['info']}]LIVE ASR[/]",
                 border_style=T["info"] if active else T["border"],
                 box=box.ROUNDED, padding=(0, 1))


def make_wake_panel():
    """§10: per-word score bars + threshold + trigger counts; §11 verification."""
    w = STATE.wake
    scores = w.get("last_scores", {})
    thresh = w.get("threshold", {})
    rows = []
    for name in ("moonlight", "zero_two"):
        sc = scores.get(name, 0.0)
        th = thresh.get(name, 0.3)
        hit = sc >= th
        col = T["primary"] if name == "moonlight" else "#F472B6"
        rows.append(Text.assemble(
            Text(f"{name:<10}", style=col),
            bar(sc * 100, 12, color=col if hit else T["dim"]),
            Text(f" {sc:.3f}", style=f"bold {col}" if hit else T["dim"]),
            Text(f"/{th:.2f}", style=T["dim"])))
    cap = STATE.capture
    rows.append(Text.assemble(
        Text("MIC ", style=T["dim"]),
        bar((cap.get("rms", 0) or 0) * 400, 12),
        Text(f" rms {cap.get('rms', 0):.3f}", style=T["dim"]),
        Text(f"  {cap.get('device_label', '?')}", style=T["dim"])))
    # §10 trigger stats
    rows.append(Text.assemble(
        Text("Triggers ", style=T["dim"]),
        Text(str(STATE.wake_count), style=f"bold {T['accent']}"),
        Text("  last ", style=T["dim"]),
        Text(fmt_age(STATE.last_wake_ts) if STATE.last_wake_ts else "—",
             style=T["text"]),
        Text(f"  ({STATE.last_wake_persona})" if STATE.last_wake_persona else "",
             style=T["dim"])))
    # §11 speaker verification
    v = STATE.stats.get("verifier", {})
    if v:
        sc = v.get("last_score")
        ok = sc is not None and sc >= v.get("threshold", 0.02)
        rows.append(Text.assemble(
            Text("Speaker  ", style=T["dim"]),
            Text(f"{SYM['running']} VERIFIED" if ok else
                 (f"{SYM['idle']} score {sc:.3f}" if sc is not None else f"{SYM['idle']} idle"),
                 style=T["accent"] if ok else T["dim"]),
            Text(f"  thr {v.get('threshold', 0.02):.3f}", style=T["dim"]),
            Text("  OFF" if not v.get("enabled") else "", style=T["warning"])))
    return Panel(Group(*rows), title=f"[bold {T['primary']}]WAKE[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


def make_response_panel():
    """§16 streaming response + §15 chat viewport + last voice turn."""
    rows = []
    # last few chat messages, newest at bottom
    msgs = list(CHAT["log"])[-5:]
    for who, text in msgs:
        if who == "you":
            rows.append(Text.assemble(Text("YOU ", style=f"bold {T['info']}"),
                                      Text(mask(text)[:120], style=T["text"])))
        elif who == "!":
            rows.append(Text(text[:120], style=T["error"]))
        else:
            rows.append(Text.assemble(
                Text(f"{who.upper()[:9]} ", style=f"bold {T['primary']}"),
                Text(mask(text)[:120], style=T["text"])))
    # §16 last voice turn (from /last_result) — the live voice conversation
    lr = STATE.last_result
    tr = (lr.get("transcript") or "").strip()
    resp = (lr.get("response") or "").strip()
    if tr or resp:
        if msgs:
            rows.append(Text("─" * 8, style=T["border"]))
        if tr:
            rows.append(Text.assemble(Text("HEARD ", style=f"bold {T['info']}"),
                                      Text(f'"{mask(tr)[:100]}"', style=T["text"])))
        if resp:
            rows.append(Text.assemble(
                Text(f"{(lr.get('persona') or 'moonlight').upper()[:9]} ",
                     style=f"bold {T['primary']}"),
                Text(mask(resp)[:160], style=T["text"])))
    if CHAT["busy"]:
        rows.append(Text(f"{SYM['processing']} thinking…", style=T["warning"]))
    if not rows:
        rows.append(Text("Say 'Moonlight' or type below…", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['primary']}]CONVERSATION[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


# ════════════════════════════════════════════════════════════
# RIGHT COLUMN — ACTIVITY (§31 events, §12 TTS, §14 barge-in)
# ════════════════════════════════════════════════════════════

def make_tts_panel():
    b = STATE.barge
    tts_up = STATE.pipeline_ok()["tts"]
    rows = [
        Text.assemble(
            Text(f"{SYM['running'] if tts_up else SYM['error']} ",
                 style=T["accent"] if tts_up else T["error"]),
            Text("GPT-SoVITS FP16", style=T["text"] if tts_up else T["error"])),
        Text.assemble(Text("Voice    ", style=T["dim"]),
                      Text(CHAT["persona"], style=f"bold {T['primary']}")),
        Text.assemble(Text("Playing  ", style=T["dim"]),
                      Text("YES" if b.get("is_playing") else "no",
                           style=f"bold {T['accent']}" if b.get("is_playing") else T["dim"])),
        Text.assemble(Text("Barge-in ", style=T["dim"]),
                      Text(f"{SYM['running']} ARMED" if b.get("enabled") else f"{SYM['paused']} OFF",
                           style=T["accent"] if b.get("enabled") else T["dim"]),
                      Text(f"  thr {b.get('effective_threshold', 0):.3f}", style=T["dim"]),
                      Text(f"  ints {b.get('interrupt_count', 0)}", style=T["dim"])),
    ]
    return Panel(Group(*rows), title=f"[bold {T['primary']}]TTS[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


def make_activity_panel():
    """§31 event bus + §62 sysmon alerts with severity symbols (§32)."""
    rows = []
    # sysmon alerts (crash predictions etc.) — most recent first
    for a in STATE.sysmon.get("alerts", [])[-2:]:
        lvl = a.get("level", "info")
        sym = {"warn": SYM["warning"], "critical": SYM["error"]}.get(lvl, SYM["idle"])
        col = {"warn": T["warning"], "critical": T["error"]}.get(lvl, T["info"])
        rows.append(Text.assemble(
            Text(f"{sym} ", style=col),
            Text(a.get("message", "")[:58], style=col)))
    now = time.time()
    for ts, level, msg in list(NOTIFY)[-5:]:
        sym = {"info": SYM["idle"], "ok": SYM["complete"],
               "warn": SYM["warning"], "error": SYM["error"]}.get(level, SYM["idle"])
        col = {"info": T["info"], "ok": T["accent"],
               "warn": T["warning"], "error": T["error"]}.get(level, T["dim"])
        rows.append(Text.assemble(
            Text(f"{datetime.fromtimestamp(ts).strftime('%H:%M:%S')} ", style=T["dim"]),
            Text(f"{sym} ", style=col),
            Text(msg[:56], style=T["text"])))
    # pipeline state changes as pseudo-events
    s = STATE.stats
    if s.get("post_wake"):
        rows.append(Text.assemble(Text(f"{SYM['active']} ", style=T["accent"]),
                                  Text(f"wake: {s.get('last_wake_persona', '?')}",
                                       style=T["text"])))
    if not rows:
        rows.append(Text("no recent events", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]ACTIVITY[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


def make_memory_panel():
    snap = STATE.sysmon.get("snapshot", {})
    mem = STATE.memory
    tpp = mem.get("turns_per_persona") or {}
    if isinstance(tpp, str):
        try:
            import ast
            tpp = ast.literal_eval(tpp)
        except Exception:
            tpp = {}
    rows = [
        kv("Turns", STATE.turns),
        kv("Avg lat", fmt_ms(STATE.lat_sum / STATE.turns * 1000) if STATE.turns else "N/A"),
        kv("Errors", STATE.errors, vstyle=T["error"] if STATE.errors else T["accent"]),
        kv("Uptime", f"{(time.time()-STATE.started)/60:.0f}m"),
    ]
    if mem:
        rows.append(Text("─" * 8, style=T["border"]))
        rows.append(kv("Mem msgs", mem.get("total_msgs", "N/A")))
        mp = "  ".join(f"{k[:4]} {v}" for k, v in tpp.items()) if tpp else "—"
        rows.append(kv("Persona", mp))
        rows.append(kv("Log", mem.get("log_entries", "N/A"), vstyle=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['system']}]SESSION[/]",
                 border_style=T["border"], box=box.ROUNDED, padding=(0, 1))


# ════════════════════════════════════════════════════════════
# §7 PERF STRIP — stage latency map + §17 token row
# ════════════════════════════════════════════════════════════

def make_perf_strip(width):
    """§7/§17 stage latency map: bars scaled to max + TOTAL + session avg."""
    la = STATE.live_asr
    items = [
        ("ASR first", la.get("first_partial_ms")),
        ("ASR final", la.get("finish_latency_ms")),
        ("Stream", la.get("stream_total_ms")),
        ("Turn", (CHAT["last_latency"] * 1000) if CHAT["last_latency"] else None),
    ]
    vals = [v for _, v in items if v]
    mx = max(vals) if vals else 1

    t = Text()
    t.append(" LATENCY ", style=f"bold {T['dim']}")
    for name, v in items:
        t.append(f"{name} ", style=T["dim"])
        if v is None:
            t.append("N/A", style=T["dim"])
        else:
            w = max(1, int(v / mx * 10))
            col = T["accent"] if v < 800 else (T["warning"] if v < 2000 else T["error"])
            t.append(BAR_FULL * w, style=col)
            t.append(f" {fmt_ms(v)}", style=f"bold {T['text']}")
        t.append("  ")
    # TOTAL (sum of known stages)
    if vals:
        t.append("│ TOTAL ", style=T["dim"])
        t.append(fmt_ms(sum(vals)), style=f"bold {T['accent']}")
        t.append("  ")
    # session averages (§60/§64)
    if STATE.turns:
        avg = STATE.lat_sum / STATE.turns
        t.append(f"│ turns {STATE.turns} avg {avg:.2f}s", style=T["dim"])
    hist = list(STATE.h_latency)[-12:]
    if hist:
        t.append("  ")
        t.append_text(sparkline(hist, 12))
    return t


# ════════════════════════════════════════════════════════════
# INPUT + §125 FOOTER (4–6 keys only)
# ════════════════════════════════════════════════════════════

def make_input():
    buf = CHAT["buffer"]
    t = Text()
    t.append(" ❯ " if UNICODE_OK else " > ", style=f"bold {T['accent']}")
    t.append(buf if buf else "type to talk · /help · /q mute · /theme jarvis",
             style=T["text"] if buf else T["dim"])
    if CHAT["status"]:
        t.append(f"   {CHAT['status']}", style=T["dim"])
    return t


def make_footer():
    t = Text()
    t.append(" Enter", style=f"bold {T['dim']}")
    t.append(" send  ", style=T["dim"])
    t.append("↑", style=f"bold {T['dim']}")
    t.append(" history  ", style=T["dim"])
    t.append("Tab", style=f"bold {T['dim']}")
    t.append(" complete  ", style=T["dim"])
    t.append("/q", style=f"bold {T['dim']}")
    t.append(" mute  ", style=T["dim"])
    t.append("/doctor", style=f"bold {T['dim']}")
    t.append(" check  ", style=T["dim"])
    t.append("Ctrl+C", style=f"bold {T['dim']}")
    t.append(" quit", style=T["dim"])
    # notification line (§95) right-aligned
    if NOTIFY:
        ts, level, msg = NOTIFY[-1]
        if time.time() - ts < 8:
            col = {"ok": T["accent"], "warn": T["warning"],
                   "error": T["error"]}.get(level, T["info"])
            t.append(f"    {msg[:40]}", style=col)
    return t


# ════════════════════════════════════════════════════════════
# §39 RESPONSIVE LAYOUT + §200 screen assembly
# ════════════════════════════════════════════════════════════

def build_dashboard(console):
    width, height = console.size
    mode = STATE.mode

    layout = Layout()
    if width < 100:
        # §40 COMPACT MODE — pipeline + ASR + input only
        layout.split_column(
            Layout(make_topbar(width), name="top", size=3),
            Layout(Panel(make_pipeline_strip(), border_style=T["border"],
                         box=box.SQUARE, padding=0), name="pipe", size=3),
            Layout(make_live_asr(), name="asr", size=8),
            Layout(make_response_panel(), name="resp"),
            Layout(make_input(), name="input", size=1),
            Layout(make_footer(), name="footer", size=1),
        )
        return layout

    layout.split_column(
        Layout(make_topbar(width), name="top", size=3),
        Layout(Panel(make_pipeline_strip(), border_style=T["border"],
                     box=box.SQUARE, padding=0), name="pipe", size=3),
        Layout(name="body"),
        Layout(make_perf_strip(width), name="perf", size=1),
        Layout(make_input(), name="input", size=1),
        Layout(make_footer(), name="footer", size=1),
    )

    # 3-column main (§200): SYSTEM | CURRENT INTERACTION | ACTIVITY
    if width >= 180:
        lr, cr, rr = 11, 14, 12   # expanded
    elif width >= 140:
        lr, cr, rr = 10, 14, 12   # wide
    else:
        lr, cr, rr = 10, 13, 11   # normal

    layout["body"].split_row(
        Layout(name="left", ratio=lr),
        Layout(name="center", ratio=cr),
        Layout(name="right", ratio=rr),
    )
    layout["left"].split_column(
        Layout(make_gpu_panel(), name="gpu"),
        Layout(make_latency_stats(), name="lat", size=7),
        Layout(make_services_panel(), name="svc", size=8),
        Layout(make_system_left(), name="sys", size=10),
        Layout(make_memory_panel(), name="sess", size=11),
    )
    layout["center"].split_column(
        Layout(make_live_asr(), name="asr", size=9),
        Layout(make_wake_panel(), name="wake", size=7),
        Layout(make_response_panel(), name="resp"),
    )
    layout["right"].split_column(
        Layout(make_tts_panel(), name="tts", size=8),
        Layout(make_activity_panel(), name="act"),
    )
    return layout


# ════════════════════════════════════════════════════════════
# INPUT THREAD (raw mode; v1 machinery + §44 slash commands)
# ════════════════════════════════════════════════════════════

HELP_TEXT = ("commands: /q mute · /persona moonlight|zero_two · /theme "
             + "|".join(THEMES) + " · /doctor · /restart <svc> · /export · "
             "/bugreport · /clear · /health · /help")


def run_doctor():
    """§100 /doctor — quick self-diagnostic across the pipeline."""
    checks = []
    legs = STATE.pipeline_ok()
    checks.append(("voice loop", legs["voice_loop"]))
    checks.append(("asr", legs["asr"]))
    checks.append(("llm", legs["llm"]))
    checks.append(("tts", legs["tts"]))
    # data freshness
    fresh = STATE.ts_stats and (time.time() - STATE.ts_stats) < 5
    checks.append(("live data", bool(fresh)))
    # mic capture flowing
    checks.append(("mic chunks", STATE.capture.get("running", False)))
    # VRAM headroom
    vp = (STATE.vram_used / STATE.vram_total * 100) if STATE.vram_total else None
    checks.append(("vram headroom", vp is not None and vp < 90))
    ok = sum(1 for _, v in checks if v)
    for name, v in checks:
        notify(f"{'✓' if v else '✕'} {name}", "ok" if v else "error")
    notify(f"doctor: {ok}/{len(checks)} checks passed",
           "ok" if ok == len(checks) else "warn")


def restart_service(unit):
    """§98 restart a systemd user service from the TUI."""
    valid = {"voice": "starlight-voice-loop", "asr": "starlight-asr",
             "llm": "starlight-llm", "tts": "moonlight-tts"}
    target = valid.get(unit, unit if unit.startswith("starlight") or
                       unit.startswith("moonlight") else None)
    if not target:
        notify(f"restart: unknown '{unit}' — try voice|asr|llm|tts", "warn")
        return
    notify(f"restarting {target}…", "info")

    def _w():
        r = _run(f"systemctl --user restart {target}", timeout=30)
        active = _run(f"systemctl --user is-active {target}") == "active"
        notify(f"{target}: {'restarted ✓' if active else 'FAILED'}",
               "ok" if active else "error")
    threading.Thread(target=_w, daemon=True).start()


def export_report():
    """§106 /export — dump full session state to a JSON report file."""
    report = {
        "ts": datetime.now().isoformat(),
        "mode": STATE.mode,
        "health": dict(zip(("level", "reasons"), STATE.health())),
        "theme": THEME_NAME,
        "session": {
            "turns": STATE.turns,
            "avg_latency_s": STATE.lat_sum / STATE.turns if STATE.turns else None,
            "wake_count": STATE.wake_count,
            "interrupts": STATE.interrupts,
            "errors": STATE.errors,
            "uptime_s": round(time.time() - STATE.started, 1),
        },
        "latency": {
            "turn_totals_ms": list(STATE.h_latency),
            "p50": percentile(list(STATE.h_latency), 50),
            "p95": percentile(list(STATE.h_latency), 95),
            "perf_endpoint": STATE.perf,
        },
        "system": {
            "gpu_util": STATE.gpu_util, "vram_used": STATE.vram_used,
            "vram_total": STATE.vram_total, "gpu_procs": STATE.gpu_procs,
            "sysmon": STATE.sysmon,
        },
        "voice": STATE.stats,
        "chat_log": list(CHAT["log"]),
        "events": [(ts, lvl, msg) for ts, lvl, msg in NOTIFY],
    }
    path = os.path.expanduser(
        f"~/.config/starlight/reports/tui_report_{datetime.now():%Y%m%d_%H%M%S}.json")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(report, f, indent=2, default=str)
        notify(f"exported → {os.path.basename(path)}", "ok")
    except Exception as e:
        notify(f"export failed: {e}", "error")
    return path


def bugreport():
    """§105 /bugreport — export + recent journal lines for filing issues."""
    path = export_report()
    logs = _run("journalctl --user -u starlight-voice-loop -n 30 --no-pager "
                "--no-hostname 2>/dev/null | tail -20", timeout=8)
    if logs:
        try:
            with open(path) as f:
                rep = json.load(f)
            rep["journal_voice_loop"] = logs.splitlines()
            with open(path, "w") as f:
                json.dump(rep, f, indent=2, default=str)
        except Exception:
            pass
    notify("bugreport ready (report + journal)", "ok")


def handle_command(text):
    """§44 slash commands. Returns True if handled."""
    parts = text[1:].strip().split(None, 1)
    cmd = parts[0].lower() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd in ("q", "mute", "unmute"):
        CHAT["speak"] = not CHAT["speak"]
        notify(f"mic {'unmuted' if CHAT['speak'] else 'muted'}", "ok")
        return True
    if cmd == "privacy":
        CHAT["privacy"] = not CHAT["privacy"]
        notify(f"privacy mode {'ON — transcripts masked' if CHAT['privacy'] else 'off'}",
               "ok" if CHAT["privacy"] else "info")
        return True
    if cmd == "persona" and arg in ("moonlight", "zero_two"):
        CHAT["persona"] = arg
        notify(f"persona → {arg}", "ok")
        return True
    if cmd == "theme":
        name = arg or "moonlight"
        if name in THEMES:
            global T, THEME_NAME
            THEME_NAME = name
            T = THEMES[name]
            os.makedirs(os.path.dirname(THEME_FILE), exist_ok=True)
            with open(THEME_FILE, "w") as f:
                f.write(name)
            notify(f"theme → {name}", "ok")
        else:
            notify(f"unknown theme '{name}' — try: {', '.join(THEMES)}", "warn")
        return True
    if cmd == "clear":
        CHAT["log"].clear()
        NOTIFY.clear()
        return True
    if cmd == "health":
        level, reasons = STATE.health()
        notify(f"health: {level} {'; '.join(reasons)[:60]}",
               "ok" if level == "NOMINAL" else "warn")
        return True
    if cmd == "doctor":
        run_doctor()
        return True
    if cmd == "restart":
        restart_service(arg)
        return True
    if cmd == "export":
        export_report()
        return True
    if cmd == "bugreport":
        bugreport()
        return True
    if cmd in ("h", "help"):
        notify(HELP_TEXT[:90], "info")
        return True
    notify(f"unknown command /{cmd} — /help", "warn")
    return True


def _drain_escape(fd):
    """Consume a full escape sequence (arrows/mouse/fn) so it never leaks
    garbage into the input buffer. (kept from v1)"""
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
        if len(seq) >= 3 and seq[1] == "[" and seq[2] == "M" and len(seq) == 6:
            break
    return "".join(seq)


def _input_thread():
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
                seq = _drain_escape(fd)
                # §46 up/down arrows → history recall
                if seq == "\x1b[A":  # up
                    if CHAT["history"]:
                        idx = CHAT["hist_idx"]
                        if idx is None:
                            idx = len(CHAT["history"]) - 1
                        elif idx > 0:
                            idx -= 1
                        CHAT["hist_idx"] = idx
                        CHAT["buffer"] = list(CHAT["history"])[idx]
                elif seq == "\x1b[B":  # down
                    if CHAT["hist_idx"] is not None:
                        idx = CHAT["hist_idx"] + 1
                        if idx >= len(CHAT["history"]):
                            CHAT["hist_idx"] = None
                            CHAT["buffer"] = ""
                        else:
                            CHAT["hist_idx"] = idx
                            CHAT["buffer"] = list(CHAT["history"])[idx]
                continue
            if ch == "\t":
                # §45 tab completion for slash commands
                buf = CHAT["buffer"]
                if buf.startswith("/"):
                    cmds = ["/q", "/privacy", "/persona", "/theme", "/doctor",
                            "/restart", "/export", "/bugreport", "/clear",
                            "/health", "/help"]
                    matches = [c for c in cmds if c.startswith(buf)]
                    if len(matches) == 1:
                        CHAT["buffer"] = matches[0] + " "
                    elif matches:
                        notify("  ".join(matches), "info")
                continue
            if ch in ("\r", "\n"):
                text = CHAT["buffer"].strip()
                CHAT["buffer"] = ""
                if not text:
                    continue
                save_history_entry(text)
                if text.startswith("/"):
                    handle_command(text)
                else:
                    send_chat(text)
                continue
            if ch == "\x7f" or ch == "\x08":  # backspace
                CHAT["buffer"] = CHAT["buffer"][:-1]
                continue
            if ch == "\x03":  # Ctrl+C
                raise KeyboardInterrupt
            if ch == "\x15":  # Ctrl+U clear line
                CHAT["buffer"] = ""
                continue
            if ch.isprintable():
                CHAT["buffer"] += ch
    except KeyboardInterrupt:
        raise
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


# ════════════════════════════════════════════════════════════
# POLLING THREADS (§73 tiered rates) + MAIN
# ════════════════════════════════════════════════════════════

def _poll_fast_loop():
    while True:
        STATE.poll_fast()
        time.sleep(0.15)


def _poll_slow_loop():
    while True:
        STATE.poll_slow()
        time.sleep(2.0)


def render_once(console):
    """Headless/test render of one frame (returns the captured text)."""
    STATE.poll_fast()
    STATE.poll_slow()
    with console.capture() as cap:
        console.print(build_dashboard(console))
    return cap.get()


def main():
    console = Console()
    console.clear()

    if not STATE.svc_active("starlight-voice-loop"):
        console.print(f"\n  [bold {T['error']}]⚠ Voice loop is not running![/]")
        console.print(f"  [{T['dim']}]Start it: [white]starlight voice start[/]\n")
        time.sleep(1.5)

    console.print(f"  [{T['primary']}]★ Starlight Voice TUI v2 — theme '{THEME_NAME}'[/]")
    console.print(f"  [{T['dim']}]type to talk · /help · /theme jarvis|ultron|amber|mono · Ctrl+C exit[/]")
    time.sleep(0.8)

    threading.Thread(target=_poll_fast_loop, daemon=True).start()
    threading.Thread(target=_poll_slow_loop, daemon=True).start()

    interactive = sys.stdin.isatty()
    if interactive:
        threading.Thread(target=_input_thread, daemon=True).start()

    from rich.live import Live
    try:
        with Live(build_dashboard(console), console=console,
                  refresh_per_second=7, screen=True) as live:
            while True:
                time.sleep(0.15)
                live.update(build_dashboard(console))
    except KeyboardInterrupt:
        console.print(f"\n  [{T['primary']}]★ Dashboard closed. Voice loop still running.[/]")


if __name__ == "__main__":
    main()
