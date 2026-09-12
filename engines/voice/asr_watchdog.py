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

import requests

logger = logging.getLogger("moonlight.asr_watchdog")

ASR_HEALTH_URL = "http://127.0.0.1:8766/health"
ASR_SERVICE = "parakeet-asr.service"
# a healthy CPU-ASR on the same port is a deliberate switch, not an outage
CPU_ALT = "parakeet-cpu.service"


def cpu_alt_running() -> bool:
    """True when the CPU ASR unit is active — the GPU watchdog must stay off."""
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", "--quiet", CPU_ALT],
                           timeout=5, check=False)
        return r.returncode == 0
    except Exception:
        return False


def asr_is_healthy(timeout: float = 5.0) -> bool:
    """True if the ASR admin health endpoint answers with status ok.

    BUSY-TOLERANT (2026-09-01): during a long streaming transcribe the
    single-process admin server can stall past the timeout (GPU contention
    + GIL) — that is BUSY, not DEAD, and must not count as a health miss
    (the 12:23 restart loop fired exactly this way while transcribing a
    3-min YouTube monologue). We now (1) try a quick probe first, (2) if it
    times out, check whether the process is alive AND consuming CPU — an
    alive+busy process is healthy for watchdog purposes.
    """
    try:
        r = requests.get(ASR_HEALTH_URL, timeout=timeout)
        if r.status_code != 200:
            logger.warning(f"[ASR-WATCHDOG] health HTTP {r.status_code}")
            return False
        try:
            d = r.json()
        except Exception as e:
            # Busy server can emit a truncated/garbled body under load
            logger.warning(f"[ASR-WATCHDOG] health JSON parse failed: {e}")
            return _asr_process_busy_alive()
        # The server's contract is {"status":"ok","state":"loaded"} — there is
        # NO model_loaded key (2026-09-01: checking for one made every healthy
        # probe a miss → the watchdog restarted a fine ASR every 4min, the
        # grace period just delayed the kill to right after load).
        return d.get("status") == "ok" and d.get("state", "loaded") == "loaded"
    except requests.exceptions.Timeout:
        # Probe timed out — is the process alive and working?
        return _asr_process_busy_alive()
    except requests.exceptions.ConnectionError as e:
        # Refused/reset: if the process exists and is busy it may just be
        # restarting its listener — treat like busy, not dead.
        logger.warning(f"[ASR-WATCHDOG] health connection error: {e}")
        return _asr_process_busy_alive()
    except Exception:
        return False


def _asr_process_busy_alive() -> bool:
    """True if the ASR main process exists and is consuming CPU (busy ≠ dead)."""
    try:
        pid = subprocess.run(
            ["systemctl", "--user", "show", ASR_SERVICE, "-p", "MainPID", "--value"],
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
        setattr(asr_is_healthy, key, (time.time(), utime + stime))
        if prev is None:
            return True  # first sample: assume busy-alive, don't kill yet
        if (utime + stime) > prev[1]:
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


def asr_swap_kb() -> int:
    """VmSwap (kB) of the ASR service's main process, or 0 if unreadable."""
    try:
        pid = subprocess.run(
            ["systemctl", "--user", "show", ASR_SERVICE, "-p", "MainPID", "--value"],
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


def asr_swap_excessive() -> bool:
    """True if the ASR process is swap-bloated beyond the safe limit."""
    return asr_swap_kb() > ASR_SWAP_LIMIT_KB


def asr_service_recovering() -> bool:
    """True if systemd is already restarting/activating parakeet-asr.service.

    The unit has Restart=always, so a kill -9 is self-healed by systemd within
    ~5s + model-load time. When that's in flight we must NOT issue our own
    restart — doing so kills the mid-load process and thrashes the service.
    """
    try:
        out = subprocess.run(
            ["systemctl", "--user", "show", ASR_SERVICE, "-p", "ActiveState",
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


def restart_asr_service() -> bool:
    """Restart the ASR systemd user service — unless systemd is already
    recovering it (Restart=always). Returns True if a restart was issued."""
    if asr_service_recovering():
        logger.info("[ASR-WATCHDOG] systemd already recovering ASR — not re-restarting")
        return False
    try:
        subprocess.run(
            ["systemctl", "--user", "restart", ASR_SERVICE],
            timeout=30, check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        logger.warning(f"[ASR-WATCHDOG] issued restart of {ASR_SERVICE}")
        return True
    except Exception as e:
        logger.error(f"[ASR-WATCHDOG] restart failed: {e}")
        return False


def wait_asr_green(timeout: float = 20.0, poll: float = 0.5) -> bool:
    """Block until the ASR service reports healthy (or timeout). Used by the
    retry-turn path so batch transcription starts only once the model is up."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if asr_is_healthy():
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
                 on_event=None, grace_after_restart: float = 240.0):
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

    def _systemd_restarted_recently(self) -> bool:
        """Detect that systemd's Restart=always relaunched the service (so we
        grant a grace period even though WE didn't issue the restart)."""
        try:
            out = subprocess.run(
                ["systemctl", "--user", "show", ASR_SERVICE,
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
                if not asr_is_healthy():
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
        # Seed the systemd start timestamp so the very first check doesn't
        # mistake the boot-time launch for a restart.
        self._systemd_restarted_recently()
        while not self._stop.is_set():
            self.last_check_ts = time.time()
            self._systemd_restarted_recently()
            healthy = asr_is_healthy()
            self.last_healthy = healthy
            if healthy:
                if self.misses > 0:
                    logger.info("[ASR-WATCHDOG] ASR recovered")
                    self._emit("ASRRecovered", {"after_misses": self.misses})
                self.misses = 0
                # Swap-bloat guard: health answers ok but the process has
                # swapped gigabytes → transcription is disk-bound and finals
                # come back empty. Restart to clear it (with a long cooldown
                # so we never thrash; model reload takes ~125s).
                if (not self._in_grace()
                        and time.time() - self._last_swap_restart_ts > 900.0
                        and asr_swap_excessive()):
                    swap_mb = asr_swap_kb() // 1024
                    logger.error(f"[ASR-WATCHDOG] ASR swap-bloated ({swap_mb} MB) — restarting to clear")
                    self._emit("ASRSwapRestart", {"swap_mb": swap_mb})
                    if restart_asr_service():
                        self.restarts += 1
                        self._last_restart_ts = time.time()
                        self._last_swap_restart_ts = time.time()
                    if wait_asr_green(timeout=self.grace_after_restart + 30):
                        logger.info("[ASR-WATCHDOG] ASR back online after swap-bloat restart")
                        self._emit("ASRRecovered", {"after_swap_restart": True})
            elif self._in_grace():
                # Mid model-load after a restart — expected not-ok. Don't count.
                self.misses = 0
            elif cpu_alt_running():
                # a deliberate CPU-ASR switch (same port) — not an outage
                self.misses = 0
            else:
                self.misses += 1
                logger.warning(f"[ASR-WATCHDOG] health miss {self.misses}/{self.max_misses}")
                self._emit("ASRHealthMiss", {"misses": self.misses})
                if self.misses >= self.max_misses:
                    logger.error("[ASR-WATCHDOG] ASR unresponsive — restarting service")
                    self._emit("ASRWatchdogRestart", {"misses": self.misses})
                    if restart_asr_service():
                        self.restarts += 1
                        self._last_restart_ts = time.time()
                    self.misses = 0
                    # Model reload takes ~125s — wait generously (and the grace
                    # period suppresses further miss-counting meanwhile).
                    if wait_asr_green(timeout=self.grace_after_restart + 30):
                        logger.info("[ASR-WATCHDOG] ASR back online after restart")
                        self._emit("ASRRecovered", {"after_restart": True})
                    else:
                        logger.error("[ASR-WATCHDOG] ASR still down after restart+grace")
            # Fast-confirm (P0): after a miss, re-check in 2s instead of the
            # nominal 10s so 3 misses land in ~6s → restart trigger < 10s.
            wait_s = 2.0 if (self.misses > 0 and healthy is False) else self.interval
            self._stop.wait(wait_s)
