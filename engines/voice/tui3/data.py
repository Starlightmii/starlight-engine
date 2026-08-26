"""Data layer for TUI v3.

A single background thread polls the runtime (:8760) + side services and
publishes an immutable-ish snapshot dict. The render loop only reads
`Poller.snapshot` — never blocks on HTTP.

Endpoints (all GET unless noted):
  :8760 /stats /perf /events /sysmon /memory /last_result /thinking /health
  :9880 /health /admin/state   (TTS)
  :8766 /health                (ASR ws)
  :8081 /health                (local LLM, optional)
"""
import json
import threading
import time
import urllib.request

BASE = "http://127.0.0.1:8760"
TTS = "http://127.0.0.1:9880"
ASR = "http://127.0.0.1:8766"
LLM = "http://127.0.0.1:8081"


def _get(url, timeout=1.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


class Poller:
    """Polls runtime endpoints on a background thread."""

    def __init__(self, interval=0.5):
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self.snapshot = self._empty()
        # rolling history for sparklines / timelines
        self.rms_hist = []          # mic energy
        self.latency_hist = []      # (ts, total_ms)
        self.vram_hist = []
        self._max_hist = 240

    def _empty(self):
        return {
            "ts": time.time(),
            "connected": False,
            "stats": None, "perf": None, "events": [], "sysmon": None,
            "memory": None, "last_result": None, "thinking": None,
            "tts": None, "asr": None, "llm": None,
        }

    # ── lifecycle ───────────────────────────────────────────────────────
    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    # ── main loop ───────────────────────────────────────────────────────
    def _run(self):
        while not self._stop.is_set():
            t0 = time.time()
            snap = self._poll_once()
            with self._lock:
                self.snapshot = snap
            self._push_history(snap)
            elapsed = time.time() - t0
            self._stop.wait(max(0.05, self.interval - elapsed))

    def _poll_once(self):
        stats = _get(BASE + "/stats")
        perf = _get(BASE + "/perf")
        events = _get(BASE + "/events") or {}
        sysmon = _get(BASE + "/sysmon")
        memory = _get(BASE + "/memory")
        last_result = _get(BASE + "/last_result")
        thinking = _get(BASE + "/thinking")
        tts = _get(TTS + "/admin/state", timeout=0.8) or _get(TTS + "/health", timeout=0.8)
        asr = _get(ASR + "/health", timeout=0.8)
        llm = _get(LLM + "/health", timeout=0.6)

        return {
            "ts": time.time(),
            "connected": stats is not None,
            "stats": stats,
            "perf": perf,
            "events": events.get("events", []),
            "sysmon": sysmon,
            "memory": memory,
            "last_result": last_result,
            "thinking": thinking,
            "tts": tts,
            "asr": asr,
            "llm": llm,
        }

    def _push_history(self, snap):
        stats = snap.get("stats") or {}
        cap = stats.get("capture") or {}
        rms = cap.get("rms", 0.0)
        self.rms_hist.append(rms)
        if len(self.rms_hist) > self._max_hist:
            self.rms_hist.pop(0)

        perf = snap.get("perf") or {}
        sys_ = perf.get("system") or {}
        vram_used = sys_.get("vram_used_mb", 0)
        self.vram_hist.append(vram_used)
        if len(self.vram_hist) > self._max_hist:
            self.vram_hist.pop(0)

        # latency from the most recent turn
        turns = perf.get("turns") or []
        if turns:
            last = turns[-1]
            total = last.get("total_ms") or last.get("latency_ms") or 0
            if total:
                self.latency_hist.append((snap["ts"], total))
                if len(self.latency_hist) > self._max_hist:
                    self.latency_hist.pop(0)

    # ── accessors (read under lock) ─────────────────────────────────────
    def get(self):
        with self._lock:
            return self.snapshot

    def stage(self):
        """Derive pipeline stage from stats (IDLE/LISTENING/THINKING/SPEAKING)."""
        snap = self.get()
        stats = snap.get("stats") or {}
        vad = stats.get("vad") or {}
        thinking = snap.get("thinking") or {}
        tts = snap.get("tts") or {}

        if thinking.get("active"):
            return "THINKING"
        # TTS speaking?
        state = tts.get("state") or ""
        if state in ("speaking", "playing") or tts.get("playing"):
            return "SPEAKING"
        if vad.get("is_speaking"):
            return "LISTENING"
        return "IDLE"

    def health(self):
        snap = self.get()
        sysmon = snap.get("sysmon") or {}
        alerts = sysmon.get("alerts") or []
        if any(a.get("level") == "crit" for a in alerts):
            return "CRITICAL"
        if any(a.get("level") == "warn" for a in alerts):
            return "DEGRADED"
        return "NOMINAL"
