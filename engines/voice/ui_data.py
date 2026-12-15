"""Shared terminal UI telemetry and spectrum helpers.

A single background thread polls the runtime (:8760) + side services and
publishes an immutable-ish snapshot dict. The render loop only reads
`Poller.snapshot` — never blocks on HTTP.

Endpoints (all GET unless noted):
  :8760 /stats /perf /events /sysmon /memory /last_result /thinking /health
  :9880 /health /admin/state   (TTS)
  :8780 /health/ready          (ASR)
  :8081 /health                (local LLM, optional)
"""
import json
import os
import subprocess
import threading
import time
import urllib.request

BASE = "http://127.0.0.1:8760"
TTS = "http://127.0.0.1:9880"
ASR = "http://127.0.0.1:8780"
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
        self.gpu_hist = []          # (util_pct, temp_c, power_w) — v3.3 rail
        self._max_hist = 240
        self._gpu_last = 0.0        # throttle nvidia-smi to ~1.5s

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
        asr = _get(ASR + "/health/ready", timeout=0.8)
        llm = _get(LLM + "/health", timeout=0.6)
        gpu = self._poll_gpu()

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
            "gpu": gpu,
        }

    def _poll_gpu(self):
        """Direct nvidia-smi read (v3.3), throttled to ~1.5s. Returns dict or
        None. Runs inside the poll thread; subprocess timeout guards hangs."""
        now = time.time()
        if now - self._gpu_last < 1.5:
            return self._gpu_cache if hasattr(self, "_gpu_cache") else None
        self._gpu_last = now
        try:
            out = subprocess.run(
                ["nvidia-smi",
                 "--query-gpu=utilization.gpu,memory.used,memory.total,"
                 "temperature.gpu,power.draw",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2.0,
            ).stdout.strip()
            util, mem_u, mem_t, temp, power = [
                float(x) for x in out.split(",")[:5]]
            self._gpu_cache = {
                "util_pct": util, "vram_used_mb": mem_u,
                "vram_total_mb": mem_t, "temp_c": temp, "power_w": power,
            }
        except Exception:
            self._gpu_cache = None
        return self._gpu_cache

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


# ── FFT spectrum feed (v3.14, wave-2 #2) ────────────────────────────────

_CAVA_CONFIG = """\
[general]
framerate = 20
bars = {bars}
[input]
method = pulse
source = auto
[output]
method = raw
raw_target = /dev/stdout
data_format = ascii
ascii_max_range = 8
"""


# The TUI scale increases from bass to treble. CAVA's default stereo
# arrangement mirrors the channels around a bass-heavy center.
FFT_LOW, FFT_HIGH, FFT_FPS, FFT_RANGE = 50, 8000, 30, 1000
_ANALYZER_CONFIG = f"""\
[general]
framerate = {FFT_FPS}
bars = {{bars}}
lower_cutoff_freq = {FFT_LOW}
higher_cutoff_freq = {FFT_HIGH}
sleep_timer = 0
[input]
method = pulse
source = auto
[output]
method = raw
raw_target = /dev/stdout
data_format = ascii
ascii_max_range = {FFT_RANGE}
channels = mono
mono_option = average
[smoothing]
noise_reduction = 20
monstercat = 0
"""


class SpectrumFeed:
    """CAVA output monitor. Older cockpits retain their stereo configuration."""

    def __init__(self, bars=16, *, analyzer=False):
        self.bars_n = bars
        self._config = (_ANALYZER_CONFIG if analyzer else _CAVA_CONFIG).format(bars=bars)
        self._scale = FFT_RANGE if analyzer else 8
        self._proc = self._cfg_path = None
        self._lock = threading.Lock()
        self._sample = ("stopped", 0., ())

    def start(self):
        if self._proc is not None:
            return
        import tempfile
        try:
            fd, self._cfg_path = tempfile.mkstemp(prefix="sl_cava_", suffix=".cfg")
            with os.fdopen(fd, "w") as f:
                f.write(self._config)
            proc = subprocess.Popen(
                ["cava", "-p", self._cfg_path],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
        except OSError as exc:
            self._cleanup()
            with self._lock:
                status = "missing" if isinstance(exc, FileNotFoundError) else "unavailable"
                self._sample = (status, time.monotonic(), ())
            return
        with self._lock:
            self._proc = proc
            self._sample = ("starting", time.monotonic(), ())
        threading.Thread(target=self._read, args=(proc,), name="cava-reader", daemon=True).start()

    def _read(self, proc):
        try:
            with proc.stdout as output:
                for line in output:
                    try:
                        fields = line.strip().rstrip(";").split(";")
                        if len(fields) != self.bars_n:
                            continue
                        bins = tuple(min(1., max(0., int(v)/self._scale)) for v in fields)
                    except ValueError:
                        continue
                    with self._lock:
                        if proc is not self._proc:
                            return
                        self._sample = ("live", time.monotonic(), bins)
        except (OSError, UnicodeError):
            pass
        finally:
            with self._lock:
                if self._proc is proc:
                    self._sample = ("unavailable", time.monotonic(), ())
            proc.poll()

    def snapshot(self):
        """A stopped or stalled source must never look like sustained sound."""
        with self._lock:
            state, at, bins = self._sample
        if state in ("starting", "live") and time.monotonic() - at > (3. if state == "starting" else .8):
            return "stalled", at, ()
        return state, at, bins

    def bars(self):
        return list(self.snapshot()[2])

    def _cleanup(self):
        if self._cfg_path:
            try:
                os.unlink(self._cfg_path)
            except OSError:
                pass
            self._cfg_path = None

    @staticmethod
    def _reap(proc):
        try:
            proc.wait(timeout=1.)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def stop(self, *, wait=True):
        with self._lock:
            proc, self._proc = self._proc, None
            self._sample = ("stopped", 0., ())
        self._cleanup()
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
            if wait:
                self._reap(proc)
            else:
                threading.Thread(target=self._reap, args=(proc,), name="cava-reap", daemon=True).start()
