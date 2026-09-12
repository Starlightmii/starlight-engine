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
from dataclasses import dataclass, field

logger = logging.getLogger("sysmon")

# Thresholds — warn before break
DISK_WARN_PCT = 88.0
DISK_CRIT_PCT = 95.0
VRAM_WARN_FREE_MIB = 400
VRAM_CRIT_FREE_MIB = 150
RAM_WARN_PCT = 90.0
SWAP_WARN_PCT = 60.0
LOAD_WARN_PER_CORE = 2.0

# Services that must stay alive (TTS unit resolved from the engine selector so
# we heal whichever engine is active on :9880 — gptsovits OR omnivoice).
CRITICAL_SERVICES_BASE = [
    "starlight-voice-loop",
    "parakeet-asr",
]


def active_tts_unit() -> str:
    """Which TTS engine is the active one on :9880 (reads engine selector)."""
    try:
        with open(os.path.expanduser("~/.hermes/moonlight-tts/engine")) as f:
            engine = f.read().strip()
    except Exception:
        engine = "gptsovits"
    return "starlight-omnivoice-tts" if engine == "omnivoice" else "moonlight-tts"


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
    if tts_mode_off():
        # TTS deliberately off — Pocket fallback covers replies; do not heal.
        return list(CRITICAL_SERVICES_BASE)
    return CRITICAL_SERVICES_BASE + [active_tts_unit()]

# How often to re-alert the same issue (avoid nagging)
ALERT_COOLDOWN_S = 300.0
CHECK_INTERVAL_S = 20.0


@dataclass
class Alert:
    level: str          # "warn" | "crit"
    key: str            # dedupe key e.g. "disk:/home"
    message: str        # human/spoken message
    ts: float = field(default_factory=time.time)


def _run(cmd: str, timeout: float = 5.0) -> str:
    try:
        return subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=timeout
        ).stdout.strip()
    except Exception:
        return ""


def read_disk(path: str = "/home") -> tuple[float, float]:
    """Return (used_pct, free_gb) for a path."""
    try:
        st = shutil.disk_usage(path)
        used_pct = 100.0 * st.used / st.total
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


def read_ram() -> tuple[float, float]:
    """Return (used_pct, swap_used_pct)."""
    mem = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                mem[k.strip()] = int(v.strip().split()[0])  # kB
    except Exception:
        return 0.0, 0.0
    total = mem.get("MemTotal", 1)
    avail = mem.get("MemAvailable", 0)
    used_pct = 100.0 * (1 - avail / total) if total else 0.0
    st, sf = mem.get("SwapTotal", 0), mem.get("SwapFree", 0)
    swap_pct = 100.0 * (1 - sf / st) if st else 0.0
    return used_pct, swap_pct


def read_load() -> float:
    try:
        return os.getloadavg()[0]
    except Exception:
        return 0.0


def service_state(name: str) -> str:
    return _run(f"systemctl --user is-active {name} 2>/dev/null") or "unknown"


def try_heal_service(name: str) -> bool:
    """Auto-heal: restart a dead critical service. Returns True if restarted."""
    state = service_state(name)
    if state == "active":
        return False
    # Never restart a unit mid-LOAD ('activating'): parakeet's model load
    # takes 2-3 minutes and an eager restart here kills it before it ever
    # gets green (the 2026-08-31 crash-loop root cause #2).
    if state in ("activating", "reloading"):
        logger.info(f"[SYSMON] service {name} is '{state}' (mid-load) — leaving it alone")
        return False
    # 'parakeet-cpu' Conflicts= with GPU ASR: healing parakeet-asr while the
    # CPU engine is the deliberate choice just kills it again (systemd war).
    if name.startswith("parakeet-asr") and service_state("parakeet-cpu") == "active":
        logger.info("[SYSMON] parakeet-asr down but CPU ASR engine is active — deliberate switch, not healing")
        return False
    logger.warning(f"[SYSMON] service {name} is '{state}' — auto-restarting")
    _run(f"systemctl --user restart {name}", timeout=15)
    time.sleep(2)
    return service_state(name) == "active"


class SystemMonitor:
    def __init__(self, speak_fn=None, enabled: bool = True):
        """speak_fn(text, persona) — callback to voice an alert (TTS)."""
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

        # RAM + swap
        ram_pct, swap_pct = read_ram()
        if ram_pct >= RAM_WARN_PCT:
            alerts.append(Alert("warn", "ram",
                f"System memory is {ram_pct:.0f}% used."))
        if swap_pct >= SWAP_WARN_PCT:
            alerts.append(Alert("warn", "swap",
                f"Swap is {swap_pct:.0f}% used — the system is under memory pressure."))

        # Load
        cores = os.cpu_count() or 1
        load = read_load()
        if load > LOAD_WARN_PER_CORE * cores:
            alerts.append(Alert("warn", "load",
                f"CPU load is high — {load:.1f} across {cores} cores."))

        # Critical services (auto-heal first, then alert if still down)
        for svc in critical_services():
            state = service_state(svc)
            if state != "active":
                healed = try_heal_service(svc)
                if not healed:
                    alerts.append(Alert("crit", f"svc:{svc}",
                        f"My {svc} service is down and I couldn't restart it."))

        # Crash prediction (GOAL.md L): trend-based forecast + auto-action
        try:
            from crash_predict import get_predictor
            cp = get_predictor()
            cp.sample()
            for p in cp.predict():
                if p.risk in ("critical", "high"):
                    action = ""
                    if p.resource == "disk":
                        action = cp.auto_clean_disk()
                        p.action_taken = action
                    alerts.append(Alert("warn", f"predict:{p.resource}",
                        f"Crash prediction: {p.resource} at {p.current:.0f}"
                        f"{'%' if p.resource != 'vram' else ' MiB'}, rising "
                        f"{p.rate_per_hour:.1f}/hour — exhausted in about "
                        f"{p.hours_to_limit:.0f} hours."
                        + (f" I already {action}." if action else "")))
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
                        if self.speak_fn:
                            try:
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
