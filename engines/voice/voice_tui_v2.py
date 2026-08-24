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


def _high_contrast(theme):
    """§197 — brighter text/borders, stronger status legibility without color."""
    hc = dict(theme)
    hc["text"] = "#FFFFFF"
    hc["dim"] = "#9CA3AF"          # lift dim so metadata stays readable
    hc["border"] = "#6B7280"       # visible borders
    hc["border_active"] = "#FFFFFF"
    hc["warning"] = "#FDE047"
    hc["error"] = "#FF6B6B"
    return hc

# §51 saved layouts — persisted like the theme
LAYOUT_FILE = os.path.expanduser("~/.config/starlight/tui_layout")
LAYOUTS = ("default", "voice", "debug", "performance", "minimal", "auto")


def load_layout_name():
    try:
        with open(LAYOUT_FILE) as f:
            name = f.read().strip()
        if name in LAYOUTS:
            return name
    except Exception:
        pass
    return "default"


def save_layout_name(name):
    try:
        os.makedirs(os.path.dirname(LAYOUT_FILE), exist_ok=True)
        with open(LAYOUT_FILE, "w") as f:
            f.write(name)
    except Exception:
        pass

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
# §77/§151 TERMINAL CAPABILITY DETECTION
# ════════════════════════════════════════════════════════════

def _detect_caps():
    """Probe terminal capabilities once at startup (§77)."""
    term = os.environ.get("TERM", "")
    colorterm = os.environ.get("COLORTERM", "")
    caps = {
        "term": term or "unknown",
        "truecolor": colorterm in ("truecolor", "24bit") or "24bit" in term,
        "unicode": UNICODE_OK,
        "mouse": False,       # set True if we enable mouse input later
        "sync_output": False, # synchronized-update support (best-effort)
        "alt_screen": True,   # Rich Live uses the alternate screen
    }
    # terminals known to support synchronized output (BSU/ESU)
    if any(k in term for k in ("kitty", "wezterm", "foot")) or \
       os.environ.get("TERM_PROGRAM") in ("WezTerm", "iTerm.app"):
        caps["sync_output"] = True
    return caps


CAPS = _detect_caps()

# §195–§199 UI accessibility settings (persisted)
UI_FILE = os.path.expanduser("~/.config/starlight/tui_ui.json")


def _load_ui():
    try:
        with open(UI_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


_ui = _load_ui()
UI = {
    "high_contrast": bool(_ui.get("high_contrast", False)),   # §197
    "reduced_motion": bool(_ui.get("reduced_motion", False)),  # §196
    "density": _ui.get("density", "normal"),                   # §199 compact|normal|spacious
    "mouse": bool(_ui.get("mouse", True)),                     # §48 mouse support
    # §128 resolution auto-profile — layout remembered per size bucket
    "auto_profile": bool(_ui.get("auto_profile", True)),
    "size_profiles": dict(_ui.get("size_profiles", {})),
    # §175 log level control — activity panel event filter
    "log_level": _ui.get("log_level", "info"),   # error|warn|info|debug
    # §33 event category filter — keys 1..8: all/info/warn/error/audio/llm/tts/system
    "event_filter": _ui.get("event_filter", "all"),
    # §198 safe terminal mode — ASCII borders/symbols, no mouse/sync
    "safe_mode": bool(_ui.get("safe_mode", False)),
    # §127 profile system — named bundles of layout/density/theme
    "profile": _ui.get("profile", "default"),
    # §187 chat retention — live|session|persistent
    "chat_retention": _ui.get("chat_retention", "session"),
    # §195 animation level — off|subtle|full
    "animation": _ui.get("animation", "subtle"),
    # §55 borderless mode — minimal chrome, no panel boxes
    "borderless": bool(_ui.get("borderless", False)),
}

# §127 profile system — each profile bundles layout + density + theme
PROFILES = {
    "default":     {"layout": "default",     "density": "normal",   "theme": None},
    "laptop":      {"layout": "minimal",     "density": "compact",  "theme": None},
    "performance": {"layout": "performance", "density": "compact",  "theme": None},
    "debugging":   {"layout": "debug",       "density": "normal",   "theme": None},
    "voice":       {"layout": "voice",       "density": "normal",   "theme": None},
    "minimal":     {"layout": "minimal",     "density": "spacious", "theme": "mono"},
}


def size_bucket(width):
    """§39/§128 breakpoint buckets."""
    if width < 100:
        return "compact"
    if width < 140:
        return "normal"
    if width < 180:
        return "wide"
    return "expanded"

# apply §197 high-contrast now that UI settings are known
if UI["high_contrast"]:
    T = _high_contrast(T)


def save_ui():
    try:
        os.makedirs(os.path.dirname(UI_FILE), exist_ok=True)
        with open(UI_FILE, "w") as f:
            json.dump(UI, f, indent=1)
    except Exception:
        pass


def panel_pad():
    """§199 density → panel padding tuple."""
    return {"compact": (0, 0), "normal": (0, 1), "spacious": (0, 2)}.get(
        UI["density"], (0, 1))


def pbox():
    """§55 borderless mode — minimal chrome (SIMPLE_HEAD) vs ROUNDED boxes."""
    return box.SIMPLE_HEAD if UI.get("borderless") else box.ROUNDED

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
        self.heartbeat = {}      # §144/§145 last-seen per service leg
        self.ts_gpu = 0.0
        # voice (fast)
        self.stats = {}
        # system (slow)
        self.sysmon = {}
        self.memory = {}          # §19 /memory endpoint
        self.last_result = {}     # §16 /last_result (streaming response source)
        self.thinking = {}        # /thinking — live LLM reasoning buffer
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
        self.h_tts = deque(maxlen=HIST)   # §13 TTS speaking activity history
        self.h_turns = deque(maxlen=HIST)  # §20 conversation activity timeline
        self._turns_prev = 0
        self.h_latency = deque(maxlen=HIST)  # total turn latency
        self.h_cpu = deque(maxlen=HIST)
        self.h_net = deque(maxlen=HIST)      # net kB/s
        self.h_disk_r = deque(maxlen=HIST)   # §30 disk read kB/s
        self.h_disk_w = deque(maxlen=HIST)   # §30 disk write kB/s
        self._disk_prev = None               # (sectors_read, sectors_written, t)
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

    def sample_disk(self):
        """§30 disk I/O — read/write kB/s from /proc/diskstats delta."""
        try:
            rd = wr = 0
            with open("/proc/diskstats") as f:
                for line in f:
                    cols = line.split()
                    if len(cols) < 14:
                        continue
                    name = cols[2]
                    # whole physical disks only (skip partitions/loop/ram)
                    if name.startswith(("loop", "ram", "zram")):
                        continue
                    if name[-1].isdigit() and not name.startswith(("nvme", "mmcblk")):
                        continue  # sda1 etc.
                    if name.startswith("nvme") and "p" in name[4:]:
                        continue  # nvme0n1p1
                    rd += int(cols[5])
                    wr += int(cols[9])
            now = time.time()
            if self._disk_prev:
                prd, pwr, pts = self._disk_prev
                dt = now - pts
                if dt > 0:
                    self.h_disk_r.append(max(0.0, (rd - prd) * 512 / dt / 1024.0))
                    self.h_disk_w.append(max(0.0, (wr - pwr) * 512 / dt / 1024.0))
            self._disk_prev = (rd, wr, now)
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
            # §13 TTS speaking activity — 1 while playing, decays to 0
            playing = bool(self.barge.get("is_playing"))
            self.h_tts.append(1.0 if playing else 0.0)
            # §20 conversation activity — turns completed since last poll
            delta = self.turns - self._turns_prev
            self.h_turns.append(float(max(0, delta)))
            self._turns_prev = self.turns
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
        # Live thinking buffer — only poll while a turn is generating
        if self.stats.get("state") in ("thinking", "responding") or CHAT["busy"]:
            th = _curl_json("http://127.0.0.1:8760/thinking", timeout=1)
            if th:
                self.thinking = th

    def poll_slow(self):
        """/sysmon + nvidia-smi + services (~0.5Hz)."""
        self.sample_cpu()
        self.sample_net()
        self.sample_disk()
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
        """Which core legs are up, for health + pipeline strip.

        §144/§145 — also records a heartbeat timestamp per leg so the UI can
        show last-seen age and detect 'not responding' before a hard crash.
        """
        mode = self.mode
        llm_up = (self.svc_active("starlight-llm") if mode == "local"
                  else _curl_json("http://127.0.0.1:20128/v1/models", timeout=1) is not None
                  if mode == "omni" else True)
        legs = {
            "voice_loop": self.svc_active("starlight-voice-loop"),
            "asr": self.svc_active("starlight-asr"),
            "tts": self.svc_active("moonlight-tts"),
            "llm": llm_up,
        }
        now = time.time()
        for k, up in legs.items():
            if up:
                self.heartbeat[k] = now
        return legs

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
    # Phase 2: §43 command palette + §36/§37 focus mode
    "palette_open": False,
    "palette_query": "",
    "palette_sel": 0,
    "palette_scroll": 0,            # §new scroll window top index
    "palette_recents": deque(maxlen=8),   # §new last-run labels, pinned
    "panel_sel": 0,                 # Tab-cycled panel selection index
    "focus": None,                  # focused panel name (None = dashboard)
    # §107 command safety — pending destructive-action confirmation
    "confirm": None,                # (original_text, prompt) awaiting y/n
    "confirmed": None,              # one-shot bypass for confirmed command
    # §167 safe exit — Ctrl+C twice within 3s to quit
    "last_ctrl_c": 0.0,
    # §106 command mode vs chat mode — Ctrl+Space toggles
    "cmd_mode": False,
    # §94/§45 unified search overlay (Ctrl+F chat/logs, Ctrl+R history)
    "search_open": False,
    "search_mode": "all",           # "all" | "history"
    "search_query": "",
    "search_sel": 0,
    # §155 macro recording — /macro <name> records, /macro stop ends
    "macro_rec": None,              # name currently being recorded
    "macro_buf": [],                # commands captured this recording
    # §168 session lock — Ctrl+L locks input, services keep running
    "locked": False,
    # Phase 3: §51 saved layouts + §35/§148 debug overlay + §102 turn inspector
    "layout": load_layout_name(),
    "debug_overlay": False,
    "turn_sel": -1,                 # selected turn index for inspector (-1 = latest)
    # Phase 4: §188 F11 snapshot + §105 /record + §104 /replay + §190 regression
    "recording": False,             # /record metrics active
    "record_path": None,
    "record_n": 0,
    "baseline": None,               # §190 baseline stage latencies (dict)
    "regressions": deque(maxlen=8), # recent regression alerts
    # Phase 5: §38 panel collapsing + §157 quick action bar
    "col_left": False,              # left column collapsed
    "col_right": False,             # right column collapsed
    "action_bar": False,            # §157 quick action bar visible
    "scroll": {},                   # §48 per-panel wheel scroll offsets
}

# §148/§149 render diagnostics (F12 overlay)
DEBUG = {
    "frames": 0,
    "render_ms": deque(maxlen=60),
    "fps_t0": time.time(),
    "fps": 0.0,
    "last_frame_ms": 0.0,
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


# §155 macros + §156 favorites — persisted together
MACRO_FILE = os.path.expanduser("~/.config/starlight/tui_macros.json")
MACROS = {}      # name → [command, ...]
FAVORITES = []   # pinned command strings


def load_macros():
    global MACROS, FAVORITES
    try:
        with open(MACRO_FILE) as f:
            data = json.load(f)
        MACROS = data.get("macros", {})
        FAVORITES = data.get("favorites", [])
    except Exception:
        pass


def save_macros():
    try:
        os.makedirs(os.path.dirname(MACRO_FILE), exist_ok=True)
        with open(MACRO_FILE, "w") as f:
            json.dump({"macros": MACROS, "favorites": FAVORITES}, f, indent=1)
    except Exception:
        pass


load_macros()


# §191 config validation — check persisted TUI config files at startup
CONFIG_STATUS = []  # [(name, ok, detail)]


def validate_config():
    global CONFIG_STATUS
    CONFIG_STATUS = []
    checks = [
        ("theme", THEME_FILE, lambda v: v in THEMES, f"one of {len(THEMES)} themes"),
        ("layout", os.path.expanduser("~/.config/starlight/tui_layout"),
         lambda v: v in LAYOUTS, f"one of {len(LAYOUTS)} layouts"),
        ("ui", os.path.expanduser("~/.config/starlight/tui_ui.json"),
         lambda v: isinstance(v, dict), "JSON object"),
        ("macros", MACRO_FILE, lambda v: isinstance(v, dict), "JSON object"),
    ]
    for name, path, valid, hint in checks:
        if not os.path.exists(path):
            CONFIG_STATUS.append((name, True, "default (no file)"))
            continue
        try:
            with open(path) as f:
                raw = f.read().strip()
            val = json.loads(raw) if path.endswith(".json") else raw
            if valid(val):
                CONFIG_STATUS.append((name, True, "valid"))
            else:
                CONFIG_STATUS.append((name, False, f"invalid — expected {hint}"))
        except Exception as e:
            CONFIG_STATUS.append((name, False, f"parse error: {str(e)[:30]}"))
    return CONFIG_STATUS


validate_config()


load_history()

NOTIFY = deque(maxlen=8)  # §95 bottom notifications
EVENT_LOG = deque(maxlen=1000)     # §34/§139 full log stream, 1000 live events
TOAST_HISTORY = deque(maxlen=200)  # §96 full toast history for F9
_ALERT_COUNT = {}  # §142 msg → [count, first_ts, last_ts] for suppression


def notify(msg, level="info"):
    now = time.time()
    # §142 alert suppression — identical repeat within 60s folds into ×N
    if (NOTIFY and NOTIFY[-1][1] == level and NOTIFY[-1][2] == msg
            and now - _ALERT_COUNT.get(msg, [0, 0, now])[2] < 60):
        meta = _ALERT_COUNT.get(msg)
        if meta:
            meta[0] += 1
            meta[2] = now
        else:
            _ALERT_COUNT[msg] = [2, NOTIFY[-1][0], now]
        return
    _ALERT_COUNT.pop(msg, None)
    NOTIFY.append((now, level, msg))
    TOAST_HISTORY.append((now, level, msg))
    EVENT_LOG.append((now, level, msg))   # §34/§139 full log stream (1000)


# §34 log stream state — follow/pause + search over the full event log
LOG_FOLLOW = True
LOG_QUERY = ""
LOG_SCROLL = 0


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
    if CHAT.get("recording"):
        r1.append(f"● REC {CHAT.get('record_n', 0)} ", style=f"bold {T['error']}")
    # §108 background task counter — running tasks visible in the top bar
    try:
        n_running = sum(1 for t in TASKS if t["status"] == "RUNNING")
        if n_running:
            r1.append(f"TASKS {n_running} ", style=f"bold {T['info']}")
    except NameError:
        pass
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


def _pulse():
    """§195 animation level — time-based pulse char for the active stage.

    off → static ●, subtle → static SYM['active'], full → rotating pulse.
    """
    lvl = UI.get("animation", "subtle")
    if lvl == "off":
        return "●"
    if lvl == "full":
        frames = ["◐", "◓", "◑", "◒"]
        return frames[int(time.time() * 4) % len(frames)]
    return SYM["active"]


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
            t.append(_pulse(), style=T["border_active"])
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
                 border_style=T["border"], box=pbox(), padding=panel_pad())


def make_vram_panel():
    """§90 VRAM reservation — FREE/RESERVED/IN USE + SAFE TO LOAD verdict."""
    tot = STATE.vram_total or 0
    used = STATE.vram_used or 0
    free = max(0, tot - used)
    # rough reservation estimate: OS/driver overhead ~300MB + safety margin 512MB
    reserved = 812
    safe_free = max(0, free - reserved)
    rows = [
        kv("Total", fmt_mb(tot) if tot else "N/A"),
        kv("In use", fmt_mb(used), vstyle=_pct_color(used / tot * 100 if tot else 0)),
        kv("Reserved", f"~{fmt_mb(reserved)} (driver+margin)", vstyle=T["dim"]),
        kv("Free", fmt_mb(free), vstyle=T["accent"] if free else T["error"]),
        kv("Safe to load", fmt_mb(safe_free),
           vstyle=T["accent"] if safe_free > 512 else T["warning"]),
    ]
    rows.append(Text("─" * 8, style=T["border"]))
    if not tot:
        rows.append(Text(" N/A — GPU not readable", style=T["dim"]))
    elif safe_free > 2048:
        rows.append(Text(f" {SYM['complete']} SAFE TO LOAD — plenty of headroom",
                         style=f"bold {T['accent']}"))
    elif safe_free > 512:
        rows.append(Text(f" ▲ LOW HEADROOM — {fmt_mb(safe_free)} usable",
                         style=f"bold {T['warning']}"))
    else:
        rows.append(Text(f" {SYM['error']} NOT SAFE — load would OOM",
                         style=f"bold {T['error']}"))
    # per-process consumers (§26 detail)
    if STATE.gpu_procs:
        rows.append(Text("─" * 8, style=T["border"]))
        for name, mb in STATE.gpu_procs[:5]:
            rows.append(Text.assemble(
                Text(f" {name[:16]:<16}", style=T["dim"]),
                Text(f"{fmt_mb(mb)}", style=T["text"])))
    return Panel(Group(*rows), title=f"[bold {T['system']}]VRAM[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_services_panel():
    legs = STATE.pipeline_ok()
    rows = []
    items = [
        ("Voice Loop", legs["voice_loop"], "starlight-voice-loop", "voice_loop"),
        ("ASR", legs["asr"], "starlight-asr", "asr"),
        ("LLM", legs["llm"], "starlight-llm", "llm"),
        ("TTS", legs["tts"], "moonlight-tts", "tts"),
    ]
    now = time.time()
    for name, ok, unit, key in items:
        # §144/§145 heartbeat — ♥ + last-seen age; stale > 15s flagged
        beat = STATE.heartbeat.get(key)
        if ok and beat:
            age = now - beat
            hb = Text(f" ♥ {fmt_age(beat)}",
                      style=T["accent"] if age < 15 else T["warning"])
        elif ok:
            hb = Text(" ♥", style=T["accent"])
        else:
            hb = Text(" ▲ not responding", style=T["error"]) if beat else Text("", style=T["dim"])
        rows.append(Text.assemble(
            Text(f"{SYM['running'] if ok else SYM['error']} ",
                 style=T["accent"] if ok else T["error"]),
            Text(f"{name:<11}", style=T["text"] if ok else T["error"]),
            Text("RUNNING" if ok else "DOWN",
                 style=T["dim"] if ok else f"bold {T['error']}"),
            hb))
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
                 border_style=T["border"], box=pbox(), padding=panel_pad())


def make_ports_panel():
    """§173 port inspector — every Starlight port, listener state + owner."""
    ports = [
        (8760, "voice loop HTTP"),
        (8765, "ASR websocket"),
        (8766, "ASR admin"),
        (9880, "TTS GPT-SoVITS"),
        (8081, "local LLM"),
        (20128, "OmniRouter"),
    ]
    # parse ss once for listeners
    listeners = {}
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True,
                             text=True, timeout=3).stdout
        for ln in out.splitlines()[1:]:
            parts = ln.split()
            if len(parts) < 4:
                continue
            local = parts[3]
            port = local.rsplit(":", 1)[-1]
            proc = ""
            for p in parts:
                if p.startswith("users:"):
                    proc = p.split('"')[1] if '"' in p else ""
                    break
            listeners[port] = proc
    except Exception:
        pass
    rows = []
    for port, desc in ports:
        proc = listeners.get(str(port))
        up = proc is not None
        rows.append(Text.assemble(
            Text(f" {SYM['running'] if up else SYM['idle']} ",
                 style=T["accent"] if up else T["dim"]),
            Text(f"{port:<6}", style=f"bold {T['text']}" if up else T["dim"]),
            Text(f"{desc:<18}", style=T["primary"] if up else T["dim"]),
            Text(proc or "—", style=T["dim"])))
    rows.append(Text(""))
    rows.append(Text(" listener state via ss · Enter a port in /audio for devices",
                     style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['system']}]PORTS[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_agents_panel():
    """§21 agent panel — live agent processes with status + CPU."""
    # (label, pgrep pattern)
    agents = [
        ("Hermes", "hermes_cli.main"),
        ("Moonlight TTS", "mcp_server.py"),
        ("llama-server", "llama-server"),
        ("pi-telegram", "pi-telegram"),
    ]
    rows = []
    for label, pat in agents:
        try:
            r = subprocess.run(["pgrep", "-f", pat], capture_output=True,
                               text=True, timeout=3)
            pids = [p for p in r.stdout.split() if p]
        except Exception:
            pids = []
        if pids:
            # CPU% of the first matching pid
            cpu = ""
            try:
                c = subprocess.run(["ps", "-o", "pcpu=", "-p", pids[0]],
                                   capture_output=True, text=True, timeout=3)
                cpu = f"{float(c.stdout.strip()):.0f}%"
            except Exception:
                pass
            rows.append(Text.assemble(
                Text(f"{SYM['running']} ", style=T["accent"]),
                Text(f"{label:<16}", style=T["text"]),
                Text("LIVE", style=f"bold {T['accent']}"),
                Text(f"  {cpu}" if cpu else "", style=T["dim"]),
                Text(f"  pid {pids[0]}", style=T["dim"])))
        else:
            rows.append(Text.assemble(
                Text(f"{SYM['idle']} ", style=T["dim"]),
                Text(f"{label:<16}", style=T["dim"]),
                Text("offline", style=T["dim"])))
    rows.append(Text(""))
    rows.append(Text(" agent processes detected via pgrep", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]AGENTS[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_connections_panel():
    """§174 connection counters — active connections per Starlight port."""
    ports = {8760: "voice loop", 8765: "ASR", 8766: "ASR admin",
             9880: "TTS", 8081: "local LLM", 20128: "OmniRouter"}
    counts = {p: 0 for p in ports}
    try:
        out = subprocess.run(["ss", "-tn"], capture_output=True,
                             text=True, timeout=3).stdout
        for ln in out.splitlines()[1:]:
            parts = ln.split()
            if len(parts) < 5:
                continue
            local = parts[3]
            port = local.rsplit(":", 1)[-1]
            try:
                p = int(port)
            except ValueError:
                continue
            if p in counts:
                counts[p] += 1
    except Exception:
        pass
    rows = []
    total = 0
    for p, label in ports.items():
        n = counts[p]
        total += n
        rows.append(Text.assemble(
            Text(f"{p:<6}", style=T["text"] if n else T["dim"]),
            Text(f"{label:<14}", style=T["primary"] if n else T["dim"]),
            Text(f"{n} conn", style=T["accent"] if n else T["dim"])))
    rows.append(Text(""))
    rows.append(Text(f" {total} active connections", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['system']}]CONNECTIONS[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_model_panel():
    """§87 model information — LLM backend/model/context from env + live probe."""
    import urllib.request
    model = os.environ.get("MOONLIGHT_LLM_MODEL", "Fastest")
    mode = STATE.mode
    rows = [
        kv("Model", model),
        kv("Mode", mode),
        kv("Backend", "OmniRouter" if mode == "omni" else
           ("llama.cpp" if mode == "local" else "hybrid")),
    ]
    # probe OmniRouter for the live model list
    if mode == "omni":
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:20128/v1/models", timeout=1) as r:
                data = json.loads(r.read())
            ids = [m.get("id", "?") for m in data.get("data", [])][:6]
            rows.append(kv("Available", f"{len(ids)} models"))
            for mid in ids:
                rows.append(Text(f"   {mid[:34]}", style=T["dim"]))
        except Exception:
            rows.append(kv("Available", "N/A (router down)"))
    # token/latency stats from the last turn if present
    turns = STATE.perf.get("turns") or []
    if turns:
        last = turns[-1]
        sm = last.get("stage_ms") or {}
        if sm.get("llm_ttft_ms"):
            rows.append(kv("TTFT", fmt_ms(sm["llm_ttft_ms"])))
    rows.append(Text(""))
    rows.append(Text(" advanced settings via /model when router is up", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]MODEL[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_profile_health_panel():
    """§164 profile health — readiness check of the active profile + stack."""
    prof = PROFILES.get(UI["profile"], PROFILES["default"])
    rows = [kv("Profile", UI["profile"]),
            kv("Layout", prof.get("layout", "default")),
            kv("Density", prof.get("density", "normal")),
            kv("Theme", prof.get("theme") or THEME_NAME)]
    rows.append(Text("─" * 8, style=T["border"]))
    legs = STATE.pipeline_ok()
    checks = [
        ("Voice Loop", legs["voice_loop"]),
        ("ASR", legs["asr"]),
        ("LLM", legs["llm"]),
        ("TTS", legs["tts"]),
        ("Mic capture", STATE.capture.get("running", False)),
    ]
    ok_n = 0
    for name, ok in checks:
        ok_n += 1 if ok else 0
        rows.append(Text.assemble(
            Text(f"{SYM['complete'] if ok else SYM['error']} ",
                 style=T["accent"] if ok else T["error"]),
            Text(f"{name:<14}", style=T["text"] if ok else T["error"]),
            Text("ready" if ok else "not ready",
                 style=T["dim"] if ok else f"bold {T['error']}")))
    rows.append(Text("─" * 8, style=T["border"]))
    if ok_n == len(checks):
        rows.append(Text(f" {SYM['complete']} FULLY READY", style=f"bold {T['accent']}"))
    elif ok_n == 0:
        rows.append(Text(f" {SYM['error']} OFFLINE — run 'starlight on'",
                         style=f"bold {T['error']}"))
    else:
        rows.append(Text(f" ▲ PARTIAL — {ok_n}/{len(checks)} ready",
                         style=f"bold {T['warning']}"))
    return Panel(Group(*rows), title=f"[bold {T['info']}]READINESS[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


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
        # §30 disk I/O — read/write rates + sparklines
        Text.assemble(Text("DISK R   ", style=T["dim"]),
                      Text(f"{STATE.h_disk_r[-1]:.0f}kB/s" if STATE.h_disk_r else "N/A",
                           style=T["text"]),
                      Text("  "), sparkline(STATE.h_disk_r, 10)),
        Text.assemble(Text("DISK W   ", style=T["dim"]),
                      Text(f"{STATE.h_disk_w[-1]:.0f}kB/s" if STATE.h_disk_w else "N/A",
                           style=T["text"]),
                      Text("  "), sparkline(STATE.h_disk_w, 10)),
        kv("Load", f"{snap.get('load', 'N/A')}"),
        kv("Swap", fmt_pct(snap.get("swap_pct")),
           vstyle=_pct_color(snap.get("swap_pct") or 0)),
        kv("Disk", f"{snap.get('disk_free_gb', 'N/A')}G free",
           vstyle=_pct_color(snap.get("disk_pct") or 0, warn=80, crit=92)),
    ]
    return Panel(Group(*rows), title=f"[bold {T['system']}]SYSTEM[/]",
                 border_style=T["border"], box=pbox(), padding=panel_pad())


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
                 border_style=T["border"], box=pbox(), padding=panel_pad())


# ════════════════════════════════════════════════════════════
# CENTER COLUMN — CURRENT INTERACTION (§8/§10/§11/§16)
# ════════════════════════════════════════════════════════════

def make_live_asr():
    """§8: STATE / AUDIO / PARTIAL / FINAL — the star of the show.

    §160 voice activity state (SILENCE/LISTENING/SPEECH/PROCESSING/SPEAKING)
    and §161 end-of-speech indicator derived from VAD + RMS.
    """
    la = STATE.live_asr
    vad = STATE.vad
    active = la.get("active", False)
    cap = STATE.capture
    rms = cap.get("rms", 0) or 0
    silence = vad.get("silence_duration", 0) or 0

    # §160 derive a single voice-activity state
    if STATE.barge.get("is_playing"):
        va_state, va_col = "SPEAKING", T["primary"]
    elif CHAT["busy"]:
        va_state, va_col = "PROCESSING", T["warning"]
    elif active and rms > 0.02:
        va_state, va_col = "SPEECH", T["accent"]
    elif active:
        va_state, va_col = "LISTENING", T["info"]
    else:
        va_state, va_col = "SILENCE", T["dim"]

    rows = []
    st = Text()
    st.append(f"{SYM['running'] if active else SYM['idle']} ", style=va_col)
    st.append(va_state, style=f"bold {va_col}")
    st.append(f"   silence {silence:.1f}s", style=T["dim"])
    if la.get("first_partial_ms") is not None:
        st.append(f"   first {fmt_ms(la['first_partial_ms'])}", style=T["dim"])
    if la.get("finish_latency_ms") is not None:
        st.append(f"   final {fmt_ms(la['finish_latency_ms'])}", style=T["dim"])
    rows.append(st)

    # §161 end-of-speech indicator — energy bar that drains into silence
    energy = min(1.0, rms * 20)
    if silence > 0.3 and not active:
        energy = max(0.0, energy - min(1.0, silence / 2.0))
    filled = int(energy * 12)
    rows.append(Text.assemble(
        Text("SPEECH ", style=T["dim"]),
        Text("█" * filled + "░" * (12 - filled),
             style=va_col if filled else T["dim"])))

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
                 box=pbox(), padding=panel_pad())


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
                 border_style=T["border"], box=pbox(), padding=panel_pad())


def make_response_panel():
    """§16 streaming response + §15 chat viewport + last voice turn."""
    rows = []
    # last few chat messages, newest at bottom; §48 wheel scrolls back
    log = list(CHAT["log"])
    off = min(CHAT["scroll"].get("resp", 0), max(0, len(log) - 1))
    if off:
        msgs = log[-(5 + off):-off]
    else:
        msgs = log[-5:]
    if off:
        rows.append(Text(f"↑ scrolled back {off} (wheel ↓ to return)",
                         style=T["dim"]))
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
                 border_style=T["border"], box=pbox(), padding=panel_pad())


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
        # §13 TTS audio visualizer — subtle speaking-activity sparkline
        Text.assemble(Text("Speaking ", style=T["dim"]),
                      sparkline(STATE.h_tts, 20) if any(STATE.h_tts)
                      else Text("▁" * 20, style=T["dim"])),
    ]
    return Panel(Group(*rows), title=f"[bold {T['primary']}]TTS[/]",
                 border_style=T["border"], box=pbox(), padding=panel_pad())


def make_activity_panel():
    """§31 event bus + §62 sysmon alerts with severity symbols (§32).

    §175 log level control — events below the configured level are hidden.
    §33 event category filter — only the chosen category is shown.
    """
    _LVL_RANK = {"error": 3, "warn": 2, "info": 1, "debug": 0}
    min_rank = _LVL_RANK.get(UI.get("log_level", "info"), 1)
    cat = UI.get("event_filter", "all")

    def _cat_of(msg):
        m = msg.lower()
        # service ops first — "restart asr" etc. are system events
        if any(k in m for k in ("svc", "service", "restart", "reload", "unit")):
            return "system"
        if any(k in m for k in ("asr", "transcri", "wake", "mic", "capture")):
            return "audio"
        if any(k in m for k in ("llm", "router", "model", "token", "omni")):
            return "llm"
        if any(k in m for k in ("tts", "speak", "qiqi")):
            return "tts"
        return "info"

    rows = []
    # sysmon alerts (crash predictions etc.) — most recent first
    for a in STATE.sysmon.get("alerts", [])[-2:]:
        lvl = a.get("level", "info")
        if _LVL_RANK.get(lvl if lvl != "critical" else "error", 1) < min_rank:
            continue
        acat = a.get("category") or _cat_of(a.get("message", ""))
        if cat != "all" and acat != cat:
            continue
        sym = {"warn": SYM["warning"], "critical": SYM["error"]}.get(lvl, SYM["idle"])
        col = {"warn": T["warning"], "critical": T["error"]}.get(lvl, T["info"])
        rows.append(Text.assemble(
            Text(f"{sym} ", style=col),
            Text(a.get("message", "")[:58], style=col)))
    now = time.time()
    # §143 smart log dedup — consecutive identical events collapse to ×N
    deduped = []
    for ts, level, msg in list(NOTIFY)[-8:]:
        if deduped and deduped[-1][2] == msg and deduped[-1][1] == level:
            deduped[-1][3] += 1
            deduped[-1][0] = ts          # keep newest timestamp
        else:
            deduped.append([ts, level, msg, 1])
    for ts, level, msg, count in deduped[-5:]:
        if _LVL_RANK.get(level if level != "ok" else "info", 1) < min_rank:
            continue
        ncat = _cat_of(msg)
        if cat != "all" and ncat != cat:
            continue
        sym = {"info": SYM["idle"], "ok": SYM["complete"],
               "warn": SYM["warning"], "error": SYM["error"]}.get(level, SYM["idle"])
        col = {"info": T["info"], "ok": T["accent"],
               "warn": T["warning"], "error": T["error"]}.get(level, T["dim"])
        line = Text.assemble(
            Text(f"{datetime.fromtimestamp(ts).strftime('%H:%M:%S')} ", style=T["dim"]),
            Text(f"{sym} ", style=col),
            Text(msg[:52], style=T["text"]))
        if count > 1:
            line.append(f" ×{count}", style=f"bold {T['warning']}")
        rows.append(line)
    # pipeline state changes as pseudo-events (always shown, not filtered)
    s = STATE.stats
    if s.get("post_wake") and cat in ("all", "audio"):
        rows.append(Text.assemble(Text(f"{SYM['active']} ", style=T["accent"]),
                                  Text(f"wake: {s.get('last_wake_persona', '?')}",
                                       style=T["text"])))
    if not rows:
        rows.append(Text("no recent events" if cat == "all" else
                         f"no {cat} events", style=T["dim"]))
    ttl = "ACTIVITY" if cat == "all" else f"ACTIVITY · {cat.upper()}"
    return Panel(Group(*rows), title=f"[bold {T['info']}]{ttl}[/]",
                 border_style=T["border"], box=pbox(), padding=panel_pad())


def make_logstream_panel():
    """§34 dedicated log stream — full 1000-event history (§139) with
    substring search, follow/pause, and level coloring. /log opens it."""
    rows = []
    events = list(EVENT_LOG)
    if LOG_QUERY:
        q = LOG_QUERY.lower()
        events = [e for e in events if q in e[2].lower()]
        rows.append(Text(f"search: '{LOG_QUERY}' — {len(events)} matches",
                         style=T["accent"]))
    shown = events[-14:] if LOG_FOLLOW else events[LOG_SCROLL:LOG_SCROLL + 14]
    _LVL_RANK = {"error": 3, "warn": 2, "info": 1, "debug": 0}
    min_rank = _LVL_RANK.get(UI.get("log_level", "info"), 1)
    for ts, level, msg in shown:
        if _LVL_RANK.get(level if level != "ok" else "info", 1) < min_rank:
            continue
        col = {"info": T["info"], "ok": T["accent"],
               "warn": T["warning"], "error": T["error"]}.get(level, T["dim"])
        sym = {"info": SYM["idle"], "ok": SYM["complete"],
               "warn": SYM["warning"], "error": SYM["error"]}.get(level, SYM["idle"])
        rows.append(Text.assemble(
            Text(f"{datetime.fromtimestamp(ts).strftime('%H:%M:%S')} ", style=T["dim"]),
            Text(f"{sym} ", style=col),
            Text(msg[:60], style=T["text"])))
    if not rows:
        rows.append(Text("no matching events" if LOG_QUERY else "log empty",
                         style=T["dim"]))
    mode = "FOLLOW" if LOG_FOLLOW else f"PAUSED @-{len(events) - LOG_SCROLL}"
    return Panel(Group(*rows),
                 title=f"[bold {T['system']}]LOG STREAM · {mode}[/]",
                 subtitle="p pause · n search · j/k scroll · Esc back",
                 border_style=T["border"], box=pbox(), padding=panel_pad())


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
    # §20 memory timeline — conversation activity over time
    rows.append(Text("─" * 8, style=T["border"]))
    rows.append(Text.assemble(
        Text("Activity ", style=T["dim"]),
        sparkline(STATE.h_turns, 20) if any(STATE.h_turns)
        else Text("▁" * 20, style=T["dim"])))
    return Panel(Group(*rows), title=f"[bold {T['system']}]SESSION[/]",
                 border_style=T["border"], box=pbox(), padding=panel_pad())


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
    if CHAT.get("cmd_mode"):
        # §106 COMMAND mode — plain text runs as a command
        t.append(" cmd ❯ " if UNICODE_OK else " cmd > ", style=f"bold {T['warning']}")
    else:
        t.append(" ❯ " if UNICODE_OK else " > ", style=f"bold {T['accent']}")
    t.append(buf if buf else "type to talk · /help · /q mute · Ctrl+Space cmd mode",
             style=T["text"] if buf else T["dim"])
    if CHAT["status"]:
        t.append(f"   {CHAT['status']}", style=T["dim"])
    return t


def make_footer():
    t = Text()
    t.append(" Ctrl+P", style=f"bold {T['dim']}")
    t.append(" commands  ", style=T["dim"])
    t.append("Tab", style=f"bold {T['dim']}")
    t.append(" focus  ", style=T["dim"])
    t.append("Esc", style=f"bold {T['dim']}")
    t.append(" back  ", style=T["dim"])
    t.append("F12", style=f"bold {T['dim']}")
    t.append(" debug  ", style=T["dim"])
    t.append("↑", style=f"bold {T['dim']}")
    t.append(" history  ", style=T["dim"])
    t.append("/help", style=f"bold {T['dim']}")
    t.append(" more  ", style=T["dim"])
    t.append("Ctrl+C", style=f"bold {T['dim']}")
    t.append(" quit", style=T["dim"])
    # notification line (§95) right-aligned; §142 shows ×N for suppressed repeats
    if NOTIFY:
        ts, level, msg = NOTIFY[-1]
        if time.time() - ts < 8:
            col = {"ok": T["accent"], "warn": T["warning"],
                   "error": T["error"]}.get(level, T["info"])
            n = _ALERT_COUNT.get(msg, [1])[0]
            suffix = f" ×{n}" if n > 1 else ""
            t.append(f"    {msg[:40]}{suffix}", style=col)
    return t


# §157 QUICK ACTION BAR — keyboard-triggered one-row action strip
ACTIONS = [
    ("1", "MUTE", lambda: handle_command("/q")),
    ("2", "RST ASR", lambda: handle_command("/restart asr")),
    ("3", "RST TTS", lambda: handle_command("/restart tts")),
    ("4", "HEALTH", lambda: handle_command("/health")),
    ("5", "SUMMARY", lambda: handle_command("/summary")),
    ("6", "CLEAR", lambda: handle_command("/clear")),
]


def make_action_bar():
    """§157 bottom quick-action row; number keys fire, ` toggles the bar."""
    t = Text()
    t.append(" ⚡", style=f"bold {T['primary']}")
    for key, label, _fn in ACTIONS:
        t.append(f" {key}", style=f"bold {T['accent']}")
        t.append(f":{label} ", style=T["dim"])
    t.append(" ` hide", style=T["dim"])
    return t


# ════════════════════════════════════════════════════════════
# Phase 2 — §43 COMMAND PALETTE + §36/§37 FOCUS MODE + §64 SUMMARY
# ════════════════════════════════════════════════════════════

# §152 command groups keep the palette organized
PALETTE_COMMANDS = [
    # (label, group, action)
    ("mute / unmute mic", "VOICE", lambda: handle_command("/q")),
    ("persona → moonlight", "VOICE", lambda: handle_command("/persona moonlight")),
    ("persona → zero_two", "VOICE", lambda: handle_command("/persona zero_two")),
    ("privacy mode toggle", "VOICE", lambda: handle_command("/privacy")),
    ("restart voice loop", "SERVICES", lambda: handle_command("/restart voice")),
    ("restart asr", "SERVICES", lambda: handle_command("/restart asr")),
    ("restart tts", "SERVICES", lambda: handle_command("/restart tts")),
    ("restart llm", "SERVICES", lambda: handle_command("/restart llm")),
    ("health report", "SYSTEM", lambda: handle_command("/health")),
    ("doctor — self-diagnostic", "SYSTEM", lambda: handle_command("/doctor")),
    ("session summary", "SYSTEM", lambda: handle_command("/summary")),
    ("turn inspector", "DEBUG", lambda: _set_focus("turn")),
    ("session timeline", "DEBUG", lambda: _set_focus("timeline")),
    ("layout → default", "UI", lambda: handle_command("/layout default")),
    ("layout → voice", "UI", lambda: handle_command("/layout voice")),
    ("layout → debug", "UI", lambda: handle_command("/layout debug")),
    ("layout → performance", "UI", lambda: handle_command("/layout performance")),
    ("layout → minimal", "UI", lambda: handle_command("/layout minimal")),
    ("toggle debug overlay (F12)", "DEBUG", lambda: _toggle_debug()),
    ("performance snapshot (F11)", "DEBUG", lambda: take_snapshot("palette")),
    ("open snapshot panel", "DEBUG", lambda: _set_focus("snapshot")),
    ("visual core → moonlight face", "UI", lambda: _launch_core("moonlight")),
    ("visual core → zero_two face", "UI", lambda: _launch_core("zero_two")),
    ("visual core → nebula face", "UI", lambda: _launch_core("nebula")),
    ("pin regression baseline", "DEBUG", lambda: handle_command("/baseline")),
    ("record metrics start", "DEBUG", lambda: handle_command("/record start")),
    ("record metrics stop", "DEBUG", lambda: handle_command("/record stop")),
    ("replay latest turn", "DEBUG", lambda: handle_command("/replay")),
    ("toggle high contrast", "UI", lambda: handle_command("/contrast")),
    ("toggle reduced motion", "UI", lambda: handle_command("/motion")),
    ("toggle mouse support", "UI", lambda: handle_command("/mouse")),
    ("density → compact", "UI", lambda: handle_command("/density compact")),
    ("density → normal", "UI", lambda: handle_command("/density normal")),
    ("density → spacious", "UI", lambda: handle_command("/density spacious")),
    ("terminal capabilities", "UI", lambda: _set_focus("caps")),
    ("focus GPU panel", "UI", lambda: _set_focus("gpu")),
    ("focus ASR panel", "UI", lambda: _set_focus("asr")),
    ("focus conversation", "UI", lambda: _set_focus("resp")),
    ("focus activity", "UI", lambda: _set_focus("act")),
    ("focus services", "UI", lambda: _set_focus("svc")),
    ("return to dashboard", "UI", lambda: _set_focus(None)),
    ("theme → moonlight", "UI", lambda: handle_command("/theme moonlight")),
    ("theme → jarvis", "UI", lambda: handle_command("/theme jarvis")),
    ("theme → ultron", "UI", lambda: handle_command("/theme ultron")),
    ("theme → amber", "UI", lambda: handle_command("/theme amber")),
    ("theme → mono", "UI", lambda: handle_command("/theme mono")),
    ("export session report", "DEBUG", lambda: handle_command("/export")),
    ("bug report bundle", "DEBUG", lambda: handle_command("/bugreport")),
    ("clear chat + events", "UI", lambda: handle_command("/clear")),
]

# §36/§37 focusable panels → builder functions
FOCUS_PANELS = {
    "gpu": ("GPU MONITOR", make_gpu_panel),
    "asr": ("LIVE ASR", make_live_asr),
    "resp": ("CONVERSATION", make_response_panel),
    "act": ("ACTIVITY", make_activity_panel),
    "svc": ("SERVICES", make_services_panel),
    "sys": ("SYSTEM", make_system_left),
    "lat": ("LATENCY", make_latency_stats),
    "wake": ("WAKE", make_wake_panel),
    "tts": ("TTS", make_tts_panel),
    "sess": ("SESSION", make_memory_panel),
    "turn": ("TURN INSPECTOR", lambda: make_turn_inspector()),
    "timeline": ("SESSION TIMELINE", lambda: make_session_timeline()),
    "snapshot": ("PERFORMANCE SNAPSHOT", lambda: make_snapshot_panel()),
    "caps": ("TERMINAL CAPABILITIES", lambda: make_caps_panel()),
    "toasts": ("NOTIFICATIONS", lambda: make_toast_panel()),
    "help": ("HELP", lambda: make_help_panel()),
    "api": ("API HEALTH", lambda: make_api_health_panel()),
    "procs": ("PROCESSES", lambda: make_process_panel()),
    "deps": ("DEPENDENCIES", lambda: make_dep_graph_panel()),
    "jobs": ("JOBS", lambda: make_jobs_panel()),
    "audio": ("AUDIO", lambda: make_audio_panel()),
    "perfhist": ("PERF HISTORY", lambda: make_perf_history_panel()),
    "ports": ("PORTS", lambda: make_ports_panel()),
    "agents": ("AGENTS", lambda: make_agents_panel()),
    "tasks": ("TASKS", lambda: make_tasks_panel()),
    "conns": ("CONNECTIONS", lambda: make_connections_panel()),
    "model": ("MODEL", lambda: make_model_panel()),
    "ready": ("READINESS", lambda: make_profile_health_panel()),
    "vram": ("VRAM", lambda: make_vram_panel()),
    "log": ("LOG STREAM", lambda: make_logstream_panel()),
}
FOCUS_ORDER = ["gpu", "asr", "resp", "act", "svc", "sys", "lat", "wake",
               "tts", "sess", "turn", "timeline", "snapshot", "caps", "toasts",
               # §34/§97/§110/§172/§173/§174 + perf/procs/tasks/etc — full cycle
               "log", "perfhist", "procs", "tasks", "jobs", "ports", "conns",
               "api", "model", "ready", "vram", "audio", "deps", "agents"]

# §42 F-key workspaces — F1..F8 jump straight to a focused view
FKEY_WORKSPACE = {
    "\x1bOP": "resp",      # F1  HOME → conversation
    "\x1bOQ": "asr",       # F2  VOICE → live ASR
    "\x1bOR": "sys",       # F3  SYSTEM
    "\x1bOS": "act",       # F4  LOGS → activity
    "\x1b[15~": "sess",    # F5  MEMORY → session
    "\x1b[17~": "svc",     # F6  AGENTS → services
    "\x1b[18~": "svc",     # F7  SERVICES
    "\x1b[19~": "caps",    # F8  SETTINGS → capabilities
}


def _set_focus(name):
    CHAT["focus"] = name
    if name:
        notify(f"focus → {FOCUS_PANELS[name][0].lower()}", "info")


def _toggle_debug():
    CHAT["debug_overlay"] = not CHAT["debug_overlay"]
    notify(f"debug overlay {'ON' if CHAT['debug_overlay'] else 'off'}", "info")


# ════════════════════════════════════════════════════════════
# §48 MOUSE SUPPORT — SGR (1006) click-to-focus + wheel scroll
# ════════════════════════════════════════════════════════════
MOUSE_HITS = []   # [(x0, y0, x1, y1, panel_name)] rebuilt every frame


def _rebuild_hitmap(layout):
    """§48 — after Rich renders a frame, layout.map holds region per Layout."""
    global MOUSE_HITS
    try:
        mp = layout.map
    except Exception:
        return
    hits = []
    for lay, lr in mp.items():
        r = getattr(lr, "region", None)
        if r is not None and lay.name in FOCUS_PANELS:
            hits.append((r.x, r.y, r.x + r.width, r.y + r.height, lay.name))
    MOUSE_HITS = hits


def _parse_mouse(seq):
    """\x1b[<btn;x;yM (press) / ...m (release) → (btn, x, y, release)."""
    if not seq.startswith("\x1b[<") or seq[-1] not in "Mm":
        return None
    try:
        btn, x, y = (int(p) for p in seq[3:-1].split(";"))
    except ValueError:
        return None
    return btn, x, y, seq[-1] == "m"


def _handle_mouse(btn, x, y, release):
    if release:
        return
    if btn in (64, 65):            # wheel up / down
        if CHAT["palette_open"]:
            d = -1 if btn == 64 else 1
            res = palette_results()
            if res:
                CHAT["palette_sel"] = max(0, min(len(res) - 1,
                                                 CHAT["palette_sel"] + d))
            return
        tgt = CHAT["focus"] or "resp"
        sc = CHAT["scroll"].setdefault(tgt, 0)
        # wheel up (64) → scroll back into history; down (65) → toward newest
        CHAT["scroll"][tgt] = max(0, sc + (1 if btn == 64 else -1))
        return
    if btn != 0:                   # left click only
        return
    for x0, y0, x1, y1, name in MOUSE_HITS:
        if x0 <= x < x1 and y0 <= y < y1:
            if CHAT["focus"] == name:
                CHAT["focus"] = None     # click focused panel again → back
            else:
                _set_focus(name)
            return


def _launch_core(persona):
    """§new Open the Visual Core face window with the chosen persona."""
    import subprocess
    try:
        subprocess.Popen(
            ["foot", "--title", f"Starlight Visual Core · {persona}",
             "starlight", "core", persona],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        notify(f"visual core → {persona}", "ok")
    except FileNotFoundError:
        notify("foot not found — cannot open visual core", "error")


def _fuzzy_match(query, label):
    """§153 fuzzy: 'rst a' matches 'restart asr' (subsequence, order kept)."""
    q = query.lower().replace(" ", "")
    if not q:
        return True
    it = iter(label.lower())
    return all(ch in it for ch in q)


def _fuzzy_score(query, label):
    """§new Fuzzy relevance score — higher = better match.

    Rewards: prefix match, word-boundary hits, consecutive runs,
    short labels. Returns (score, [match_positions]) or (None, []) if
    no match.
    """
    q = query.lower().replace(" ", "")
    if not q:
        return 0, []
    lab = label.lower()
    pos, positions = 0, []
    for ch in q:
        idx = lab.find(ch, pos)
        if idx < 0:
            return None, []
        positions.append(idx)
        pos = idx + 1
    score = 0.0
    # prefix bonus — strongest signal
    if lab.startswith(q):
        score += 100
    # word-boundary bonus (after space / _ / -)
    for p in positions:
        if p == 0 or lab[p - 1] in " _-/":
            score += 12
    # consecutive-run bonus
    for a, b in zip(positions, positions[1:]):
        if b == a + 1:
            score += 8
    # compactness — prefer short labels
    score -= len(lab) * 0.3
    return score, positions


def _palette_group_filter(query):
    """§new '@group' prefix filters results to one action group."""
    q = query.strip()
    if q.startswith("@"):
        grp = q[1:].split()[0].upper() if q[1:].split() else ""
        rest = q[len("@" + q[1:].split()[0]) if q[1:].split() else 1:]
        return grp, rest.strip()
    return None, query


def palette_results():
    """§new Ranked palette results — recents pinned, fuzzy-scored, @group
    filtered. Returns [(label, group, action, positions)]."""
    grp_filter, q = _palette_group_filter(CHAT["palette_query"])
    out = []

    def _add(lbl, grp, act):
        if grp_filter and grp != grp_filter:
            return
        score, positions = _fuzzy_score(q, lbl + " " + grp)
        if score is None:
            return
        out.append((score, lbl, grp, act, positions))

    # §new RECENTS pinned first (session memory of what you just ran)
    if not q and not grp_filter:
        for lbl in CHAT["palette_recents"]:
            hit = next(((l2, g2, a2) for l2, g2, a2 in PALETTE_COMMANDS
                        if l2 == lbl), None)
            if hit is None and lbl in FAVORITES:
                hit = (lbl, "FAVORITES", lambda f=lbl: handle_command(f))
            if hit is None and lbl in MACROS:
                hit = (lbl, "MACRO", lambda n=lbl: handle_command(f"/macro {n}"))
            if hit:
                out.append((1000.0, lbl, "RECENT", hit[2], []))
    # §156 favorites pinned, §155 macros runnable from the palette
    for fav in FAVORITES:
        _add(fav, "FAVORITES", lambda f=fav: handle_command(f))
    for name in MACROS:
        _add(f"macro {name}", "MACRO",
             lambda n=name: handle_command(f"/macro {n}"))
    for lbl, grp, act in PALETTE_COMMANDS:
        _add(lbl, grp, act)

    out.sort(key=lambda t: -t[0])
    return [(lbl, grp, act, pos) for _s, lbl, grp, act, pos in out]


def make_palette(width):
    """§43 command palette overlay — §new ranked fuzzy search with match
    highlighting, scroll window, @group filters, recents pinning."""
    res = palette_results()
    q = CHAT["palette_query"]
    sel = min(CHAT["palette_sel"], max(0, len(res) - 1))

    def _hl(lbl, positions):
        """§new Highlight matched chars in the label."""
        if not positions:
            return Text(lbl, style=T["text"])
        ps = set(positions)
        parts = []
        for i, ch in enumerate(lbl):
            if i in ps:
                parts.append(Text(ch, style=f"bold underline {T['accent']}"))
            else:
                parts.append(Text(ch, style=T["text"]))
        return Text.assemble(*parts)

    rows = [Text.assemble(
        Text(" ❯ ", style=f"bold {T['accent']}"),
        Text(CHAT["palette_query"] or "type to search…  (@ filters group)",
             style=T["text"] if CHAT["palette_query"] else T["dim"]))]

    rows.append(Text("─" * min(46, width - 4), style=T["border"]))
    if not res:
        rows.append(Text("   no matches", style=T["dim"]))
    else:
        # §new scroll window keeps the selection visible
        visible = 12
        scr = CHAT.get("palette_scroll", 0)
        if sel < scr:
            scr = sel
        if sel >= scr + visible:
            scr = sel - visible + 1
        CHAT["palette_scroll"] = scr
        last_grp = None
        for i in range(scr, min(len(res), scr + visible)):
            lbl, grp, _act, pos = res[i]
            marker = "▸ " if i == sel else "  "
            mstyle = f"bold {T['accent']}" if i == sel else T["dim"]
            # §152 group headers when browsing (no query)
            if not q and grp != last_grp:
                rows.append(Text(f"   {grp}", style=f"bold {T['info']}"))
                last_grp = grp
            disp = _hl(lbl, pos) if q else Text(
                lbl, style=f"bold {T['text']}" if i == sel else T["text"])
            rows.append(Text.assemble(
                Text(marker, style=mstyle),
                disp,
                Text(f"  {grp}", style=T["dim"])))
        if len(res) > visible:
            rows.append(Text(
                f"   … {len(res) - visible} more ({sel + 1}/{len(res)})",
                style=T["dim"]))
        else:
            rows.append(Text(f"   {len(res)} item{'s' if len(res) != 1 else ''}",
                             style=T["dim"]))
    rows.append(Text("─" * min(46, width - 4), style=T["border"]))
    rows.append(Text(" ↑↓/PgUp·PgDn select · Enter run · Esc close",
                     style=T["dim"]))
    w = min(56, width - 6)
    return Panel(Group(*rows), title=f"[bold {T['accent']}]COMMAND PALETTE[/]",
                 border_style=T["border_active"], box=pbox(),
                 width=w, padding=panel_pad())


# ════════════════════════════════════════════════════════════
# §94 UNIFIED SEARCH (Ctrl+F) + §45 HISTORY SEARCH (Ctrl+R)
# ════════════════════════════════════════════════════════════

def search_results():
    """§94 — search chat, notifications, transcripts; §45 history mode."""
    q = CHAT["search_query"].lower().strip()
    out = []
    if CHAT["search_mode"] == "history":
        for i, line in enumerate(reversed(list(CHAT["history"]))):
            if not q or q in line.lower():
                out.append(("HISTORY", line, ("hist", line)))
        return out
    for who, msg in reversed(list(CHAT["log"])):
        if q and q in msg.lower():
            out.append(("CHAT", f"{who}: {msg}", ("noop", None)))
    for ts, lvl, msg in reversed(list(TOAST_HISTORY)):
        if q and q in msg.lower():
            hh = time.strftime("%H:%M:%S", time.localtime(ts))
            out.append(("NOTIF", f"{hh} {msg}", ("noop", None)))
    for t in reversed((STATE.perf.get("turns") or [])[-50:]):
        tr = t.get("transcript") or ""
        if q and q in tr.lower():
            out.append(("TURN", tr, ("noop", None)))
    if not q:
        for i, line in enumerate(reversed(list(CHAT["history"]))):
            out.append(("HISTORY", line, ("hist", line)))
    return out


def make_search_overlay(width):
    """§94/§45 search modal — same interaction model as the palette."""
    res = search_results()
    sel = min(CHAT["search_sel"], max(0, len(res) - 1))
    title = "HISTORY SEARCH" if CHAT["search_mode"] == "history" else "SEARCH"
    rows = [Text.assemble(
        Text(" ❯ ", style=f"bold {T['accent']}"),
        Text(CHAT["search_query"] or "type to search…",
             style=T["text"] if CHAT["search_query"] else T["dim"]))]
    rows.append(Text("─" * min(46, width - 4), style=T["border"]))
    shown = 0
    for i, (src, text, _act) in enumerate(res):
        if shown >= 12:
            rows.append(Text(f"   … {len(res) - 12} more", style=T["dim"]))
            break
        marker = "▸ " if i == sel else "  "
        rows.append(Text.assemble(
            Text(marker, style=f"bold {T['accent']}" if i == sel else T["dim"]),
            Text(f"[{src}] ", style=T["dim"]),
            Text(text[:60], style=f"bold {T['text']}" if i == sel else T["text"])))
        shown += 1
    if not res:
        rows.append(Text("   no matches", style=T["dim"]))
    rows.append(Text("─" * min(46, width - 4), style=T["border"]))
    rows.append(Text(" ↑↓ select · Enter load · Esc close", style=T["dim"]))
    w = min(60, width - 6)
    return Panel(Group(*rows), title=f"[bold {T['accent']}]{title}[/]",
                 border_style=T["border_active"], box=pbox(),
                 width=w, padding=panel_pad())


def make_focus_view(width, height):
    """§36/§37 focused fullscreen widget for the selected panel."""
    name = CHAT["focus"]
    if name not in FOCUS_PANELS:
        return None
    title, builder = FOCUS_PANELS[name]
    body = builder()
    rows = [body, Text("")]
    rows.append(Text.assemble(
        Text(" Esc", style=f"bold {T['dim']}"),
        Text(" back to dashboard   ", style=T["dim"]),
        Text("Tab", style=f"bold {T['dim']}"),
        Text(" next panel", style=T["dim"])))
    return Panel(Group(*rows),
                 title=f"[bold {T['accent']}]◉ {title}[/]",
                 subtitle=f"[{T['dim']}]focused — Esc to return[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=(1, 2))


def make_summary():
    """§64 session summary — turns, latency, wake, errors, tokens."""
    avg = STATE.lat_sum / STATE.turns if STATE.turns else None
    p50 = percentile(list(STATE.h_latency), 50)
    p95 = percentile(list(STATE.h_latency), 95)
    rows = [
        kv("Turns", STATE.turns),
        kv("Avg latency", f"{avg:.2f}s" if avg else "N/A"),
        kv("P50 / P95", f"{fmt_ms(p50)} / {fmt_ms(p95)}" if p50 else "N/A"),
        kv("Wake detections", STATE.wake_count),
        kv("Interrupts", STATE.interrupts),
        kv("Errors", STATE.errors, vstyle=T["error"] if STATE.errors else T["accent"]),
        kv("Uptime", f"{(time.time()-STATE.started)/60:.0f}m"),
    ]
    return Panel(Group(*rows), title=f"[bold {T['accent']}]SESSION SUMMARY[/]",
                 border_style=T["border_active"], box=pbox(),
                 width=44, padding=panel_pad())


# ── Phase 3: §102 TURN INSPECTOR + §101 SESSION TIMELINE ──

STAGE_ORDER = ["asr_ms", "llm_ttft_ms", "tts_first_sentence_ms",
               "first_audio_out_ms"]
STAGE_LABEL = {"asr_ms": "ASR", "llm_ttft_ms": "LLM TTFT",
               "tts_first_sentence_ms": "TTS 1st", "first_audio_out_ms": "AUDIO OUT"}


def _turns():
    return STATE.perf.get("turns") or []


def make_turn_inspector():
    """§102/§103 turn inspector — per-stage latency map for one turn."""
    turns = _turns()
    if not turns:
        return Panel(Text("no voice turns yet", style=T["dim"]),
                     title=f"[bold {T['accent']}]TURN INSPECTOR[/]",
                     border_style=T["border_active"], box=pbox(), padding=panel_pad())
    idx = CHAT["turn_sel"] if 0 <= CHAT["turn_sel"] < len(turns) else len(turns) - 1
    turn = turns[idx]
    stages = turn.get("stage_ms") or {}
    total = turn.get("total_ms") or 0
    rows = [Text.assemble(
        Text(f"TURN #{idx + 1}/{len(turns)}", style=f"bold {T['accent']}"),
        Text(f"   total {fmt_ms(total)}", style=T["text"]))]
    tx = (turn.get("transcript") or "").strip()
    if tx:
        if CHAT["privacy"]:
            tx = "[REDACTED]"
        rows.append(Text(f'"{tx[:60]}"', style=T["dim"]))
    rows.append(Text(""))
    # §7 stage latency map with tiny bars
    max_ms = max((stages.get(s, 0) for s in STAGE_ORDER), default=1) or 1
    for s in STAGE_ORDER:
        ms = stages.get(s)
        if ms is None:
            continue
        bar_len = int(20 * ms / max_ms)
        rows.append(Text.assemble(
            Text(f"{STAGE_LABEL[s]:<10}", style=T["dim"]),
            Text(BAR_FULL * max(1, bar_len), style=T["accent"]),
            Text(f" {fmt_ms(ms)}", style=T["text"])))
    if total:
        rows.append(Text.assemble(
            Text(f"{'TOTAL':<10}", style=f"bold {T['text']}"),
            Text(f" {fmt_ms(total)}", style=f"bold {T['accent']}")))
    rows.append(Text(""))
    rows.append(Text("↑↓ select turn · Esc back", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['accent']}]TURN INSPECTOR[/]",
                 border_style=T["border_active"], box=pbox(), padding=panel_pad())


def make_session_timeline():
    """§101 session timeline — recent turns as a compact event list."""
    turns = _turns()
    rows = []
    if not turns:
        rows.append(Text("no turns yet", style=T["dim"]))
    for i, turn in enumerate(turns[-12:]):
        stages = turn.get("stage_ms") or {}
        total = turn.get("total_ms") or 0
        ts = turn.get("ts") or 0
        when = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "--:--:--"
        # dominant stage = bottleneck marker (§7)
        worst = max(stages, key=lambda s: stages.get(s, 0), default=None)
        mark = f" ▲{STAGE_LABEL.get(worst, '?')}" if worst and total > 2500 else ""
        tx = (turn.get("transcript") or "")[:24]
        if CHAT["privacy"]:
            tx = "[REDACTED]"
        rows.append(Text.assemble(
            Text(f"{when} ", style=T["dim"]),
            Text(f"#{i + 1} ", style=T["dim"]),
            Text(tx or "(no transcript)", style=T["text"]),
            Text(f"  {fmt_ms(total)}", style=T["accent"]),
            Text(mark, style=T["warning"])))
    return Panel(Group(*rows), title=f"[bold {T['accent']}]SESSION TIMELINE[/]",
                 border_style=T["border_active"], box=pbox(), padding=panel_pad())


def make_debug_overlay():
    """§35/§148/§149 live diagnostic overlay — FPS, render time, state."""
    r = DEBUG["render_ms"]
    avg = sum(r) / len(r) if r else 0
    rows = [
        kv("FPS", f"{DEBUG['fps']:.1f}"),
        kv("Render", f"{DEBUG['last_frame_ms']:.1f}ms (avg {avg:.1f})"),
        kv("Frames", DEBUG["frames"]),
        kv("Layout", CHAT["layout"]),
        kv("Focus", CHAT["focus"] or "—"),
        kv("Palette", "open" if CHAT["palette_open"] else "closed"),
        kv("Privacy", "ON" if CHAT["privacy"] else "off"),
        kv("Turns", STATE.turns),
        kv("Chat log", len(CHAT["log"])),
    ]
    return Panel(Group(*rows), title=f"[bold {T['warning']}]DEBUG[/]",
                 border_style=T["warning"], box=pbox(), width=30, padding=panel_pad())


def make_caps_panel():
    """§151 terminal capability panel — TERM, colors, unicode, sync, mouse."""
    def on(v):
        return Text("yes" if v else "no",
                    style=T["accent"] if v else T["dim"])
    rows = [
        kv("TERM", CAPS["term"]),
        Group(Text("  truecolor  ", style=T["dim"]), on(CAPS["truecolor"])),
        Group(Text("  unicode    ", style=T["dim"]), on(CAPS["unicode"])),
        Group(Text("  sync out   ", style=T["dim"]), on(CAPS["sync_output"])),
        Group(Text("  alt screen ", style=T["dim"]), on(CAPS["alt_screen"])),
        Group(Text("  mouse      ", style=T["dim"]), on(CAPS["mouse"])),
        Text("", style=T["dim"]),
        kv("Contrast", "ON" if UI["high_contrast"] else "off"),
        kv("Motion", "reduced" if UI["reduced_motion"] else "normal"),
        kv("Density", UI["density"]),
    ]
    return Panel(Group(*rows), title=f"[bold {T['info']}]TERMINAL[/]",
                 border_style=T["border_active"], box=pbox(),
                 width=34, padding=panel_pad())


def make_toast_panel():
    """§96 toast history — recent notifications with timestamps, newest first."""
    rows = []
    if not TOAST_HISTORY:
        rows.append(Text("  no notifications yet", style=T["dim"]))
    else:
        for ts, level, msg in reversed(list(TOAST_HISTORY)[-40:]):
            hh = time.strftime("%H:%M:%S", time.localtime(ts))
            sym = {"ok": "✓", "warn": "▲", "error": "✕", "info": "●"}.get(level, "→")
            col = {"ok": T["accent"], "warn": T["warning"],
                   "error": T["error"], "info": T["info"]}.get(level, T["dim"])
            rows.append(Text.assemble(
                (f" {hh} ", T["dim"]), (f"{sym} ", col), (msg[:60], T["text"])))
    return Panel(Group(*rows), title=f"[bold {T['info']}]NOTIFICATIONS[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_theme_preview():
    """§194 theme preview — every theme's palette rendered live, no switching."""
    rows = []
    keys = ("primary", "accent", "info", "warning", "error", "system", "voice")
    for tn, th in THEMES.items():
        cur = " ◀ current" if tn == THEME_NAME else ""
        rows.append(Text.assemble(
            Text(f" {tn}", style=f"bold {th.get('primary', 'white')}"),
            Text(cur, style=T["dim"])))
        swatches = []
        for k in keys:
            col = th.get(k)
            if col:
                swatches.append(Text(f" ██ {k} ", style=col))
        rows.append(Text.assemble(*swatches) if swatches else Text("  —"))
        rows.append(Text(""))
    rows.append(Text(" /theme <name> to apply · Esc to close", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['accent']}]THEMES[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_help_panel():
    """§123 help system — grouped shortcuts, context-aware when focused."""
    focus = CHAT.get("focus")
    rows = []
    if focus:
        # §124 context-sensitive help for the focused panel
        ctx = {
            "gpu": [("↑↓", "scroll process list"), ("Esc", "back to dashboard")],
            "resp": [("wheel", "scroll history"), ("Ctrl+F", "search chat"),
                     ("Esc", "back to dashboard")],
            "act": [("wheel", "scroll events"), ("Ctrl+F", "search"),
                    ("Esc", "back to dashboard")],
            "svc": [("r", "restart selected"), ("Esc", "back to dashboard")],
            "timeline": [("↑↓", "select turn"), ("Enter", "inspect turn"),
                         ("Esc", "back to dashboard")],
            "turn": [("↑↓", "older/newer turn"), ("Esc", "back to dashboard")],
            "log": [("p", "pause/follow stream"), ("n", "search the log"),
                    ("j/k", "scroll older/newer"), ("Esc", "back to dashboard")],
        }.get(focus, [("Esc", "back to dashboard")])
        rows.append(Text(f" focused: {focus.upper()}", style=f"bold {T['accent']}"))
        for key, desc in ctx:
            rows.append(Text.assemble(
                Text(f"  {key:<10}", style=f"bold {T['primary']}"),
                Text(desc, style=T["dim"])))
        rows.append(Text(""))
    groups = [
        ("NAVIGATION", [("Tab", "cycle focus panels"), ("Esc", "back / close"),
                        ("F1–F8", "workspaces"), ("F9", "toasts"),
                        ("F11", "snapshot"), ("F12", "debug overlay"),
                        ("f", "cycle event filter"), ("?", "this help")]),
        ("INPUT", [("Ctrl+P", "command palette"), ("Ctrl+F", "search"),
                   ("Ctrl+R", "history search"), ("↑↓", "history"),
                   ("Ctrl+U", "clear line"), ("Ctrl+L", "lock session")]),
        ("COMMANDS", [("/help", "this help"), ("/health", "health report"),
                      ("/doctor", "diagnostics"), ("/summary", "session stats"),
                      ("/restart <svc>", "restart service"), ("/reload <svc>", "reload service"),
                      ("/theme", "themes"), ("/layout", "layouts"),
                      ("/profile", "layout profiles"), ("/export", "export data"),
                      ("/loglevel", "min log level"), ("/filter", "event category"),
                      ("/log + /logsearch", "log stream panel"),
                      ("/animation /motion", "motion levels"),
                      ("/safemode /borderless", "display modes"),
                      ("/density /contrast", "rendering"),
                      ("/mouse /copy /fav /macro", "input & misc"),
                      ("/persona", "switch persona"), ("/privacy", "privacy mode"),
                      ("/gpu", "GPU power states"), ("/clear", "clear chat"),
                      ("/snapshot /replay /record", "captures"),
                      ("/baseline /autoprofile", "layout memory"),
                      ("/retention", "log retention"), ("/config", "config check"),
                      ("/bugreport", "diagnostics bundle")]),
        ("PANELS", [("[ / ]", "collapse columns"), ("`", "action bar"),
                    ("1–6", "fire action (bar on)"), ("/mouse", "toggle mouse")]),
    ]
    for title, items in groups:
        rows.append(Text(f" {title}", style=f"bold {T['info']}"))
        for key, desc in items:
            rows.append(Text.assemble(
                Text(f"  {key:<12}", style=f"bold {T['primary']}"),
                Text(desc, style=T["dim"])))
        rows.append(Text(""))
    rows.append(Text(" ? or Esc to close", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['accent']}]HELP[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_api_health_panel():
    """§172 API health — connectivity of every backend endpoint."""
    import urllib.request
    endpoints = [
        ("voice loop", "http://127.0.0.1:8760/stats"),
        ("ASR admin", "http://127.0.0.1:8766/health"),
        ("TTS", "http://127.0.0.1:9880/health"),
        ("OmniRouter", "http://127.0.0.1:20128/v1/models"),
        ("local LLM", "http://127.0.0.1:8081/health"),
    ]
    rows = []
    up = 0
    for name, url in endpoints:
        ok = False
        try:
            with urllib.request.urlopen(url, timeout=1) as r:
                ok = r.status == 200
        except Exception:
            ok = False
        if ok:
            up += 1
        sym = "●" if ok else "✕"
        col = T["accent"] if ok else T["error"]
        rows.append(Text.assemble(
            Text(f" {sym} ", style=col),
            Text(f"{name:<12}", style=T["primary"]),
            Text(url.split("//")[1], style=T["dim"])))
    rows.append(Text(""))
    rows.append(Text(f" {up}/{len(endpoints)} connected",
                     style=f"bold {T['accent'] if up == len(endpoints) else T['warning']}"))
    return Panel(Group(*rows), title=f"[bold {T['info']}]API HEALTH[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_process_panel():
    """§70 process table — top processes by CPU/RAM, AI stack highlighted."""
    rows = []
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid,pcpu,pmem,rss,comm", "--sort=-pcpu"],
            capture_output=True, text=True, timeout=3).stdout
        lines = out.strip().splitlines()[1:]
        ai_keys = ("python", "llama", "node", "foot", "starlight")
        shown = 0
        for ln in lines:
            parts = ln.split(None, 4)
            if len(parts) < 5:
                continue
            pid, cpu, mem, rss, comm = parts
            is_ai = any(k in comm.lower() for k in ai_keys)
            if shown >= 14 and not is_ai:
                continue
            style = f"bold {T['voice']}" if is_ai else T["primary"]
            rss_gb = int(rss) / 1024 / 1024
            rows.append(Text.assemble(
                Text(f" {pid:>7} ", style=T["dim"]),
                Text(f"{comm[:18]:<18} ", style=style),
                Text(f"{float(cpu):5.1f}% ", style=T["info"]),
                Text(f"{rss_gb:5.2f}G", style=T["dim"])))
            shown += 1
    except Exception as e:
        rows.append(Text(f" unavailable: {e}", style=T["error"]))
    rows.append(Text(""))
    rows.append(Text(" sorted by CPU · AI stack highlighted", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]PROCESSES[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_dep_graph_panel():
    """§24 service dependency graph — failures visible at a glance."""
    legs = STATE.pipeline_ok()
    mic = STATE.capture.get("running", False)

    def node(name, ok):
        sym = "●" if ok else "✕"
        col = T["accent"] if ok else T["error"]
        return Text.assemble(Text(f"{sym} ", style=col),
                             Text(name, style=T["primary"]))

    rows = [
        node("Voice Loop", legs["voice_loop"]),
        Text("  │", style=T["dim"]),
        Text.assemble(Text("  ├── ", style=T["dim"]),
                      node("Wake / Mic", mic)),
        Text.assemble(Text("  ├── ", style=T["dim"]),
                      node("ASR :8765", legs["asr"])),
        Text("  │", style=T["dim"]),
        Text.assemble(Text("  ├── ", style=T["dim"]),
                      node("LLM", legs["llm"])),
        Text("  │", style=T["dim"]),
        Text.assemble(Text("  └── ", style=T["dim"]),
                      node("TTS :9880", legs["tts"])),
    ]
    down = [k for k, v in legs.items() if not v]
    rows.append(Text(""))
    if down:
        rows.append(Text(f" ▲ broken: {', '.join(down)}", style=T["warning"]))
    else:
        rows.append(Text(" ✓ all dependencies healthy", style=T["accent"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]DEPENDENCIES[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


# ════════════════════════════════════════════════════════════
# §22/§108/§109 TASK QUEUE — tracked background tasks
# ════════════════════════════════════════════════════════════
TASKS = deque(maxlen=20)   # each: {name, status, t0, t1}


def spawn_task(name, fn):
    """§108/§109 run fn in a thread, tracking QUEUED→RUNNING→SUCCESS/FAILED."""
    task = {"name": name, "status": "RUNNING", "t0": time.time(), "t1": None}
    TASKS.appendleft(task)

    def _wrap():
        try:
            ok = fn()
            task["status"] = "SUCCESS" if ok is not False else "FAILED"
        except Exception:
            task["status"] = "FAILED"
        task["t1"] = time.time()
    threading.Thread(target=_wrap, daemon=True).start()
    return task


def make_tasks_panel():
    """§22 task queue — background tasks with status + duration."""
    rows = []
    if not TASKS:
        rows.append(Text(" no background tasks", style=T["dim"]))
    for t in list(TASKS)[:10]:
        st = t["status"]
        sym = {"RUNNING": SYM["running"], "SUCCESS": SYM["complete"],
               "FAILED": SYM["error"], "QUEUED": SYM["idle"]}.get(st, SYM["idle"])
        col = {"RUNNING": T["info"], "SUCCESS": T["accent"],
               "FAILED": T["error"], "QUEUED": T["dim"]}.get(st, T["dim"])
        dur = (t["t1"] or time.time()) - t["t0"]
        rows.append(Text.assemble(
            Text(f"{sym} ", style=col),
            Text(f"{t['name']:<26}", style=T["text"]),
            Text(f"{st:<8}", style=col),
            Text(f"{dur:.1f}s", style=T["dim"])))
    rows.append(Text(""))
    rows.append(Text(" restart/reload run as tracked background tasks", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]TASKS[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_jobs_panel():
    """§110 job center (F10) — background work: recording, snapshots, baseline."""
    rows = []
    jobs = []
    if CHAT.get("record_n"):
        jobs.append(("metric recording", "RUNNING",
                     f"{CHAT['record_n']} samples"))
    base = CHAT.get("baseline") or load_baseline()
    if base:
        jobs.append(("baseline pinned", "ACTIVE",
                     f"asr {base.get('asr_ms', '?')}ms"))
    try:
        n_snaps = len([f for f in os.listdir(SNAP_DIR) if f.endswith(".json")])
    except Exception:
        n_snaps = 0
    if n_snaps:
        jobs.append(("snapshots", "IDLE", f"{n_snaps} on disk"))
    if not jobs:
        rows.append(Text(" no background jobs", style=T["dim"]))
    for name, status, detail in jobs:
        sym = {"RUNNING": "●", "ACTIVE": "●", "IDLE": "○"}.get(status, "○")
        col = T["accent"] if status in ("RUNNING", "ACTIVE") else T["dim"]
        rows.append(Text.assemble(
            Text(f" {sym} ", style=col),
            Text(f"{name:<20}", style=T["primary"]),
            Text(detail, style=T["dim"])))
    rows.append(Text(""))
    rows.append(Text(" /record · /snapshot · /baseline manage jobs", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]JOBS[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_perf_history_panel():
    """§60 historical metrics + §61 latency histogram from /perf turns."""
    turns = STATE.perf.get("turns") or []
    rows = []
    totals = [t.get("total_ms", 0) for t in turns if t.get("total_ms")]
    if not totals:
        rows.append(Text(" no turns yet — history builds as you talk", style=T["dim"]))
        return Panel(Group(*rows), title=f"[bold {T['info']}]PERF HISTORY[/]",
                     border_style=T["border_active"], box=pbox(),
                     padding=panel_pad())

    # §60 per-stage AVG / P95 / BEST / WORST over the session
    rows.append(Text(" STAGE      AVG     P95     BEST    WORST", style=T["dim"]))
    for k in STAGE_KEYS:
        vals = []
        for t in turns:
            v = (t.get("stage_ms") or {}).get(k)
            if isinstance(v, (int, float)) and v > 0:
                vals.append(v)
        if not vals:
            continue
        label = STAGE_LABELS.get(k, k)[:9]
        rows.append(Text.assemble(
            Text(f" {label:<10}", style=T["primary"]),
            Text(f"{fmt_ms(sum(vals)/len(vals)):>7} ", style=T["text"]),
            Text(f"{fmt_ms(percentile(vals, 95)):>7} ", style=T["warning"]),
            Text(f"{fmt_ms(min(vals)):>7} ", style=T["accent"]),
            Text(f"{fmt_ms(max(vals)):>7}", style=T["error"])))

    # §61 latency histogram — bucket total latency
    rows.append(Text(""))
    lo, hi = min(totals), max(totals)
    nb = 8
    span = max(hi - lo, 1)
    buckets = [0] * nb
    for v in totals:
        idx = min(nb - 1, int((v - lo) / span * nb))
        buckets[idx] += 1
    peak = max(buckets) or 1
    rows.append(Text(f" RESPONSE LATENCY  {fmt_ms(lo)} – {fmt_ms(hi)}", style=T["dim"]))
    for i, cnt in enumerate(buckets):
        edge = lo + span * i / nb
        bar = "█" * max(1, int(cnt / peak * 18)) if cnt else "·"
        rows.append(Text.assemble(
            Text(f" {fmt_ms(edge):>7} ", style=T["dim"]),
            Text(bar, style=T["accent"] if cnt == peak else T["info"]),
            Text(f" {cnt}", style=T["dim"])))
    rows.append(Text(""))
    rows.append(Text(f" {len(totals)} turns this session", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]PERF HISTORY[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


def make_audio_panel():
    """§97 audio device panel — PipeWire input/output via pactl."""
    rows = []
    try:
        # default source + sink
        src = subprocess.run(["pactl", "get-default-source"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        sink = subprocess.run(["pactl", "get-default-sink"],
                              capture_output=True, text=True, timeout=3).stdout.strip()

        def short(name):
            return name.replace("alsa_input.", "").replace("alsa_output.", "") \
                       .replace(".analog-stereo", "").replace(".pci-", "pci")[:34]

        rows.append(Text.assemble(
            Text(" INPUT  ", style=f"bold {T['info']}"),
            Text(short(src) if src else "N/A", style=T["primary"])))
        rows.append(Text.assemble(
            Text(" OUTPUT ", style=f"bold {T['info']}"),
            Text(short(sink) if sink else "N/A", style=T["primary"])))
        # source spec (sample rate / channels)
        if src:
            info = subprocess.run(["pactl", "list", "sources"],
                                  capture_output=True, text=True, timeout=3).stdout
            block = ""
            for b in info.split("Source #"):
                if b.splitlines() and b.splitlines()[0].strip().isdigit():
                    pass
                if f"Name: {src}" in b:
                    block = b
                    break
            rate = ch = ""
            for ln in block.splitlines():
                ln = ln.strip()
                if ln.startswith("Sample Specification:"):
                    spec = ln.split(":", 1)[1].strip()
                    parts = spec.split()
                    ch = parts[1] if len(parts) > 1 else ""
                    rate = parts[2].replace("Hz", "") if len(parts) > 2 else ""
            rows.append(Text.assemble(
                Text(" RATE   ", style=f"bold {T['info']}"),
                Text(f"{rate or 'N/A'} Hz", style=T["primary"]),
                Text(f"   {ch or ''}", style=T["dim"])))
        # mic capture level from voice loop if available
        cap = STATE.capture
        if cap.get("running"):
            rms = cap.get("rms", 0)
            bars = min(10, int(rms * 40)) if isinstance(rms, (int, float)) else 0
            rows.append(Text.assemble(
                Text(" LEVEL  ", style=f"bold {T['info']}"),
                Text("█" * bars + "░" * (10 - bars), style=T["accent"])))
        else:
            rows.append(Text.assemble(
                Text(" LEVEL  ", style=f"bold {T['info']}"),
                Text("mic idle", style=T["dim"])))
    except Exception as e:
        rows.append(Text(f" unavailable: {e}", style=T["error"]))
    rows.append(Text(""))
    rows.append(Text(" starlight mic use <dev> to switch", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['info']}]AUDIO[/]",
                 border_style=T["border_active"], box=pbox(),
                 padding=panel_pad())


# ════════════════════════════════════════════════════════════
# PHASE 4 — §188 F11 snapshot · §105 /record · §104 /replay · §190 regression
# ════════════════════════════════════════════════════════════

SNAP_DIR = os.path.expanduser("~/.config/starlight/snapshots")
RECORD_DIR = os.path.expanduser("~/.config/starlight/recordings")
BASELINE_FILE = os.path.expanduser("~/.config/starlight/tui_baseline.json")

STAGE_KEYS = ("asr_ms", "llm_ttft_ms", "tts_first_sentence_ms", "first_audio_out_ms")
STAGE_LABELS = {"asr_ms": "ASR", "llm_ttft_ms": "LLM TTFT",
                "tts_first_sentence_ms": "TTS 1st", "first_audio_out_ms": "AUDIO OUT"}


def _stage_avgs(turns=None):
    """Average per-stage latency across recent turns (ms)."""
    turns = turns if turns is not None else (STATE.perf.get("turns") or [])[-10:]
    sums, counts = {}, {}
    for t in turns:
        sm = t.get("stage_ms") or {}
        for k in STAGE_KEYS:
            v = sm.get(k)
            if isinstance(v, (int, float)) and v > 0:
                sums[k] = sums.get(k, 0.0) + v
                counts[k] = counts.get(k, 0) + 1
    return {k: sums[k] / counts[k] for k in sums if counts.get(k)}


def _capture_metrics():
    """One metrics sample: latency stages + GPU/VRAM/RAM + counters."""
    snap = STATE.sysmon.get("snapshot", {})
    return {
        "ts": time.time(),
        "stages": _stage_avgs(),
        "total_ms": (STATE.perf.get("turns") or [{}])[-1].get("total_ms"),
        "gpu_util": STATE.gpu_util,
        "gpu_temp": STATE.gpu_temp,
        "vram_used": STATE.vram_used,
        "vram_total": STATE.vram_total,
        "ram_pct": snap.get("ram_pct"),
        "load": snap.get("load"),
        "turns": STATE.turns,
        "wake_count": STATE.wake_count,
    }


def take_snapshot(label="manual"):
    """§188 F11 — capture latency/GPU/VRAM/RAM to a JSON snapshot file."""
    os.makedirs(SNAP_DIR, exist_ok=True)
    data = _capture_metrics()
    data["label"] = label
    data["baseline"] = CHAT["baseline"]
    path = os.path.join(SNAP_DIR, f"snap_{datetime.now():%Y%m%d_%H%M%S}.json")
    with open(path, "w") as f:
        json.dump(data, f, indent=1)
    CHAT["last_snapshot"] = (path, data)
    notify(f"snapshot saved → {os.path.basename(path)}", "ok")
    return path


def load_baseline():
    try:
        with open(BASELINE_FILE) as f:
            return json.load(f)
    except Exception:
        return None


def save_baseline():
    """§190 — pin current stage averages as the regression baseline."""
    avgs = _stage_avgs()
    if not avgs:
        notify("no turn data yet — baseline needs a few turns first", "warn")
        return False
    os.makedirs(os.path.dirname(BASELINE_FILE), exist_ok=True)
    with open(BASELINE_FILE, "w") as f:
        json.dump({"ts": time.time(), "stages": avgs}, f, indent=1)
    CHAT["baseline"] = avgs
    notify(f"baseline pinned ({len(avgs)} stages)", "ok")
    return True


def check_regressions():
    """§190 — flag any stage >35% slower than baseline. Called from slow loop."""
    base = CHAT["baseline"] or load_baseline()
    if not base:
        return
    if isinstance(base, dict) and "stages" in base:
        base = base["stages"]
    cur = _stage_avgs()
    for k, b in base.items():
        c = cur.get(k)
        if c and b and b > 0 and c > b * 1.35:
            tag = f"{STAGE_LABELS.get(k, k)} regression"
            if not any(r["tag"] == tag for r in CHAT["regressions"]):
                CHAT["regressions"].append(
                    {"tag": tag, "stage": k, "base": b, "cur": c,
                     "pct": (c / b - 1) * 100, "ts": time.time()})
                notify(f"▲ {STAGE_LABELS.get(k, k)} REGRESSION "
                       f"{fmt_ms(b)} → {fmt_ms(c)} (+{(c/b-1)*100:.0f}%)", "warn")


def make_snapshot_panel():
    """§189 before/after comparison: baseline vs current."""
    rows = []
    cur = _stage_avgs()
    base = CHAT["baseline"] or load_baseline()
    if isinstance(base, dict) and "stages" in base:
        base = base["stages"]
    if not cur:
        rows.append(Text("  no turn data yet", style=T["dim"]))
    for k in STAGE_KEYS:
        c = cur.get(k)
        b = (base or {}).get(k)
        if c is None:
            continue
        line = Text()
        line.append(f"  {STAGE_LABELS[k]:<10}", style=T["dim"])
        line.append(fmt_ms(c), style=f"bold {T['text']}")
        if b:
            delta = (c / b - 1) * 100
            good = delta <= 0
            line.append(f"   base {fmt_ms(b)}  ", style=T["dim"])
            line.append(f"{'▼' if good else '▲'}{abs(delta):.0f}%",
                        style=T["accent"] if good else T["error"])
        rows.append(line)
    # regressions footer
    for r in list(CHAT["regressions"])[-2:]:
        rows.append(Text(f"  ▲ {r['tag']} +{r['pct']:.0f}%", style=T["error"]))
    if not rows:
        rows.append(Text("  no data", style=T["dim"]))
    return Panel(Group(*rows), title=f"[bold {T['accent']}]PERFORMANCE SNAPSHOT[/]",
                 border_style=T["border_active"], box=pbox(), padding=panel_pad())


def cmd_record(arg):
    """§105 /record metrics — start/stop JSONL metric recording."""
    if arg in ("stop", "off") or (CHAT["recording"] and not arg):
        CHAT["recording"] = False
        n = CHAT["record_n"]
        p = CHAT["record_path"]
        CHAT["record_n"] = 0
        notify(f"recording stopped — {n} samples → {os.path.basename(p or '')}", "ok")
        return True
    if arg in ("start", "on", "metrics", ""):
        os.makedirs(RECORD_DIR, exist_ok=True)
        CHAT["record_path"] = os.path.join(
            RECORD_DIR, f"rec_{datetime.now():%Y%m%d_%H%M%S}.jsonl")
        CHAT["recording"] = True
        CHAT["record_n"] = 0
        notify(f"recording metrics → {os.path.basename(CHAT['record_path'])}", "info")
        return True
    notify("usage: /record [start|stop]", "warn")
    return True


def _record_tick():
    """Append one sample while recording (called from slow poll loop)."""
    if not CHAT["recording"] or not CHAT["record_path"]:
        return
    try:
        with open(CHAT["record_path"], "a") as f:
            f.write(json.dumps(_capture_metrics()) + "\n")
        CHAT["record_n"] += 1
    except Exception:
        CHAT["recording"] = False


def cmd_replay(arg):
    """§104 /replay N — open turn N in the inspector; /replay metrics lists recordings."""
    if arg == "metrics":
        try:
            files = sorted(os.listdir(RECORD_DIR))[-5:]
        except Exception:
            files = []
        if not files:
            notify("no recordings yet — /record start", "warn")
        else:
            notify("recordings: " + ", ".join(files), "info")
        return True
    turns = STATE.perf.get("turns") or []
    if not turns:
        notify("no turns recorded yet", "warn")
        return True
    try:
        idx = int(arg) - 1 if arg else len(turns) - 1
    except ValueError:
        notify("usage: /replay <turn#> | /replay metrics", "warn")
        return True
    if not (0 <= idx < len(turns)):
        notify(f"turn {arg} out of range (1–{len(turns)})", "warn")
        return True
    CHAT["turn_sel"] = idx
    CHAT["focus"] = "turn"
    notify(f"replaying turn #{idx + 1}/{len(turns)}", "info")
    return True


# ════════════════════════════════════════════════════════════
# §39 RESPONSIVE LAYOUT + §200 screen assembly
# ════════════════════════════════════════════════════════════

# §38 panel collapsing — per-layout column content, so a collapsed side
# can be swapped for a thin rail without duplicating the 5 layout bodies.
_COL_LEFT = {
    "voice": lambda: [
        Layout(make_live_asr(), name="asr"),
        Layout(make_wake_panel(), name="wake", size=7),
        Layout(make_tts_panel(), name="tts", size=8),
    ],
    "debug": lambda: [
        Layout(make_turn_inspector(), name="turn"),
        Layout(make_latency_stats(), name="lat", size=7),
    ],
    "performance": lambda: [
        Layout(make_gpu_panel(), name="gpu"),
        Layout(make_system_left(), name="sys"),
    ],
    "minimal": lambda: [
        Layout(make_system_left(), name="sys"),
        Layout(make_services_panel(), name="svc", size=8),
    ],
    "default": lambda: [
        Layout(make_gpu_panel(), name="gpu"),
        Layout(make_latency_stats(), name="lat", size=7),
        Layout(make_services_panel(), name="svc", size=8),
        Layout(make_system_left(), name="sys", size=10),
        Layout(make_memory_panel(), name="sess", size=11),
    ],
    # §112 contextual — same panels, emphasis follows the pipeline stage
    "auto": lambda: [
        Layout(make_gpu_panel(), name="gpu"),
        Layout(make_latency_stats(), name="lat", size=7),
        Layout(make_services_panel(), name="svc", size=8),
        Layout(make_system_left(), name="sys", size=10),
        Layout(make_memory_panel(), name="sess", size=11),
    ],
}
def _ctx_center():
    """§112 contextual layout — center emphasis follows the active stage.

    IDLE/MIC  → balanced (ASR + wake + response)
    ASR       → live ASR grows, wake shrinks
    LLM       → response grows (streaming), ASR/wake shrink
    SPEAK     → response grows, TTS-relevant stays visible
    """
    stage = STATE.stage_now()
    if stage == "ASR":
        return [
            Layout(make_live_asr(), name="asr", size=13),
            Layout(make_wake_panel(), name="wake", size=5),
            Layout(make_response_panel(), name="resp"),
        ]
    if stage in ("LLM", "SPEAK"):
        return [
            Layout(make_live_asr(), name="asr", size=6),
            Layout(make_wake_panel(), name="wake", size=5),
            Layout(make_response_panel(), name="resp"),
        ]
    # MIC / VERIFY / idle → balanced default
    return [
        Layout(make_live_asr(), name="asr", size=9),
        Layout(make_wake_panel(), name="wake", size=7),
        Layout(make_response_panel(), name="resp"),
    ]


_COL_CENTER = {
    "voice": lambda: [
        Layout(make_response_panel(), name="resp"),
        Layout(make_latency_stats(), name="lat", size=7),
    ],
    "debug": lambda: [
        Layout(make_session_timeline(), name="timeline"),
        Layout(make_activity_panel(), name="act"),
    ],
    "performance": lambda: [
        Layout(make_latency_stats(), name="lat", size=7),
        Layout(make_turn_inspector(), name="turn"),
    ],
    "minimal": lambda: [
        Layout(make_live_asr(), name="asr", size=9),
        Layout(make_response_panel(), name="resp"),
    ],
    "default": lambda: [
        Layout(make_live_asr(), name="asr", size=9),
        Layout(make_wake_panel(), name="wake", size=7),
        Layout(make_response_panel(), name="resp"),
    ],
    # §112 contextual — center emphasis follows the active pipeline stage
    "auto": lambda: _ctx_center(),
}
_COL_RIGHT = {
    "voice": lambda: [
        Layout(make_gpu_panel(), name="gpu", size=9),
        Layout(make_activity_panel(), name="act"),
    ],
    "debug": lambda: [
        Layout(make_services_panel(), name="svc", size=8),
        Layout(make_gpu_panel(), name="gpu"),
    ],
    "performance": lambda: [
        Layout(make_tts_panel(), name="tts", size=8),
        Layout(make_session_timeline(), name="timeline"),
    ],
    "minimal": lambda: [
        Layout(make_activity_panel(), name="act"),
    ],
    "default": lambda: [
        Layout(make_tts_panel(), name="tts", size=8),
        Layout(make_activity_panel(), name="act"),
    ],
}


def _fill_left(layout, lo):
    layout["left"].split_column(*_COL_LEFT.get(lo, _COL_LEFT["default"])())


def _fill_center(layout, lo):
    layout["center"].split_column(*_COL_CENTER.get(lo, _COL_CENTER["default"])())


def _fill_right(layout, lo):
    layout["right"].split_column(*_COL_RIGHT.get(lo, _COL_RIGHT["default"])())


def _rail(glyph):
    """§38 thin vertical rail shown where a column is collapsed."""
    t = Text(justify="center")
    t.append(glyph if UNICODE_OK else "|", style=f"bold {T['dim']}")
    return Panel(t, border_style=T["border"], box=pbox(), padding=(0, 0),
                 width=3)


def _build_base(console):
    width, height = console.size
    mode = STATE.mode

    # §36/§37 FOCUS MODE — one widget fullscreen, Esc returns
    if CHAT["focus"]:
        view = make_focus_view(width, height)
        if view:
            layout = Layout()
            layout.split_column(
                Layout(make_topbar(width), name="top", size=3),
                Layout(view, name="focus"),
                Layout(make_input(), name="input", size=1),
                Layout(make_footer(), name="footer", size=1),
            )
            return layout
        CHAT["focus"] = None  # invalid panel — fall through

    # §43 COMMAND PALETTE — centered overlay replaces the body
    if CHAT["palette_open"]:
        layout = Layout()
        layout.split_column(
            Layout(make_topbar(width), name="top", size=3),
            Layout(name="pal"),
            Layout(make_input(), name="input", size=1),
            Layout(make_footer(), name="footer", size=1),
        )
        layout["pal"].split_row(
            Layout(name="l"),
            Layout(Align.center(make_palette(width), vertical="middle"),
                   name="center", ratio=2),
            Layout(name="r"),
        )
        return layout

    # §94/§45 SEARCH OVERLAY — centered modal replaces the body
    if CHAT["search_open"]:
        layout = Layout()
        layout.split_column(
            Layout(make_topbar(width), name="top", size=3),
            Layout(name="srch"),
            Layout(make_input(), name="input", size=1),
            Layout(make_footer(), name="footer", size=1),
        )
        layout["srch"].split_row(
            Layout(name="l"),
            Layout(Align.center(make_search_overlay(width), vertical="middle"),
                   name="center", ratio=2),
            Layout(name="r"),
        )
        return layout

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

    _rows = [
        Layout(make_topbar(width), name="top", size=3),
        Layout(Panel(make_pipeline_strip(), border_style=T["border"],
                     box=box.SQUARE, padding=0), name="pipe", size=3),
        Layout(name="body"),
        Layout(make_perf_strip(width), name="perf", size=1),
        Layout(make_input(), name="input", size=1),
    ]
    if CHAT["action_bar"]:                      # §157 quick action bar
        _rows.append(Layout(make_action_bar(), name="actions", size=1))
    _rows.append(Layout(make_footer(), name="footer", size=1))
    layout.split_column(*_rows)

    # 3-column main (§200): SYSTEM | CURRENT INTERACTION | ACTIVITY
    if width >= 180:
        lr, cr, rr = 11, 14, 12   # expanded
    elif width >= 140:
        lr, cr, rr = 10, 14, 12   # wide
    else:
        lr, cr, rr = 10, 13, 11   # normal

    lo = CHAT["layout"]
    # §128 resolution auto-profile — per-size-bucket layout overrides the
    # global default when the user has picked one for this bucket
    if UI["auto_profile"]:
        bucket = size_bucket(width)
        prof = UI["size_profiles"].get(bucket)
        if prof in LAYOUTS:
            lo = prof
    # §38 panel collapsing — collapsed side becomes a thin rail, ratio → center
    cl, cr_collapse = CHAT["col_left"], CHAT["col_right"]
    if cl and cr_collapse:
        layout["body"].split_row(
            Layout(_rail("▶"), name="left", size=3),
            Layout(name="center", ratio=1),
            Layout(_rail("◀"), name="right", size=3),
        )
    elif cl:
        layout["body"].split_row(
            Layout(_rail("▶"), name="left", size=3),
            Layout(name="center", ratio=cr + lr),
            Layout(name="right", ratio=rr),
        )
    elif cr_collapse:
        layout["body"].split_row(
            Layout(name="left", ratio=lr),
            Layout(name="center", ratio=cr + rr),
            Layout(_rail("◀"), name="right", size=3),
        )
    else:
        layout["body"].split_row(
            Layout(name="left", ratio=lr),
            Layout(name="center", ratio=cr),
            Layout(name="right", ratio=rr),
        )
    if cl:
        _fill_center(layout, lo)
        if not cr_collapse:
            _fill_right(layout, lo)
        return layout
    if cr_collapse:
        _fill_left(layout, lo)
        _fill_center(layout, lo)
        return layout
    if lo == "voice":
        _fill_left(layout, lo)
        _fill_center(layout, lo)
        _fill_right(layout, lo)
    elif lo == "debug":
        _fill_left(layout, lo)
        _fill_center(layout, lo)
        _fill_right(layout, lo)
    elif lo == "performance":
        _fill_left(layout, lo)
        _fill_center(layout, lo)
        _fill_right(layout, lo)
    elif lo == "minimal":
        _fill_left(layout, lo)
        _fill_center(layout, lo)
        _fill_right(layout, lo)
    else:
        # default + auto (§112 contextual) — .get() falls back to default
        _fill_left(layout, lo)
        _fill_center(layout, lo)
        _fill_right(layout, lo)
    return layout


def build_dashboard(console):
    """Assemble the frame; §35/§148 F12 debug overlay docks on the right."""
    base = _build_base(console)
    # §168 session lock — dim banner over the live dashboard
    if CHAT["locked"]:
        width, _h = console.size
        banner = Panel(
            Text.assemble(
                Text(" 🔒 SESSION LOCKED ", style=f"bold {T['warning']}"),
                Text("  services keep running · Ctrl+L to unlock", style=T["dim"])),
            border_style=T["warning"], box=pbox(), width=min(56, width - 4))
        root = Layout()
        root.split_column(
            Layout(name="main"),
            Layout(Align.center(banner), name="lock", size=3),
        )
        root["main"].update(base)
        return root
    if not CHAT["debug_overlay"]:
        return base
    width, _h = console.size
    if width < 110:
        return base  # too narrow to dock — skip overlay
    root = Layout()
    root.split_row(
        Layout(base, name="main"),
        Layout(make_debug_overlay(), name="dbg", size=32),
    )
    return root


# ════════════════════════════════════════════════════════════
# INPUT THREAD (raw mode; v1 machinery + §44 slash commands)
# ════════════════════════════════════════════════════════════

HELP_TEXT = ("commands: /q mute · /persona moonlight|zero_two · /theme "
             + "|".join(THEMES) + " · /layout " + "|".join(LAYOUTS)
             + " · /doctor · /summary · /restart <svc> · "
             "/export · /bugreport · /clear · /health · /help · Ctrl+P palette · F11 snap · F12 debug")


def copy_to_clipboard(text):
    """§140 copy support — OSC 52 (foot/kitty native), wl-copy fallback."""
    import base64
    try:
        payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
        if sys.stdout.isatty():
            sys.stdout.write(f"\x1b]52;c;{payload}\x07")
            sys.stdout.flush()
            return True
    except Exception:
        pass
    try:
        subprocess.run(["wl-copy", text], timeout=3,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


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
        return active
    spawn_task(f"restart {target}", _w)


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
    # §107 command safety — pending confirmation for destructive actions
    if CHAT.get("confirm"):
        pending, prompt = CHAT["confirm"]
        CHAT["confirm"] = None
        if text.strip().lower() in ("y", "yes"):
            CHAT["confirmed"] = pending   # one-shot bypass for the re-dispatch
            notify(f"confirmed: {prompt}", "warn")
            return handle_command(pending)
        notify("cancelled", "info")
        return True
    # §154 command aliases — power-user shortcuts expanded before dispatch
    ALIASES = {"r": "restart", "m": "mute", "s": "summary",
               "g": "gpu", "l": "logs"}
    parts = text[1:].strip().split(None, 1)
    cmd = parts[0].lower() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""
    # §155 macro recording — capture every command except /macro itself
    if CHAT["macro_rec"] and cmd != "macro":
        CHAT["macro_buf"].append(text)
    if cmd in ALIASES:
        cmd = ALIASES[cmd]
    if cmd == "gpu":
        _set_focus("gpu")
        return True
    if cmd == "logs":
        _set_focus("act")
        return True
    if cmd in ("q", "mute", "unmute"):
        CHAT["speak"] = not CHAT["speak"]
        notify(f"mic {'unmuted' if CHAT['speak'] else 'muted'}", "ok")
        return True
    if cmd == "privacy":
        CHAT["privacy"] = not CHAT["privacy"]
        notify(f"privacy mode {'ON — transcripts masked' if CHAT['privacy'] else 'off'}",
               "ok" if CHAT["privacy"] else "info")
        return True
    if cmd == "persona" and arg in ("moonlight", "zero_two", "nebula"):
        CHAT["persona"] = arg
        notify(f"persona → {arg}", "ok")
        return True
    if cmd == "theme":
        name = arg or "moonlight"
        if name == "preview":
            # §194 theme preview — focused panel showing every palette, no switch
            CHAT["focus"] = "themeprev"
            FOCUS_PANELS["themeprev"] = ("THEME PREVIEW", make_theme_preview)
            return True
        if name in THEMES:
            global T, THEME_NAME
            THEME_NAME = name
            T = THEMES[name]
            if UI["high_contrast"]:
                T = _high_contrast(T)
            os.makedirs(os.path.dirname(THEME_FILE), exist_ok=True)
            with open(THEME_FILE, "w") as f:
                f.write(name)
            notify(f"theme → {name}", "ok")
        else:
            notify(f"unknown theme '{name}' — try: {', '.join(THEMES)}", "warn")
        return True
    if cmd == "profile":
        # §127 profile system — apply a named bundle of layout/density/theme
        name = arg or ""
        if not name:
            cur = UI["profile"]
            opts = "  ".join(f"[{p}]" if p == cur else p for p in PROFILES)
            notify(f"profile: {opts}", "info")
            return True
        if name not in PROFILES:
            notify(f"unknown profile '{name}' — try: {', '.join(PROFILES)}", "warn")
            return True
        prof = PROFILES[name]
        if prof["layout"] in LAYOUTS:
            CHAT["layout"] = prof["layout"]
            save_layout_name(prof["layout"])
        if prof["density"] in ("compact", "normal", "spacious"):
            UI["density"] = prof["density"]
        if prof.get("theme") in THEMES:
            THEME_NAME = prof["theme"]
            T = THEMES[prof["theme"]]
            if UI["high_contrast"]:
                T = _high_contrast(T)
            try:
                os.makedirs(os.path.dirname(THEME_FILE), exist_ok=True)
                with open(THEME_FILE, "w") as f:
                    f.write(prof["theme"])
            except Exception:
                pass
        UI["profile"] = name
        save_ui()
        notify(f"profile → {name} ({prof['layout']}/{prof['density']})", "ok")
        return True
    if cmd == "retention":
        # §187 chat retention control — live|session|persistent
        mode = arg.lower() if arg else ""
        if mode in ("live", "session", "persistent"):
            UI["chat_retention"] = mode
            save_ui()
            notify(f"chat retention → {mode}", "ok")
        else:
            notify(f"retention is '{UI['chat_retention']}' — set: live|session|persistent", "info")
        return True
    if cmd == "layout":
        name = arg or "default"
        if name in LAYOUTS:
            CHAT["layout"] = name
            save_layout_name(name)
            # §128 learn this choice for the current terminal-size bucket
            try:
                w = os.get_terminal_size().columns
            except OSError:
                w = 120
            UI["size_profiles"][size_bucket(w)] = name
            save_ui()
            notify(f"layout → {name} (saved for {size_bucket(w)} terminals)", "ok")
        else:
            notify(f"unknown layout '{name}' — try: {', '.join(LAYOUTS)}", "warn")
        return True
    if cmd == "autoprofile":
        # §128 toggle resolution auto-profile
        UI["auto_profile"] = not UI["auto_profile"]
        save_ui()
        notify(f"auto-profile {'ON' if UI['auto_profile'] else 'off'}", "ok")
        return True
    if cmd == "loglevel":
        # §175 log level control — filter activity panel events
        lvl = arg.lower() if arg else ""
        if lvl in ("error", "warn", "info", "debug"):
            UI["log_level"] = lvl
            save_ui()
            notify(f"log level → {lvl}", "ok")
        else:
            notify(f"log level is '{UI['log_level']}' — set: error|warn|info|debug", "info")
        return True
    if cmd == "filter":
        # §33 event category filter for the activity panel
        c = arg.lower() if arg else ""
        if c in ("all", "audio", "llm", "tts", "system"):
            UI["event_filter"] = c
            save_ui()
            notify(f"event filter → {c}", "ok")
        else:
            notify(f"event filter is '{UI.get('event_filter', 'all')}' — set: all|audio|llm|tts|system", "info")
        return True
    if cmd == "log":
        # §34 log stream — open the full-history panel
        _set_focus("log")
        return True
    if cmd == "logsearch":
        # §34 search inside the log stream
        global LOG_QUERY, LOG_SCROLL, LOG_FOLLOW
        LOG_QUERY = arg or ""
        LOG_SCROLL = 0
        _set_focus("log")
        notify(f"log search: '{LOG_QUERY}'" if LOG_QUERY else "log search cleared", "info")
        return True
    if cmd == "safemode":
        # §198 safe terminal mode — ASCII borders/symbols, no mouse/sync
        UI["safe_mode"] = not UI["safe_mode"]
        save_ui()
        if UI["safe_mode"]:
            os.environ["STARLIGHT_TUI_ASCII"] = "1"
            UI["mouse"] = False
        else:
            os.environ.pop("STARLIGHT_TUI_ASCII", None)
        notify(f"safe mode {'ON — restart TUI to apply ASCII' if UI['safe_mode'] else 'off'}", "ok")
        return True
    if cmd == "reload":
        # §193 service reload — graceful reload with visual confirmation
        target = arg or ""
        valid = {"asr": "starlight-asr", "tts": "moonlight-tts",
                 "llm": "starlight-llm", "voice": "starlight-voice-loop"}
        unit = valid.get(target)
        if not unit:
            notify(f"reload: unknown '{target}' — try asr|tts|llm|voice", "warn")
            return True
        notify(f"reloading {unit}…", "info")

        def _w():
            r = _run(f"systemctl --user reload {unit} 2>/dev/null || "
                     f"systemctl --user restart {unit}", timeout=30)
            active = _run(f"systemctl --user is-active {unit}") == "active"
            notify(f"{unit}: {'reloaded ✓' if active else 'FAILED'}",
                   "ok" if active else "error")
            return active
        spawn_task(f"reload {unit}", _w)
        return True
    if cmd == "snapshot":
        take_snapshot(arg or "manual")
        return True
    if cmd == "baseline":
        save_baseline()
        return True
    if cmd == "record":
        return cmd_record(arg)
    if cmd == "replay":
        return cmd_replay(arg)
    if cmd == "contrast":
        UI["high_contrast"] = not UI["high_contrast"]
        T = _high_contrast(THEMES[THEME_NAME]) if UI["high_contrast"] else THEMES[THEME_NAME]
        save_ui()
        notify(f"high contrast {'ON' if UI['high_contrast'] else 'off'}", "ok")
        return True
    if cmd == "motion":
        UI["reduced_motion"] = not UI["reduced_motion"]
        save_ui()
        notify(f"reduced motion {'ON' if UI['reduced_motion'] else 'off'}", "ok")
        return True
    if cmd == "animation":
        # §195 animation level — off|subtle|full
        lvl = arg or "subtle"
        if lvl in ("off", "subtle", "full"):
            UI["animation"] = lvl
            save_ui()
            notify(f"animation → {lvl}", "ok")
        else:
            notify("animation: try off|subtle|full", "warn")
        return True
    if cmd == "borderless":
        # §55 borderless mode — minimal chrome, no panel boxes
        UI["borderless"] = not UI["borderless"]
        save_ui()
        notify(f"borderless {'ON' if UI['borderless'] else 'off'}", "ok")
        return True
    if cmd == "density":
        d = arg or "normal"
        if d in ("compact", "normal", "spacious"):
            UI["density"] = d
            save_ui()
            notify(f"density → {d}", "ok")
        else:
            notify("density: compact | normal | spacious", "warn")
        return True
    if cmd == "mouse":
        UI["mouse"] = not UI["mouse"]
        save_ui()
        if sys.stdin.isatty():
            sys.stdout.write("\x1b[?1000h\x1b[?1006h" if UI["mouse"]
                             else "\x1b[?1000l\x1b[?1006l")
            sys.stdout.flush()
        notify(f"mouse {'ON — click panels, wheel scrolls' if UI['mouse'] else 'off'}",
               "ok" if UI["mouse"] else "info")
        return True
    if cmd == "clear":
        # §107 destructive — confirm unless already confirmed
        if CHAT.get("confirmed") == text:
            CHAT["confirmed"] = None
        else:
            CHAT["confirm"] = (text, "clear chat + notifications?")
            notify("clear chat + notifications? [y/n]", "warn")
            return True
        CHAT["log"].clear()
        NOTIFY.clear()
        return True
    if cmd == "health":
        level, reasons = STATE.health()
        notify(f"health: {level} {'; '.join(reasons)[:60]}",
               "ok" if level == "NOMINAL" else "warn")
        return True
    if cmd == "copy":
        # §140 — /copy chat|last|metrics → clipboard (OSC 52 / wl-copy)
        what = arg or "last"
        if what == "chat":
            text = "\n".join(f"{m.get('who','?')}: {m.get('text','')}"
                             for m in CHAT["log"])
        elif what == "metrics":
            turns = STATE.perf.get("turns", []) if isinstance(STATE.perf, dict) else []
            text = json.dumps(turns[-10:], indent=1, default=str)
        else:  # last response
            text = CHAT.get("response_stream") or ""
            if not text and CHAT["log"]:
                text = CHAT["log"][-1].get("text", "")
        if not text:
            notify("nothing to copy", "warn")
            return True
        ok = copy_to_clipboard(text)
        notify(f"copied {len(text)} chars" if ok else "copy failed",
               "ok" if ok else "error")
        return True
    if cmd == "config":
        # §191 config validation — show persisted-config status
        validate_config()
        for name, ok, detail in CONFIG_STATUS:
            notify(f"  {name}: {'✓' if ok else '✕'} {detail}",
                   "ok" if ok else "error")
        bad = sum(1 for _, ok, _ in CONFIG_STATUS if not ok)
        notify(f"config: {'✓ all valid' if not bad else f'▲ {bad} error(s)'}",
               "ok" if not bad else "warn")
        return True
    if cmd == "doctor":
        run_doctor()
        return True
    if cmd == "summary":
        # §64 session summary — shown as focused panel
        CHAT["focus"] = "summary"
        FOCUS_PANELS["summary"] = ("SESSION SUMMARY", make_summary)
        return True
    if cmd == "restart":
        # §107 destructive — 'restart all' needs confirmation
        if arg == "all" and CHAT.get("confirmed") != text:
            CHAT["confirm"] = (text, "restart ALL services?")
            notify("restart ALL services? [y/n]", "warn")
            return True
        CHAT["confirmed"] = None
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
    if cmd == "macro":
        # §155 — /macro <name> start · /macro stop · /macro <name> run · /macro list
        if not arg:
            names = ", ".join(MACROS) if MACROS else "none"
            notify(f"macros: {names} — /macro <name> | stop | list", "info")
            return True
        if arg == "stop":
            if CHAT["macro_rec"]:
                MACROS[CHAT["macro_rec"]] = list(CHAT["macro_buf"])
                save_macros()
                notify(f"macro '{CHAT['macro_rec']}' saved "
                       f"({len(CHAT['macro_buf'])} cmds)", "ok")
                CHAT["macro_rec"], CHAT["macro_buf"] = None, []
            else:
                notify("not recording", "warn")
            return True
        if arg == "list":
            for n, steps in MACROS.items():
                notify(f"  {n}: {' → '.join(steps)[:70]}", "info")
            return True
        if arg in MACROS and not CHAT["macro_rec"]:
            notify(f"running macro '{arg}' ({len(MACROS[arg])} cmds)", "info")
            for step in MACROS[arg]:
                handle_command(step)
            return True
        if CHAT["macro_rec"]:
            notify(f"already recording '{CHAT['macro_rec']}' — /macro stop", "warn")
            return True
        CHAT["macro_rec"], CHAT["macro_buf"] = arg, []
        notify(f"recording macro '{arg}' — run commands, then /macro stop", "ok")
        return True
    if cmd == "fav":
        # §156 — /fav <command> pin · /fav list · /fav rm <command>
        if not arg or arg == "list":
            favs = ", ".join(FAVORITES) if FAVORITES else "none"
            notify(f"favorites: {favs}", "info")
            return True
        if arg.startswith("rm "):
            target = arg[3:].strip()
            if target in FAVORITES:
                FAVORITES.remove(target)
                save_macros()
                notify(f"unpinned '{target}'", "ok")
            else:
                notify(f"'{target}' not pinned", "warn")
            return True
        if arg not in FAVORITES:
            FAVORITES.append(arg)
            save_macros()
        notify(f"pinned '{arg}' — see palette FAVORITES group", "ok")
        return True
    notify(f"unknown command /{cmd} — /help", "warn")
    return True


def _drain_escape(fd):
    """Consume a full escape sequence (arrows/mouse/fn) so it never leaks
    garbage into the input buffer. (kept from v1)"""
    import select
    seq = ["\x1b"]
    for _ in range(24):   # 24: long enough for SGR mouse \x1b[<btn;x;yM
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

            # ── §168 SESSION LOCK — only Ctrl+L unlocks, Ctrl+C quits ──
            if CHAT["locked"]:
                if ch == "\x0c":
                    CHAT["locked"] = False
                    notify("session unlocked", "ok")
                elif ch == "\x03":
                    raise KeyboardInterrupt
                continue

            # ── §43 COMMAND PALETTE MODE ──────────────────
            if CHAT["palette_open"]:
                if ch == "\x1b":
                    seq = _drain_escape(fd)
                    if seq == "\x1b[A":      # up
                        CHAT["palette_sel"] = max(0, CHAT["palette_sel"] - 1)
                    elif seq == "\x1b[B":    # down
                        CHAT["palette_sel"] = min(len(palette_results()) - 1,
                                                  CHAT["palette_sel"] + 1)
                    elif seq == "\x1b[5~":   # §new PgUp — page up
                        CHAT["palette_sel"] = max(
                            0, CHAT["palette_sel"] - 12)
                    elif seq == "\x1b[6~":   # §new PgDn — page down
                        CHAT["palette_sel"] = min(
                            len(palette_results()) - 1,
                            CHAT["palette_sel"] + 12)
                    elif seq == "\x1b[H":    # §new Home → first
                        CHAT["palette_sel"] = 0
                    elif seq in ("\x1b[F", "\x1bOF"):   # §new End → last
                        CHAT["palette_sel"] = max(0,
                                                  len(palette_results()) - 1)
                    elif seq == "\x1b":      # bare Esc → close
                        CHAT["palette_open"] = False
                        CHAT["palette_query"] = ""
                        CHAT["palette_sel"] = 0
                        CHAT["palette_scroll"] = 0
                    continue
                if ch in ("\r", "\n"):       # run selected
                    res = palette_results()
                    if res:
                        sel = min(CHAT["palette_sel"], len(res) - 1)
                        _lbl, _grp, act, _pos = res[sel]
                        CHAT["palette_open"] = False
                        CHAT["palette_query"] = ""
                        CHAT["palette_sel"] = 0
                        CHAT["palette_scroll"] = 0
                        # §new remember for RECENTS pinning
                        if _lbl in CHAT["palette_recents"]:
                            CHAT["palette_recents"].remove(_lbl)
                        CHAT["palette_recents"].appendleft(_lbl)
                        act()
                    continue
                if ch == "\x7f" or ch == "\x08":   # backspace
                    CHAT["palette_query"] = CHAT["palette_query"][:-1]
                    CHAT["palette_sel"] = 0
                    CHAT["palette_scroll"] = 0
                    continue
                if ch == "\x10":             # Ctrl+P toggles off
                    CHAT["palette_open"] = False
                    CHAT["palette_query"] = ""
                    CHAT["palette_scroll"] = 0
                    continue
                if ch == "\x03":
                    raise KeyboardInterrupt
                if ch.isprintable():
                    CHAT["palette_query"] += ch
                    CHAT["palette_sel"] = 0
                    CHAT["palette_scroll"] = 0
                continue

            # ── §94/§45 SEARCH OVERLAY MODE ───────────────
            if CHAT["search_open"]:
                if ch == "\x1b":
                    seq = _drain_escape(fd)
                    if seq == "\x1b[A":      # up
                        CHAT["search_sel"] = max(0, CHAT["search_sel"] - 1)
                    elif seq == "\x1b[B":    # down
                        CHAT["search_sel"] = min(len(search_results()) - 1,
                                                 CHAT["search_sel"] + 1)
                    elif seq == "\x1b":      # bare Esc → close
                        CHAT["search_open"] = False
                        CHAT["search_query"] = ""
                        CHAT["search_sel"] = 0
                    continue
                if ch in ("\r", "\n"):       # load selected history entry
                    res = search_results()
                    if res:
                        sel = min(CHAT["search_sel"], len(res) - 1)
                        _src, _txt, act = res[sel]
                        if act[0] == "hist":
                            CHAT["buffer"] = act[1]
                        CHAT["search_open"] = False
                        CHAT["search_query"] = ""
                        CHAT["search_sel"] = 0
                    continue
                if ch == "\x7f" or ch == "\x08":   # backspace
                    CHAT["search_query"] = CHAT["search_query"][:-1]
                    CHAT["search_sel"] = 0
                    continue
                if ch == "\x03":
                    raise KeyboardInterrupt
                if ch.isprintable():
                    CHAT["search_query"] += ch
                    CHAT["search_sel"] = 0
                continue

            # ── NORMAL MODE ───────────────────────────────
            if ch == "\x10":                 # Ctrl+P → open palette
                CHAT["palette_open"] = True
                CHAT["palette_query"] = ""
                CHAT["palette_sel"] = 0
                continue
            if ch == "\x06":                 # Ctrl+F → §94 unified search
                CHAT["search_open"] = True
                CHAT["search_mode"] = "all"
                CHAT["search_query"] = ""
                CHAT["search_sel"] = 0
                continue
            if ch == "\x12":                 # Ctrl+R → §45 history search
                CHAT["search_open"] = True
                CHAT["search_mode"] = "history"
                CHAT["search_query"] = ""
                CHAT["search_sel"] = 0
                continue
            if ch == "\x0c":                 # Ctrl+L → §168 session lock
                CHAT["locked"] = True
                notify("session locked — Ctrl+L to unlock", "warn")
                continue
            if ch == "\x1b":
                seq = _drain_escape(fd)
                # §48 mouse — SGR 1006 click/wheel events
                mev = _parse_mouse(seq) if UI["mouse"] else None
                if mev:
                    _handle_mouse(*mev)
                    continue
                if seq == "\x1b":            # bare Esc → exit focus mode
                    if CHAT["focus"]:
                        CHAT["focus"] = None
                    continue
                if seq == "\x1b[24~":        # F12 → §35/§148 debug overlay
                    _toggle_debug()
                    continue
                if seq == "\x1b[23~":        # F11 → §188 performance snapshot
                    take_snapshot("F11")
                    continue
                if seq == "\x1b[20~":        # F9 → §96 toast history
                    _set_focus("toasts")
                    continue
                if seq == "\x1b[21~":        # F10 → §110 job center
                    _set_focus("jobs")
                    continue
                if seq in FKEY_WORKSPACE:    # F1–F8 → §42 workspaces
                    _set_focus(FKEY_WORKSPACE[seq])
                    continue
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
                # §37 Tab cycles focus panels (when input buffer empty);
                # otherwise §45 tab completion for slash commands
                buf = CHAT["buffer"]
                if not buf:
                    cur = CHAT["focus"]
                    order = FOCUS_ORDER
                    if cur in order:
                        nxt = order[(order.index(cur) + 1) % len(order)]
                    else:
                        nxt = order[CHAT["panel_sel"] % len(order)]
                        CHAT["panel_sel"] += 1
                    _set_focus(nxt)
                    continue
                if buf.startswith("/"):
                    # §46 autocomplete — full command set + subcommands
                    cmds = ["/q", "/privacy", "/persona", "/theme", "/layout",
                            "/doctor", "/summary", "/restart", "/export",
                            "/bugreport", "/clear", "/health", "/help",
                            "/snapshot", "/baseline", "/record", "/replay",
                            "/contrast", "/motion", "/density", "/mouse",
                            "/config", "/copy", "/fav", "/macro", "/logs",
                            "/gpu", "/loglevel", "/safemode", "/autoprofile",
                            "/reload", "/animation", "/borderless", "/profile",
                            "/filter", "/log", "/logsearch"]
                    parts = buf.split()
                    if len(parts) == 1 and not buf.endswith(" "):
                        # completing the command word
                        matches = [c for c in cmds if c.startswith(buf)]
                        if len(matches) == 1:
                            CHAT["buffer"] = matches[0] + " "
                        elif matches:
                            notify("  ".join(matches[:8]), "info")
                    elif parts and parts[0] == "/restart":
                        # §46 subcommand completion for /restart
                        subs = ["asr", "tts", "llm", "voice", "all"]
                        prefix = parts[1] if len(parts) > 1 else ""
                        sm = [s for s in subs if s.startswith(prefix)]
                        if len(sm) == 1:
                            CHAT["buffer"] = "/restart " + sm[0]
                        elif sm:
                            notify("  ".join(sm), "info")
                    elif parts and parts[0] == "/theme":
                        subs = list(THEMES) + ["preview"]
                        prefix = parts[1] if len(parts) > 1 else ""
                        sm = [s for s in subs if s.startswith(prefix)]
                        if len(sm) == 1:
                            CHAT["buffer"] = "/theme " + sm[0]
                        elif sm:
                            notify("  ".join(sm), "info")
                    elif parts and parts[0] == "/layout":
                        prefix = parts[1] if len(parts) > 1 else ""
                        sm = [s for s in LAYOUTS if s.startswith(prefix)]
                        if len(sm) == 1:
                            CHAT["buffer"] = "/layout " + sm[0]
                        elif sm:
                            notify("  ".join(sm), "info")
                continue
            if ch in ("\r", "\n"):
                text = CHAT["buffer"].strip()
                CHAT["buffer"] = ""
                if not text:
                    continue
                save_history_entry(text)
                if CHAT.get("cmd_mode") and not text.startswith("/"):
                    # §106 COMMAND mode — plain text runs as a slash command
                    handle_command("/" + text)
                elif CHAT.get("confirm") or text.startswith("/"):
                    handle_command(text)   # §107 bare y/n answers a pending confirm
                else:
                    send_chat(text)
                continue
            if ch == "\x7f" or ch == "\x08":  # backspace
                CHAT["buffer"] = CHAT["buffer"][:-1]
                continue
            if ch == "\x03":  # Ctrl+C — §167 safe exit: first press warns,
                # second within 3s quits
                now = time.time()
                if now - CHAT.get("last_ctrl_c", 0) < 3:
                    raise KeyboardInterrupt
                CHAT["last_ctrl_c"] = now
                notify("press Ctrl+C again to quit", "warn")
                continue
            if ch == "\x15":  # Ctrl+U clear line
                CHAT["buffer"] = ""
                continue
            if ch == "\x00":  # Ctrl+Space → §106 toggle command/chat mode
                CHAT["cmd_mode"] = not CHAT["cmd_mode"]
                notify(f"mode → {'COMMAND' if CHAT['cmd_mode'] else 'CHAT'}", "info")
                continue
            # §157 quick action bar — ` toggles; number keys fire when bar
            # is visible and the input buffer is empty
            if ch == "`" and not CHAT["buffer"]:
                CHAT["action_bar"] = not CHAT["action_bar"]
                notify(f"action bar {'ON' if CHAT['action_bar'] else 'off'}", "info")
                continue
            if CHAT["action_bar"] and not CHAT["buffer"] and ch in "123456":
                for key, label, fn in ACTIONS:
                    if key == ch:
                        fn()
                        break
                continue
            # §38 panel collapsing — [ / ] collapse left / right column
            if ch == "[" and not CHAT["buffer"]:
                CHAT["col_left"] = not CHAT["col_left"]
                continue
            if ch == "]" and not CHAT["buffer"]:
                CHAT["col_right"] = not CHAT["col_right"]
                continue
            # §123 help overlay — ? opens focused help panel
            if ch == "?" and not CHAT["buffer"]:
                CHAT["focus"] = "help" if CHAT.get("focus") != "help" else None
                continue
            # §33 event category filter — f cycles all→audio→llm→tts→system
            if ch == "f" and not CHAT["buffer"]:
                _cats = ["all", "audio", "llm", "tts", "system"]
                cur = UI.get("event_filter", "all")
                UI["event_filter"] = _cats[(_cats.index(cur) + 1) % len(_cats)]
                save_ui()
                notify(f"event filter: {UI['event_filter']}", "info")
                continue
            # §34 log stream keys — active while the LOG STREAM panel is focused
            if CHAT.get("focus") == "log" and not CHAT["buffer"]:
                global LOG_FOLLOW, LOG_QUERY, LOG_SCROLL
                if ch == "p":
                    LOG_FOLLOW = not LOG_FOLLOW
                    notify(f"log stream {'following' if LOG_FOLLOW else 'paused'}", "info")
                    continue
                if ch == "j":  # scroll up (older)
                    LOG_SCROLL = max(0, LOG_SCROLL - 5)
                    LOG_FOLLOW = False
                    continue
                if ch == "k":  # scroll down (newer)
                    LOG_SCROLL = min(max(0, len(EVENT_LOG) - 14), LOG_SCROLL + 5)
                    if LOG_SCROLL >= len(EVENT_LOG) - 14:
                        LOG_FOLLOW = True
                    continue
                if ch == "n":  # search prompt in the input buffer
                    CHAT["buffer"] = "/logsearch "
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
        _record_tick()          # §105 metric recording
        check_regressions()     # §190 regression detection
        time.sleep(2.0)


def render_once(console):
    """Headless/test render of one frame (returns the captured text)."""
    STATE.poll_fast()
    STATE.poll_slow()
    with console.capture() as cap:
        console.print(build_dashboard(console))
    return cap.get()


def startup_diagnostic(console):
    """§65/§165 startup diagnostic — probe each subsystem, show a clean
    checklist, then transition into the dashboard. No wall of boot logs."""
    console.print(f"\n  [bold {T['primary']}]★ STARLIGHT VOICE[/]\n")
    checks = [
        ("GPU", lambda: STATE.gpu_util is not None or STATE.vram_used is not None),
        ("VRAM", lambda: STATE.vram_used is not None),
        ("ASR", lambda: STATE.svc_active("starlight-asr")),
        ("LLM", lambda: STATE.pipeline_ok()["llm"]),
        ("TTS", lambda: STATE.svc_active("moonlight-tts")),
        ("Voice Loop", lambda: STATE.svc_active("starlight-voice-loop")),
    ]
    ok_all = True
    for i, (name, probe) in enumerate(checks, 1):
        try:
            ok = bool(probe())
        except Exception:
            ok = False
        ok_all = ok_all and ok
        sym = SYM["complete"] if ok else SYM["error"]
        col = T["accent"] if ok else T["error"]
        console.print(f"  [{col}]{sym}[/] [{T['text']}]{name}[/]")
        time.sleep(0.08)
    console.print()
    if ok_all:
        console.print(f"  [bold {T['accent']}]ALL SYSTEMS READY[/]\n")
    else:
        console.print(f"  [bold {T['warning']}]▲ some services offline — "
                      f"dashboard will show status[/]\n")
    time.sleep(0.5)


def main():
    console = Console()
    console.clear()

    # give the pollers one beat to populate state before the diagnostic
    threading.Thread(target=_poll_fast_loop, daemon=True).start()
    threading.Thread(target=_poll_slow_loop, daemon=True).start()
    time.sleep(1.2)

    startup_diagnostic(console)

    interactive = sys.stdin.isatty()
    if interactive:
        threading.Thread(target=_input_thread, daemon=True).start()

    from rich.live import Live
    # §48 mouse — enable SGR (1006) + button-event tracking when supported
    if UI["mouse"] and interactive:
        sys.stdout.write("\x1b[?1000h\x1b[?1006h")
        sys.stdout.flush()
    try:
        with Live(build_dashboard(console), console=console,
                  refresh_per_second=7, screen=True) as live:
            while True:
                # §196 reduced motion → slower refresh cadence
                time.sleep(0.5 if UI["reduced_motion"] else 0.15)
                t0 = time.time()
                frame = build_dashboard(console)
                live.update(frame)
                if UI["mouse"]:
                    _rebuild_hitmap(frame)   # §48 click targets
                dt = (time.time() - t0) * 1000
                DEBUG["frames"] += 1
                DEBUG["last_frame_ms"] = dt
                DEBUG["render_ms"].append(dt)
                now = time.time()
                if now - DEBUG["fps_t0"] >= 2.0:
                    DEBUG["fps"] = DEBUG["frames"] / (now - DEBUG["fps_t0"])
                    DEBUG["frames"] = 0
                    DEBUG["fps_t0"] = now
    except KeyboardInterrupt:
        # §166 shutdown handling — save session, flush state, say goodbye
        if UI["mouse"] and interactive:
            sys.stdout.write("\x1b[?1000l\x1b[?1006l")  # §48 mouse off
            sys.stdout.flush()
        console.print(f"\n  [{T['dim']}]saving session…[/]")
        try:
            save_ui()
            save_layout_name(CHAT["layout"])
        except Exception:
            pass
        try:
            with open(HIST_FILE, "w") as f:
                for h in list(CHAT["history"])[-200:]:
                    f.write(h + "\n")
        except Exception:
            pass
        console.print(f"  [{T['dim']}]flushing logs… done[/]")
        console.print(f"  [{T['primary']}]★ GOODBYE — voice loop still running.[/]\n")


if __name__ == "__main__":
    main()
