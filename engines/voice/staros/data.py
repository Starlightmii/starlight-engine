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
            "toggles": {},         # master.yaml toggles
            "providers": {},       # master.yaml providers
            "resources": None,     # engine /resources (gpu + engines)
            "stats": None,         # voice /stats
            "perf": None,          # voice /perf
            "thinking": None,      # voice /thinking
            "tts": None,           # voice /tts
            "last_result": None,   # voice /last_result
            "units": {},           # {unit: active/inactive/...}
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

        snap["gpu_hist"] = list(self.gpu_hist)
        snap["rms_hist"] = list(self.rms_hist)

        with self._lock:
            self.snapshot = snap

    def get(self):
        with self._lock:
            return self.snapshot
