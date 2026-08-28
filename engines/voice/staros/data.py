"""Data layer for Starlight OS.

One background thread polls every live source and publishes an
immutable-ish snapshot dict. The render loop only reads
`Poller.snapshot` — it never blocks on HTTP or subprocess.

Sources:
  engine  :8771  /status /toggles /resources /metrics   (the orchestrator)
  voice   :8760  /stats /perf /thinking /tts /last_result (live loop)
  systemd        unit states for the core services (throttled)
"""
import json
import subprocess
import threading
import time
import urllib.request
from collections import deque

ENGINE = "http://127.0.0.1:8771"
VOICE = "http://127.0.0.1:8760"

# The services the OS board tracks (unit -> display).
UNITS = [
    ("starlight-engine", "engine"),
    ("starlight-voice-loop", "voice"),
    ("starlight-asr", "asr"),
    ("moonlight-tts", "tts"),
    ("starlight-llm", "llm"),
    ("starlight-gpu-manager", "gpu-mgr"),
    ("moonlight-guardian", "guardian"),
]


def _get(url, timeout=1.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _unit_states():
    """Batch-query systemd for the tracked units. Returns {unit: state}."""
    names = [u + ".service" for u, _ in UNITS]
    try:
        out = subprocess.run(
            ["systemctl", "--user", "is-active", *names],
            capture_output=True, text=True, timeout=4,
        ).stdout.strip().splitlines()
        return {names[i]: (out[i].strip() if i < len(out) else "unknown")
                for i in range(len(names))}
    except Exception:
        return {}


def _system_vitals():
    """Host vitals from /proc: load, memory, CPU%. Cheap, no subprocess."""
    import os
    v = {}
    try:
        v["load1"] = os.getloadavg()[0]
        v["cpus"] = os.cpu_count() or 1
    except Exception:
        pass
    try:
        mem = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, val = line.split(":", 1)
                mem[k] = int(val.strip().split()[0])
        tot, avail = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
        if tot:
            v["mem_used_pct"] = round((tot - avail) / tot * 100)
            v["mem_used_gb"] = round((tot - avail) / 1024 / 1024, 1)
            v["mem_total_gb"] = round(tot / 1024 / 1024, 1)
    except Exception:
        pass
    return v


def _cpu_pct(prev):
    """CPU usage % since prev sample (two /proc/stat reads). Returns (pct, new)."""
    try:
        with open("/proc/stat") as f:
            parts = f.readline().split()[1:]
        nums = [int(x) for x in parts]
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums)
        if prev:
            dt = total - prev[0]
            di = idle - prev[1]
            if dt > 0:
                return round((1 - di / dt) * 100), (total, idle)
        return None, (total, idle)
    except Exception:
        return None, prev


class Poller:
    """Polls all sources on a background thread; exposes .snapshot."""

    def __init__(self, interval=0.5):
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self.snapshot = self._empty()
        self._unit_cache = {}
        self._unit_ts = 0.0
        self._cpu_prev = None
        # rolling histories for sparklines
        self.gpu_hist = []      # (util, temp, vram_used)
        self.rms_hist = []      # mic energy
        self._max_hist = 120

    def _empty(self):
        return {
            "ts": time.time(),
            "engine_up": False,
            "voice_up": False,
            "status": None,        # engine /status
            "metrics": None,       # engine /metrics (counters, uptime)
            "toggles": {},         # master.yaml toggles
            "providers": {},       # master.yaml providers
            "resources": None,     # engine /resources (gpu + engines)
            "stats": None,         # voice /stats
            "perf": None,          # voice /perf
            "thinking": None,      # voice /thinking
            "tts": None,           # voice /tts
            "last_result": None,   # voice /last_result
            "units": {},           # {unit: active/inactive/...}
            "system": {},          # host vitals: load, mem, cpu
            "gpu_hist": [],
            "rms_hist": [],
        }

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            self._poll()
            self._stop.wait(self.interval)

    def _poll(self):
        snap = self._empty()
        snap["ts"] = time.time()

        status = _get(f"{ENGINE}/status")
        if status:
            snap["engine_up"] = True
            snap["status"] = status

        tog = _get(f"{ENGINE}/toggles")
        if tog:
            snap["toggles"] = tog.get("toggles", {}) or {}
            snap["providers"] = tog.get("providers", {}) or {}

        snap["metrics"] = _get(f"{ENGINE}/metrics")

        res = _get(f"{ENGINE}/resources")
        if res:
            snap["resources"] = res
            g = res.get("gpu") or {}
            self.gpu_hist.append((g.get("util") or 0, g.get("temp") or 0,
                                  g.get("vram_used_mb") or 0))
            if len(self.gpu_hist) > self._max_hist:
                self.gpu_hist = self.gpu_hist[-self._max_hist:]

        # live voice loop (may be down — that's a valid state to show)
        stats = _get(f"{VOICE}/stats")
        if stats:
            snap["voice_up"] = True
            snap["stats"] = stats
            vad = (stats.get("vad") or {})
            self.rms_hist.append(vad.get("rms") or 0.0)
            if len(self.rms_hist) > self._max_hist:
                self.rms_hist = self.rms_hist[-self._max_hist:]
        snap["perf"] = _get(f"{VOICE}/perf")
        snap["thinking"] = _get(f"{VOICE}/thinking")
        snap["tts"] = _get(f"{VOICE}/tts")
        snap["last_result"] = _get(f"{VOICE}/last_result")

        # systemd units — throttle to ~2s (subprocess is slow)
        now = time.time()
        if now - self._unit_ts > 2.0 or not self._unit_cache:
            self._unit_cache = _unit_states()
            self._unit_ts = now
        snap["units"] = dict(self._unit_cache)

        # host vitals (cheap /proc reads)
        vit = _system_vitals()
        cpu, self._cpu_prev = _cpu_pct(self._cpu_prev)
        if cpu is not None:
            vit["cpu_pct"] = cpu
        snap["system"] = vit

        snap["gpu_hist"] = list(self.gpu_hist)
        snap["rms_hist"] = list(self.rms_hist)

        with self._lock:
            self.snapshot = snap

    def get(self):
        with self._lock:
            return self.snapshot


class EventFeed:
    """Streams live pipeline events from the engine's SSE /events endpoint.

    Keeps a rolling deque of (ts, event, detail) tuples for the event
    panel. Runs on its own daemon thread; reconnects with backoff if
    the engine drops. Never blocks the render loop.
    """

    # events worth showing (skip high-frequency noise)
    SHOW = {
        "WakeDetected", "SpeakerVerified", "ASRCompleted", "LLMStarted",
        "TTSStarted", "TTSFinished", "TurnComplete", "UserInterrupted",
        "ToggleChanged", "VramWatchdog",
    }

    def __init__(self, maxlen=40):
        self.events = deque(maxlen=maxlen)
        self._stop = threading.Event()
        self._thread = None
        self.connected = False

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        backoff = 1.0
        while not self._stop.is_set():
            try:
                self._stream()
                backoff = 1.0
            except Exception:
                self.connected = False
            if self._stop.is_set():
                break
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 15.0)

    def _stream(self):
        req = urllib.request.Request(f"{ENGINE}/events",
                                     headers={"Accept": "text/event-stream"})
        with urllib.request.urlopen(req, timeout=30) as r:
            self.connected = True
            frame = []
            while not self._stop.is_set():
                line = r.readline()
                if not line:
                    break
                line = line.decode("utf-8", "ignore").rstrip("\r\n")
                if line == "":
                    if frame:
                        self._handle_frame(frame)
                        frame = []
                else:
                    frame.append(line)

    def _handle_frame(self, lines):
        for line in lines:
            if not line.startswith("data:"):
                continue
            try:
                ev = json.loads(line[5:].strip())
            except Exception:
                continue
            etype = ev.get("event", "")
            if etype not in self.SHOW:
                continue
            detail = self._detail(etype, ev)
            self.events.append((ev.get("ts") or time.time(), etype, detail))

    @staticmethod
    def _detail(etype, ev):
        if etype == "ASRCompleted":
            return (ev.get("transcript") or "")[:40]
        if etype == "WakeDetected":
            return ev.get("persona", "")
        if etype == "TTSStarted":
            return ev.get("voice", "")
        if etype == "SpeakerVerified":
            s = ev.get("score")
            return f"score {s:.2f}" if isinstance(s, (int, float)) else ""
        if etype == "ToggleChanged":
            return f"{ev.get('key')}={ev.get('value')}"
        if etype == "VramWatchdog":
            return f"{ev.get('used_mb')}MB"
        return ""

    def recent(self, n=8):
        return list(self.events)[-n:]
