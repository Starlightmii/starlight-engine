"""ASR self-healing watchdog — Phase 8 P0.

Two layers of protection so a dead/hung Parakeet ASR never silences Starlight:

1. ASRServiceWatchdog — background thread pings the ASR HTTP admin health
   endpoint every `interval` seconds; `max_misses` consecutive failures →
   `systemctl --user restart <service>`. Self-heals crashes, hangs, OOM kills.

2. wait_asr_green() — blocking poll used by the per-utterance retry path so a
   turn that lost its live stream can re-transcribe (batch) the moment the
   service is back, instead of failing fast.

The per-utterance "no ASRPartial within 5s of speech start" guard lives in the
pipeline audio loop (main.py) because it needs live access to the VAD state
and the LiveASRStream; it calls restart_asr_service() + wait_asr_green() here.
"""

import logging
import subprocess
import threading
import time
import power_modes

import requests

logger = logging.getLogger("moonlight.asr_watchdog")

# Legacy pre-Granite CPU unit on the same port (a deliberate switch, not an
# outage). Granite CPU ASR now runs as the managed starlight-asr.service
# itself, selected via asr_target() for the "service" backend.
CPU_ALT = "parakeet-cpu.service"


def asr_target() -> tuple[str | None, str | None]:
    """Return configured health URL and an independently authorized local unit.

    Remote/custom endpoints may be observed, but they do not own a bundled
    systemd service. Invalid preference storage authorizes neither a probe nor
    a restart; it must never silently select the default local service.
    """
    from urllib.parse import urlsplit

    def parsed(value, schemes):
        if type(value) is not str:
            raise ValueError("missing ASR endpoint")
        url = urlsplit(value)
        if (url.scheme not in schemes or not url.hostname or url.username is not None
                or url.password is not None or url.query or url.fragment or url.port == 0):
            raise ValueError("invalid ASR endpoint")
        return url

    def builtin(url, scheme, port, path):
        return (url.scheme == scheme and url.hostname in ("localhost", "127.0.0.1", "::1")
                and url.port == port and url.path.rstrip("/") == path)

    try:
        from live_asr import get_asr_config
        cfg = get_asr_config()
        if cfg["backend"] == "legacy":
            stream = parsed(cfg["legacy_ws"], ("ws", "wss"))
            host = stream.hostname
            host = f"[{host}]" if ":" in host else host
            scheme = "https" if stream.scheme == "wss" else "http"
            health = f"{scheme}://{host}:8766/health"
            unit = "parakeet-asr.service" if builtin(stream, "ws", 8765, "/ws") else None
            return health, unit
        if cfg["backend"] != "service":
            raise ValueError("unsupported ASR backend")
        base = cfg["service_http"].rstrip("/")
        health = parsed(base, ("http", "https"))
        stream = parsed(cfg["service_ws"], ("ws", "wss"))
        managed = (builtin(health, "http", 8780, "")
                   and builtin(stream, "ws", 8780, "/v1/asr/stream"))
        return f"{base}/health/ready", "starlight-asr.service" if managed else None
    except Exception as exc:
        logger.warning("[ASR-WATCHDOG] configured target unavailable (%s); no local restart authority",
                       type(exc).__name__)
        return None, None


def cpu_alt_running() -> bool:
    """True when the CPU ASR unit is active — the GPU watchdog must stay off."""
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", CPU_ALT],
                           timeout=5, check=False)
        return r.returncode == 0
    except Exception:
        return False


def asr_is_healthy(timeout: float = 5.0, *, target=None) -> bool:
    """True if the ASR admin health endpoint answers with status ok.

    BUSY-TOLERANT (2026-09-01): during a long streaming transcribe the
    single-process admin server can stall past the timeout (GPU contention
    + GIL) — that is BUSY, not DEAD, and must not count as a health miss
    (the 12:23 restart loop fired exactly this way while transcribing a
    3-min YouTube monologue). We now (1) try a quick probe first, (2) if it
    times out, check whether the process is alive AND consuming CPU — an
    alive+busy process is healthy for watchdog purposes.
    """
    chosen = asr_target() if target is None else target
    health_url, _ = chosen
    if not health_url:
        return False
    try:
        r = requests.get(health_url, timeout=timeout)
        if r.status_code != 200:
            # LOADING-TOLERANT (2026-10-17): 503 with a live load state means
            # the service is mid-load — not dead. The :8780 service reports
            # 503 + state "loading"/"warming" while the model loads, and a
            # cold load here took 197s (GPU contention). Treating that as a
            # miss made the watchdog restart it mid-load, which reset the
            # load again: an endless restart storm that also surfaced to the
            # UI as ASRSwapRestart/ASRRecovered churn. Only a terminal state
            # ("failed"/"error") counts as unhealthy while loading.
            try:
                state = (r.json() or {}).get("state")
            except Exception:
                state = None
            if state in ("loading", "warming", "starting", "waiting_vram",
                         "worker_warmup", "degraded"):
                logger.info("[ASR-WATCHDOG] still %s — not a health miss",
                            state)
                return True
            logger.warning(f"[ASR-WATCHDOG] health HTTP {r.status_code}"
                           f" state={state!r}")
            return False
        try:
            d = r.json()
        except Exception as e:
            # Busy server can emit a truncated/garbled body under load
            logger.warning(f"[ASR-WATCHDOG] health JSON parse failed: {e}")
            return _asr_process_busy_alive(target=chosen)
        # Contracts: legacy {"status":"ok","state":"loaded"}; service
        # /health/ready {"state":"ready","model_eval_ok":true,...} (no status
        # key — 2026-10-16: checking status==ok made the new service a
        # permanent miss). model_eval_ok:false means the canary failed.
        status_ok = d.get("status") == "ok" or d.get("state") in ("ready", "loaded")
        if d.get("model_eval_ok") is False:
            return False
        return status_ok
    except requests.exceptions.Timeout:
        # Probe timed out — is the process alive and working?
        return _asr_process_busy_alive(target=chosen)
    except requests.exceptions.ConnectionError as e:
        # Refused/reset: if the process exists and is busy it may just be
        # restarting its listener — treat like busy, not dead.
        logger.warning(f"[ASR-WATCHDOG] health connection error: {e}")
        return _asr_process_busy_alive(target=chosen)
    except Exception:
        return False


def _asr_process_busy_alive(*, target=None) -> bool:
    """True if the ASR main process exists and is consuming CPU (busy ≠ dead)."""
    chosen = asr_target() if target is None else target
    unit = chosen[1]
    if unit is None:
        return False
    try:
        pid = subprocess.run(
            ["systemctl", "--user", "show", unit, "-p", "MainPID", "--value"],
            timeout=5, check=False, capture_output=True, text=True,
        ).stdout.strip()
        if not pid or pid == "0":
            return False
        # /proc/<pid>/stat: utime+stime (fields 14,15) in clock ticks
        with open(f"/proc/{pid}/stat") as f:
            parts = f.read().split()
        utime, stime = int(parts[13]), int(parts[14])
        # Need two samples to prove progress; cache the first
        key = "_asr_cpu_sample"
        prev = getattr(asr_is_healthy, key, None)
        setattr(asr_is_healthy, key, (unit, pid, utime + stime))
        if prev is None or prev[:2] != (unit, pid):
            return True  # first sample: assume busy-alive, don't kill yet
        if (utime + stime) > prev[2]:
            return True   # CPU advancing → alive and working
        # No CPU progress in one interval — genuinely hung
        return False
    except Exception:
        return False


# Swap-bloat guard (2026-08-18): the Parakeet ASR process can accumulate
# gigabytes of swap (observed 10.7 GB) while its /health endpoint still
# answers "ok". The model weights then page in from disk on every transcribe,
# so live partials can't keep up with real-time speech and finals come back
# empty — the service LOOKS healthy but can't actually transcribe. When the
# process's VmSwap exceeds this threshold we restart it to clear the bloat.
ASR_SWAP_LIMIT_KB = 2 * 1024 * 1024  # 2 GB


def asr_swap_kb(*, target=None) -> int:
    """VmSwap (kB) of the ASR service's main process, or 0 if unreadable."""
    chosen = asr_target() if target is None else target
    unit = chosen[1]
    if unit is None:
        return 0
    try:
        pid = subprocess.run(
            ["systemctl", "--user", "show", unit, "-p", "MainPID", "--value"],
            timeout=5, check=False, capture_output=True, text=True,
        ).stdout.strip()
        if not pid or pid == "0":
            return 0
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmSwap:"):
                    return int(line.split()[1])
    except Exception:
        pass
    return 0


def asr_swap_excessive(*, target=None) -> bool:
    """Whether the same managed local ASR process exceeds its swap limit."""
    return asr_swap_kb(target=target) > ASR_SWAP_LIMIT_KB


def asr_service_recovering(*, target=None) -> bool:
    """True if systemd is already restarting/activating parakeet-asr.service.

    The unit has Restart=always, so a kill -9 is self-healed by systemd within
    ~5s + model-load time. When that's in flight we must NOT issue our own
    restart — doing so kills the mid-load process and thrashes the service.
    """
    chosen = asr_target() if target is None else target
    unit = chosen[1]
    if unit is None:
        return False
    try:
        out = subprocess.run(
            ["systemctl", "--user", "show", unit, "-p", "ActiveState",
             "-p", "SubState", "--value"],
            timeout=5, check=False, capture_output=True, text=True,
        ).stdout.split()
        active = out[0] if out else ""
        sub = out[1] if len(out) > 1 else ""
        # "activating/auto-restart" = systemd restart in flight;
        # "deactivating" = a stop is in flight (restart follows).
        return active == "activating" or sub in ("auto-restart", "start") or active == "deactivating"
    except Exception:
        return False


def restart_asr_service(*, target=None) -> bool:
    """Restart only the same managed endpoint that the caller actually checked."""
    chosen = asr_target() if target is None else target
    unit = chosen[1]
    if not power_modes.enabled("stt") or unit is None or chosen != asr_target():
        return False
    if asr_service_recovering(target=chosen):
        logger.info("[ASR-WATCHDOG] systemd already recovering ASR — not re-restarting")
        return False
    # Configuration may have changed during the systemd status query.
    if chosen != asr_target():
        return False
    try:
        result = subprocess.run(
            ["systemctl", "--user", "restart", unit],
            timeout=30, check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if result.returncode != 0:
            logger.error("[ASR-WATCHDOG] restart rejected for %s (exit %s)", unit, result.returncode)
            return False
        logger.warning("[ASR-WATCHDOG] restart accepted for %s", unit)
        return True
    except Exception as exc:
        logger.error("[ASR-WATCHDOG] restart failed (%s)", type(exc).__name__)
        return False


def wait_asr_green(timeout: float = 20.0, poll: float = 0.5, *, target=None) -> bool:
    """Block until the ASR service reports healthy (or timeout). Used by the
    retry-turn path so batch transcription starts only once the model is up."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if target is not None and target != asr_target():
            return False
        if asr_is_healthy(target=target):
            return True
        time.sleep(poll)
    return False


class ASRServiceWatchdog:
    """Ping ASR health every `interval`s; `max_misses` in a row → restart.

    Grace period (P0): the Parakeet model takes ~125s to cold-load (CPU
    deserialization of the 2.4GB .nemo dominates). During that window the
    service is `active/running` but health is not-ok — indistinguishable from
    a genuine hang. So after ANY restart (ours or systemd's Restart=always) we
    suppress miss-counting for `grace_after_restart` seconds to avoid killing
    a service that is mid-load (thrash loop).
    """

    def __init__(self, interval: float = 10.0, max_misses: int = 3,
                 on_event=None, grace_after_restart: float = 420.0):
        self.interval = interval
        self.max_misses = max_misses
        self.grace_after_restart = grace_after_restart
        self._on_event = on_event  # callable(name, data) for pipeline event log
        self._stop = threading.Event()
        self._thread = None
        self.misses = 0
        self.restarts = 0
        self.last_check_ts = 0.0
        self.last_healthy = None
        self._last_restart_ts = 0.0          # when we (or systemd) last restarted
        self._last_exec_main_start = None      # systemd ExecMainStartTimestamp
        self._last_swap_restart_ts = 0.0       # cooldown for swap-bloat restarts

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="asr-watchdog")
        self._thread.start()
        logger.info(f"[ASR-WATCHDOG] started (interval={self.interval}s, "
                    f"max_misses={self.max_misses}, grace={self.grace_after_restart}s)")

    def stop(self):
        self._stop.set()

    def _emit(self, name, data):
        if self._on_event:
            try:
                self._on_event(name, data)
            except Exception:
                pass

    def _systemd_restarted_recently(self, *, target=None) -> bool:
        """Detect that systemd's Restart=always relaunched the service (so we
        grant a grace period even though WE didn't issue the restart)."""
        chosen = asr_target() if target is None else target
        unit = chosen[1]
        if unit is None:
            return False
        try:
            out = subprocess.run(
                ["systemctl", "--user", "show", unit,
                 "-p", "ExecMainStartTimestamp", "--value"],
                timeout=5, check=False, capture_output=True, text=True,
            ).stdout.strip()
            if out and out != self._last_exec_main_start:
                if self._last_exec_main_start is not None:
                    # ExecMainStart changed → systemd restarted it
                    self._last_exec_main_start = out
                    self._last_restart_ts = time.time()
                    logger.info("[ASR-WATCHDOG] systemd relaunched ASR — granting grace period")
                    return True
                # FIRST observation (watchdog boot). Grant initial grace when
                # EITHER (a) the unit started within the grace window, OR
                # (b) the unit is not health-green yet — its model load takes
                # ~96-125s and may have started before this watchdog booted
                # (restart the watchdog can't witness). This was the thrash
                # amplifier (2026-09-01): a fresh watchdog + mid-load ASR →
                # 3 misses in 6s → restart → load killed → repeat (36 restarts).
                self._last_exec_main_start = out
                try:
                    from datetime import datetime
                    started = datetime.strptime(
                        out, "%a %Y-%m-%d %H:%M:%S %Z").timestamp()
                    age = time.time() - started
                    if 0 <= age < self.grace_after_restart:
                        self._last_restart_ts = started
                        logger.info(
                            f"[ASR-WATCHDOG] ASR started {age:.0f}s ago (mid-load) — "
                            f"granting initial grace")
                        return True
                except Exception:
                    pass
                # (b) not green yet → treat as mid-load until first green
                if not asr_is_healthy(target=chosen):
                    self._last_restart_ts = time.time()
                    logger.info(
                        "[ASR-WATCHDOG] ASR not green at watchdog boot — "
                        "granting initial grace (mid-load)")
                    return True
        except Exception:
            pass
        return False

    def _in_grace(self) -> bool:
        return (time.time() - self._last_restart_ts) < self.grace_after_restart

    def _loop(self):
        while not self._stop.is_set():
            if not power_modes.enabled("stt"):
                self.misses = 0
                self.last_healthy = None
                self._stop.wait(self.interval)
                continue
            target = asr_target()
            if target != getattr(self, "_last_target", None):
                self._last_target = target
                self.misses = 0
                self._last_restart_ts = 0.0
                self._last_exec_main_start = None
                self._last_swap_restart_ts = 0.0
            self.last_check_ts = time.time()
            self._systemd_restarted_recently(target=target)
            healthy = asr_is_healthy(target=target)
            self.last_healthy = healthy
            # Never turn a diagnosis of endpoint A into an action on endpoint B.
            if target != asr_target():
                self.misses = 0
                self._stop.wait(0.05)
                continue
            if target[1] is None:
                self.misses = 0 if healthy else min(self.max_misses, self.misses + 1)
                self._stop.wait(self.interval)
                continue
            if healthy:
                if self.misses > 0:
                    self._emit("ASRRecovered", {"after_misses": self.misses})
                self.misses = 0
                if (not self._in_grace()
                        and time.time() - self._last_swap_restart_ts > 900.0
                        and asr_swap_excessive(target=target)):
                    swap_mb = asr_swap_kb(target=target) // 1024
                    if restart_asr_service(target=target):
                        self._emit("ASRSwapRestart", {"swap_mb": swap_mb})
                        self.restarts += 1
                        self._last_restart_ts = time.time()
                        self._last_swap_restart_ts = time.time()
                        if wait_asr_green(timeout=self.grace_after_restart + 30, target=target):
                            self._emit("ASRRecovered", {"after_swap_restart": True})
            elif self._in_grace():
                self.misses = 0
            elif cpu_alt_running():
                self.misses = 0
            else:
                self.misses += 1
                logger.warning("[ASR-WATCHDOG] health miss %s/%s", self.misses, self.max_misses)
                self._emit("ASRHealthMiss", {"misses": self.misses})
                if self.misses >= self.max_misses:
                    issued = restart_asr_service(target=target)
                    if issued:
                        self._emit("ASRWatchdogRestart", {"misses": self.misses})
                        self.restarts += 1
                        self._last_restart_ts = time.time()
                    self.misses = 0
                    if issued:
                        if wait_asr_green(timeout=self.grace_after_restart + 30, target=target):
                            self._emit("ASRRecovered", {"after_restart": True})
                        else:
                            logger.error("[ASR-WATCHDOG] ASR still down after restart+grace")
            wait_s = 2.0 if (self.misses > 0 and healthy is False) else self.interval
            self._stop.wait(wait_s)
