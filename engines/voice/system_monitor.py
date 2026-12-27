"""System monitor & alerts — Moonlight watches her own body and the machine.

GOAL.md Workstream K + L (crash prediction / auto-action):
  - Periodic checks: disk, VRAM, RAM, swap, load, key services, temps
  - Threshold alerts spoken to Starlight via TTS (in persona)
  - Auto-heal hooks: restart a dead service before alerting
  - Crash prediction: disk filling / VRAM exhaustion / swap thrash warnings
    BEFORE things break

Runs as a background thread inside the voice pipeline; alerts are rate-limited
so she never nags. State is exposed at /sysmon for the TUI/HTTP.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
import power_modes
from dataclasses import dataclass, field

logger = logging.getLogger("sysmon")

# Thresholds — warn before break
DISK_WARN_PCT = 88.0
DISK_CRIT_PCT = 95.0
VRAM_WARN_FREE_MIB = 400
VRAM_CRIT_FREE_MIB = 150
RAM_WARN_PCT = 90.0
SWAP_WARN_PCT = 60.0
# Pressure is about AVAILABLE memory. <15% available is real pressure;
# <35% is "tight" (swap only worth mentioning in that band).
RAM_PRESSURE_PCT = 15.0
RAM_TIGHT_PCT = 35.0
LOAD_WARN_PER_CORE = 2.0

# Services that must stay alive. The ASR unit is resolved from the live_asr
# registry (service :8780 default; legacy parakeet only when ASR_BACKEND=legacy)
# and the TTS unit from the engine selector, so we never heal a superseded
# engine back to life.
CRITICAL_SERVICES_BASE = [
    "starlight-voice-loop",
]


def active_asr_unit() -> str | None:
    """Only a configured bundled endpoint owns a local ASR service."""
    try:
        from asr_watchdog import asr_target
        _, unit = asr_target()
        return unit.removesuffix(".service") if unit else None
    except Exception:
        return None


def active_tts_unit() -> str | None:
    """Resolve the provisioned local engine from the current TTS registry.

    Custom endpoints and legacy backend intent do not authorize restarting
    an unrelated local engine. Backend selection alone does not install it.
    """
    from urllib.parse import urlsplit
    try:
        from tts_endpoints import get_tts_config
        cfg = get_tts_config()
        target = urlsplit(cfg["base_url"])
        managed = (cfg["backend"] in ("gsv_lite", "starlight_ggml", "ggml") and target.scheme == "http"
                   and target.hostname in ("localhost", "127.0.0.1", "::1")
                   and target.port == 9880 and target.path in ("", "/")
                   and target.username is None and target.password is None
                   and not target.query and not target.fragment)
        return "starlight-ggml-tts" if managed else None
    except Exception:
        return None


def tts_mode_off() -> bool:
    """True when the user ran `starlight tts off` (GPT-SoVITS kill-switch).

    When off, the voice loop must NOT heal/resurrect the TTS unit — replies
    fall back to Pocket TTS (:9881) instead. See cli/switchboard.py tts_power.
    """
    try:
        with open("/tmp/starlight_tts_mode") as f:
            return f.read().strip() == "off"
    except Exception:
        return False


def critical_services() -> list[str]:
    svcs = list(CRITICAL_SERVICES_BASE)
    asr = active_asr_unit()
    if asr and power_modes.enabled("stt"):
        svcs.append(asr)
    if power_modes.enabled("tts") and not tts_mode_off():
        tts = active_tts_unit()
        if tts:
            svcs.append(tts)
    return svcs

# How often to re-alert the same issue (avoid nagging)
ALERT_COOLDOWN_S = 300.0
CHECK_INTERVAL_S = 20.0


@dataclass
class Alert:
    level: str          # "warn" | "crit"
    key: str            # dedupe key e.g. "disk:/home"
    message: str        # human/spoken message
    ts: float = field(default_factory=time.time)
    # voiced=False marks something VISIBLE but never SPOKEN. Speaking an
    # alert bumps the TTS turn id, which makes the server discard any reply
    # audio still queued — a monitor line must never cost the user the
    # sentence they were listening to.
    voiced: bool = True


def _run(cmd: str, timeout: float = 5.0) -> str:
    try:
        return subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=timeout
        ).stdout.strip()
    except Exception:
        return ""


def read_disk(path: str = "/home") -> tuple[float, float]:
    """Return user-accessible utilization and available GiB for a path."""
    try:
        st = shutil.disk_usage(path)
        # Reserved blocks are unavailable to this user and must not make
        # the monitor look healthier than the disk forecast or df.
        used_pct = 100.0 * st.used / (st.used + st.free)
        free_gb = st.free / (1024 ** 3)
        return used_pct, free_gb
    except Exception:
        return 0.0, 0.0


def read_vram() -> tuple[int, int]:
    """Return (used_mib, free_mib) for GPU 0."""
    out = _run("nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader,nounits")
    if not out:
        return 0, 0
    try:
        used, free = out.splitlines()[0].split(",")
        return int(used.strip()), int(free.strip())
    except Exception:
        return 0, 0


def read_ram() -> tuple[float, float, float]:
    """Return (used_pct, swap_used_pct, available_pct).

    used_pct is derived from MemAvailable (what the kernel can hand out
    without swapping), so it already reflects pressure; available_pct is
    returned separately for the pressure rules, which are about AVAILABLE
    memory rather than swap occupancy.
    """
    mem = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                mem[k.strip()] = int(v.strip().split()[0])  # kB
    except Exception:
        return 0.0, 0.0, 0.0
    total = mem.get("MemTotal", 1)
    avail = mem.get("MemAvailable", 0)
    used_pct = 100.0 * (1 - avail / total) if total else 0.0
    st, sf = mem.get("SwapTotal", 0), mem.get("SwapFree", 0)
    swap_pct = 100.0 * (1 - sf / st) if st else 0.0
    avail_pct = 100.0 * avail / total if total else 0.0
    return used_pct, swap_pct, avail_pct


def read_load() -> float:
    try:
        return os.getloadavg()[0]
    except Exception:
        return 0.0


def service_state(name: str) -> str:
    return _run(f"systemctl --user is-active {name} 2>/dev/null") or "unknown"


def try_heal_service(name: str) -> bool:
    """Restart only a still-owned service, using the real systemd receipt."""
    if name not in critical_services():
        return False
    state = service_state(name)
    # Loading and an explicit shutdown are both transitions to leave alone.
    if state in ("active", "activating", "reloading", "deactivating"):
        return False
    if name.startswith("parakeet-asr") and service_state("parakeet-cpu") == "active":
        logger.info("[SYSMON] CPU ASR is selected; leaving GPU ASR alone")
        return False
    # A configuration switch while querying systemd must not restart the
    # formerly selected backend. Never substitute a default on read failure.
    if name not in critical_services():
        return False
    logger.warning("[SYSMON] service %s is %r — requesting restart", name, state)
    try:
        result = subprocess.run(
            ["systemctl", "--user", "restart", name],
            capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        logger.warning("[SYSMON] restart outcome unavailable for %s; not repeating it", name)
        return False
    if result.returncode:
        logger.warning("[SYSMON] restart failed for %s (exit %s)", name, result.returncode)
        return False
    time.sleep(2)
    return name in critical_services() and service_state(name) == "active"


class SystemMonitor:
    def __init__(self, speak_fn=None, enabled: bool = True):
        """speak_fn(text, key=None) — callback to voice an alert (TTS).

        Only alerts with voiced=True ever reach it."""
        self.speak_fn = speak_fn
        self.enabled = enabled
        self.alerts: list[Alert] = []
        self._last_alert_ts: dict[str, float] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.last_snapshot: dict = {}

    # ── core check ──
    def check_once(self) -> list[Alert]:
        alerts: list[Alert] = []

        # Disk
        used_pct, free_gb = read_disk("/home")
        if used_pct >= DISK_CRIT_PCT:
            alerts.append(Alert("crit", "disk",
                f"Disk is {used_pct:.0f}% full, only {free_gb:.1f} gigabytes left. "
                f"I may not be able to save memories soon."))
        elif used_pct >= DISK_WARN_PCT:
            alerts.append(Alert("warn", "disk",
                f"Disk is getting full — {used_pct:.0f}% used, {free_gb:.1f} gigabytes free."))

        # VRAM
        v_used, v_free = read_vram()
        if v_used and v_free <= VRAM_CRIT_FREE_MIB:
            alerts.append(Alert("crit", "vram",
                f"GPU memory is almost exhausted — only {v_free} megabytes free. "
                f"Voice models may fail to load."))
        elif v_used and v_free <= VRAM_WARN_FREE_MIB:
            alerts.append(Alert("warn", "vram",
                f"GPU memory is running low — {v_free} megabytes free."))

        # RAM + swap — pressure is AVAILABLE memory, not swap occupancy (2026-10-17)
        # Swap occupancy is STICKY: the kernel leaves cold pages swapped out
        # indefinitely, so "swap is 68% used" says nothing about right now.
        # This box sat at 69% swap with 11GB RAM still available and the
        # monitor declared "under memory pressure" — and spoke it through
        # TTS. The honest signal is MemAvailable (what the kernel could hand
        # out without swapping), with swap reported only as context and only
        # when RAM is genuinely short.
        ram_pct, swap_pct, avail_pct = read_ram()
        if ram_pct >= RAM_WARN_PCT:
            alerts.append(Alert("warn", "ram",
                f"System memory is {ram_pct:.0f}% used."))
        if avail_pct < RAM_PRESSURE_PCT:
            swap_note = (f" (swap {swap_pct:.0f}% used)"
                         if swap_pct >= SWAP_WARN_PCT else "")
            alerts.append(Alert("warn", "ram",
                f"Memory pressure: only {avail_pct:.0f}% of RAM available"
                f"{swap_note}."))
        elif swap_pct >= SWAP_WARN_PCT and avail_pct < RAM_TIGHT_PCT:
            # Informational only (voiced=False): swap stays high for days
            # on this box after a single heavy day, and it is not something
            # Starlight can act on. It is still published in the snapshot
            # and shown in the dashboard; she just does not SAY it — doing
            # so cut off the user's own replies (turn-id bump).
            alerts.append(Alert("warn", "swap",
                f"Swap {swap_pct:.0f}% used and RAM down to "
                f"{avail_pct:.0f}% available.", voiced=False))

        # Load
        cores = os.cpu_count() or 1
        load = read_load()
        if load > LOAD_WARN_PER_CORE * cores:
            alerts.append(Alert("warn", "load",
                f"CPU load is high — {load:.1f} across {cores} cores."))

        # Critical services (auto-heal first, then alert if still down)
        for svc in critical_services():
            state = service_state(svc)
            if state not in ("active", "activating", "reloading", "deactivating"):
                healed = try_heal_service(svc)
                if not healed and svc in critical_services():
                    alerts.append(Alert("crit", f"svc:{svc}",
                        f"My {svc} service is down; recovery is not confirmed."))

        # Crash prediction (GOAL.md L): trend-based forecast + auto-action
        try:
            from crash_predict import get_predictor
            cp = get_predictor()
            cp.sample()
            for p in cp.predict():
                if p.risk in ("critical", "high"):
                    # Report pressure without deleting files or inventing a trend.
                    unit = "%" if p.resource != "vram" else " MiB"
                    if p.hours_to_limit == 0:
                        message = (f"{p.resource} has reached its monitored limit "
                                   f"({p.current:.0f}{unit}).")
                    else:
                        message = (f"Crash prediction: {p.resource} at {p.current:.0f}"
                                   f"{unit}, rising {p.rate_per_hour:.1f}/hour — "
                                   f"exhausted in about {p.hours_to_limit:.0f} hours.")
                    alerts.append(Alert("warn", f"predict:{p.resource}", message))
            for loop_msg in cp.check_crash_loops(list(critical_services())):
                alerts.append(Alert("warn", "crashloop", loop_msg))
        except Exception as e:
            logger.debug("crash_predict skipped: %s", e)

        self.last_snapshot = {
            "ts": time.time(),
            "disk_pct": round(used_pct, 1), "disk_free_gb": round(free_gb, 1),
            "vram_used": v_used, "vram_free": v_free,
            "ram_pct": round(ram_pct, 1), "swap_pct": round(swap_pct, 1),
            "load": round(load, 2),
            "services": {s: service_state(s) for s in critical_services()},
        }
        return alerts

    def _maybe_alert(self, alert: Alert) -> bool:
        """Rate-limit per key. Returns True if this alert should be voiced."""
        now = time.time()
        last = self._last_alert_ts.get(alert.key, 0)
        if now - last < ALERT_COOLDOWN_S:
            return False
        self._last_alert_ts[alert.key] = now
        self.alerts.append(alert)
        self.alerts = self.alerts[-50:]  # keep last 50
        return True

    def _loop(self):
        while not self._stop.is_set():
            try:
                for alert in self.check_once():
                    if self._maybe_alert(alert):
                        logger.warning(f"[SYSMON] {alert.level.upper()}: {alert.message}")
                        # voiced=False findings stay on screen only
                        if self.speak_fn and alert.voiced:
                            try:
                                self.speak_fn(alert.message, alert.key)
                            except TypeError:
                                # older callback signature
                                self.speak_fn(alert.message)
                            except Exception as e:
                                logger.error(f"[SYSMON] speak failed: {e}")
            except Exception as e:
                logger.error(f"[SYSMON] check error: {e}")
            self._stop.wait(CHECK_INTERVAL_S)

    def start(self):
        if not self.enabled or self._thread:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="sysmon")
        self._thread.start()
        logger.info("[SYSMON] monitor started")

    def stop(self):
        self._stop.set()

    def snapshot(self) -> dict:
        return self.last_snapshot
