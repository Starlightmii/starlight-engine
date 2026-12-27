"""Phase 5 proactive Autopilot: morning briefing and anomaly-only watchdog.

Autopilot is deliberately read-only.  It combines the existing read-only
briefing builder with a threshold watchdog, speaks at most one crisp warning
per breach, and pushes full reports to the local Canvas.  Untrusted external
data (notifications, RSS headlines, browser text) is only ever treated as
data: Autopilot never writes long-term memory and never invokes a mutating
tool.

Wake-lock and power rules are enforced here as well as in the voice service:
while locked (or TTS is disabled) every proactive announcement is suppressed
and logged, never queued for later playback.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
from datetime import datetime

import control_state

logger = logging.getLogger("autopilot")

CONFIG_NAME = "autopilot.json"
STATE_NAME = "autopilot_state.json"
ALERT_EARCON = "error"
CORE_UNITS = (
    "starlight-voice-loop.service",
    "starlight-llm.service",
    "starlight-engine.service",
)

DEFAULT_CONFIG = {
    "enabled": True,
    "quiet_hours": "23:00-07:30",
    "morning_briefing_enabled": True,
    "alert_cooldown_minutes": 30,
    "vram_warn_mib": 5650,
    "gpu_temp_warn_c": 82,
    "disk_free_warn_pct": 10,
    "battery_warn_pct": 15,
}

_BOOL_KEYS = frozenset({"enabled", "morning_briefing_enabled"})
_INT_KEYS = {
    "alert_cooldown_minutes": (1, 1440),
    "vram_warn_mib": (256, 262144),
    "gpu_temp_warn_c": (30, 120),
    "disk_free_warn_pct": (1, 90),
    "battery_warn_pct": (1, 50),
}
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_LOCK = threading.RLock()


def config_path():
    return control_state.directory() / CONFIG_NAME


def state_path():
    return control_state.directory() / STATE_NAME


def parse_quiet_hours(value):
    if not isinstance(value, str):
        raise ValueError("quiet_hours must be HH:MM-HH:MM")
    parts = value.strip().split("-")
    if len(parts) != 2:
        raise ValueError("quiet_hours must be HH:MM-HH:MM")
    matches = [_HHMM.match(part.strip()) for part in parts]
    if not all(matches):
        raise ValueError("quiet_hours must be HH:MM-HH:MM")
    start = int(matches[0].group(1)) * 60 + int(matches[0].group(2))
    end = int(matches[1].group(1)) * 60 + int(matches[1].group(2))
    return start, end


def in_quiet_hours(now, spec):
    """True when *now* (datetime or epoch seconds) is inside quiet hours."""
    start, end = parse_quiet_hours(spec)
    if isinstance(now, (int, float)):
        now = datetime.fromtimestamp(float(now))
    minute = now.hour * 60 + now.minute
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def _normalize_config(raw):
    out = dict(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        if key not in DEFAULT_CONFIG:
            continue
        if key in _BOOL_KEYS:
            if type(value) is bool:
                out[key] = value
        elif key == "quiet_hours":
            try:
                parse_quiet_hours(value)
                out[key] = value.strip()
            except ValueError:
                pass
        elif key in _INT_KEYS:
            low, high = _INT_KEYS[key]
            if type(value) is int and low <= value <= high:
                out[key] = value
    return out


def _validate_patch(patch):
    if not isinstance(patch, dict) or not patch:
        raise ValueError("Provide at least one Autopilot setting.")
    unknown = set(patch) - set(DEFAULT_CONFIG)
    if unknown:
        raise ValueError("Unknown Autopilot setting: " + ", ".join(sorted(unknown)))
    out = {}
    for key, value in patch.items():
        if key in _BOOL_KEYS:
            if type(value) is not bool:
                raise ValueError(f"{key} must be true or false.")
        elif key == "quiet_hours":
            parse_quiet_hours(value)
            value = value.strip()
        else:
            low, high = _INT_KEYS[key]
            if type(value) is not int or not (low <= value <= high):
                raise ValueError(f"{key} must be an integer from {low} to {high}.")
        out[key] = value
    return out


def load_config():
    try:
        return _normalize_config(control_state.load(config_path()))
    except (OSError, ValueError):
        return dict(DEFAULT_CONFIG)


def save_config(data):
    normalized = _normalize_config(data)
    control_state.save(config_path(), normalized)
    return normalized


def update_config(patch):
    clean = _validate_patch(patch)
    with _LOCK:
        merged = dict(load_config())
        merged.update(clean)
        return save_config(merged)


def _load_state():
    try:
        data = control_state.load(state_path())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    out = {"last_briefing_date": None, "alerts": {}}
    date = data.get("last_briefing_date")
    if isinstance(date, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        out["last_briefing_date"] = date
    alerts = data.get("alerts")
    if isinstance(alerts, dict):
        for key, value in list(alerts.items())[:64]:
            if isinstance(key, str) and isinstance(value, (int, float)):
                out["alerts"][key] = float(value)
    return out


def _save_state(state):
    clean = {
        "last_briefing_date": state.get("last_briefing_date"),
        "alerts": {str(k): float(v) for k, v in list((state.get("alerts") or {}).items())[:64]},
    }
    try:
        control_state.save(state_path(), clean)
    except (OSError, ValueError) as exc:
        logger.warning("[AUTOPILOT] could not save state: %s", type(exc).__name__)


# ── read-only host snapshot ───────────────────────────────────────
def _probe_disk_free_pct():
    try:
        usage = shutil.disk_usage("/")
        if usage.total <= 0:
            return None
        return round(100.0 * usage.free / usage.total, 2)
    except OSError:
        return None


def _probe_gpu():
    try:
        from desktop import system_care
        result = system_care._probe_gpu()
    except Exception:
        return None, None
    if not isinstance(result, dict) or not result.get("available"):
        return None, None
    gpus = result.get("gpus") or []
    if not gpus or not isinstance(gpus[0], dict):
        return None, None
    gpu = gpus[0]
    used = gpu.get("memory_used_mib")
    temp = gpu.get("temperature_c")
    return (round(float(used)) if isinstance(used, (int, float)) else None,
            float(temp) if isinstance(temp, (int, float)) else None)


def _probe_battery():
    try:
        import psutil
        battery = psutil.sensors_battery()
    except Exception:
        return None, False
    if battery is None:
        return None, False
    pct = getattr(battery, "percent", None)
    plugged = bool(getattr(battery, "power_plugged", True))
    return (round(float(pct), 1) if isinstance(pct, (int, float)) else None, plugged)


def _probe_services():
    """Return only unexpectedly failed core Starlight units (bounded)."""
    import subprocess
    failed = []
    for unit in CORE_UNITS:
        try:
            proc = subprocess.run(
                ["systemctl", "--user", "show", unit, "--no-pager",
                 "--property=LoadState,ActiveState,Result"],
                capture_output=True, text=True, timeout=2.0, check=False)
        except Exception:
            continue
        info = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
        if info.get("LoadState") != "loaded":
            continue
        state = info.get("ActiveState", "")
        result = info.get("Result", "")
        if state == "failed" or result in ("exit-code", "signal", "core-dump", "timeout"):
            failed.append(unit)
    return failed


def collect_snapshot():
    """Gather a small bounded host snapshot for the watchdog."""
    vram_used, gpu_temp = _probe_gpu()
    battery_pct, battery_plugged = _probe_battery()
    return {
        "ts": time.time(),
        "disk_free_pct": _probe_disk_free_pct(),
        "vram_used_mib": vram_used,
        "gpu_temp_c": gpu_temp,
        "battery_pct": battery_pct,
        "battery_plugged": battery_plugged,
        "failed_units": _probe_services(),
    }


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def anomalies(snapshot, config=None):
    """Pure threshold evaluation.  Returns only genuine breaches."""
    cfg = _normalize_config(config if config is not None else load_config())
    if not isinstance(snapshot, dict):
        return []
    out = []
    failed = snapshot.get("failed_units")
    if not isinstance(failed, list) and isinstance(snapshot.get("services"), dict):
        failed = [unit for unit, state in snapshot["services"].items()
                  if state in ("failed", "crashed")]
    for unit in (failed or [])[:4]:
        if isinstance(unit, str) and unit.strip():
            name = unit.replace(".service", "")
            out.append({
                "key": f"service:{unit}",
                "kind": "service",
                "message": f"Core service {name} has crashed or failed.",
            })
    temp = _number(snapshot.get("gpu_temp_c"))
    if temp is not None and temp > cfg["gpu_temp_warn_c"]:
        out.append({
            "key": "gpu_temp",
            "kind": "gpu_temp",
            "message": (f"GPU temperature is {temp:.0f} degrees, above the "
                        f"{cfg['gpu_temp_warn_c']} degree limit."),
        })
    vram = _number(snapshot.get("vram_used_mib"))
    if vram is not None and vram > cfg["vram_warn_mib"]:
        out.append({
            "key": "vram",
            "kind": "vram",
            "message": (f"GPU memory use is {vram:.0f} MiB, above the "
                        f"{cfg['vram_warn_mib']} MiB limit."),
        })
    disk = _number(snapshot.get("disk_free_pct"))
    if disk is not None and disk < cfg["disk_free_warn_pct"]:
        out.append({
            "key": "disk",
            "kind": "disk",
            "message": (f"Root disk free space is {disk:.1f} percent, below the "
                        f"{cfg['disk_free_warn_pct']} percent limit."),
        })
    battery = _number(snapshot.get("battery_pct"))
    plugged = snapshot.get("battery_plugged")
    discharging = snapshot.get("battery_discharging")
    if battery is not None and battery < cfg["battery_warn_pct"]:
        if discharging is True or (discharging is None and plugged is False):
            out.append({
                "key": "battery",
                "kind": "battery",
                "message": (f"Battery is at {battery:.0f} percent and discharging, "
                            f"below the {cfg['battery_warn_pct']} percent limit."),
            })
    return out


class Autopilot:
    """Stateful coordinator used by the voice service and tests."""

    def __init__(self, *, now_fn=None, config_path_override=None,
                 state_path_override=None, snapshot_fn=None,
                 briefing_fn=None, wake_lock_check=None,
                 speech_blocked_check=None, power_llm_enabled=None,
                 power_transitioning=None, earcon_fn=None):
        self.now_fn = now_fn or (lambda: datetime.now())
        self._config_override = Path(config_path_override) if config_path_override else None
        self._state_override = Path(state_path_override) if state_path_override else None
        self.snapshot_fn = snapshot_fn
        self.briefing_fn = briefing_fn
        self.wake_lock_check = wake_lock_check
        self.speech_blocked_check = speech_blocked_check
        self.power_llm_enabled = power_llm_enabled
        self.power_transitioning = power_transitioning
        self.earcon_fn = earcon_fn

    # -- storage helpers (overridable for isolated tests) --
    def _config_path(self):
        return self._config_override or config_path()

    def _state_path(self):
        return self._state_override or state_path()

    def _load_config(self):
        if self._config_override is not None:
            try:
                data = control_state.load(self._config_path())
            except (OSError, ValueError):
                data = {}
            return _normalize_config(data)
        return load_config()

    def _update_config(self, patch):
        clean = _validate_patch(patch)
        with _LOCK:
            merged = dict(self._load_config())
            merged.update(clean)
            normalized = _normalize_config(merged)
            if self._config_override is not None:
                control_state.save(self._config_path(), normalized)
            else:
                save_config(normalized)
            return normalized

    def _load_state(self):
        if self._state_override is None and self._config_override is None:
            return _load_state()
        try:
            data = control_state.load(self._state_path())
        except (OSError, ValueError):
            data = {}
        out = {"last_briefing_date": None, "alerts": {}}
        if isinstance(data, dict):
            date = data.get("last_briefing_date")
            if isinstance(date, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", date):
                out["last_briefing_date"] = date
            alerts = data.get("alerts")
            if isinstance(alerts, dict):
                for key, value in list(alerts.items())[:64]:
                    if isinstance(key, str) and isinstance(value, (int, float)):
                        out["alerts"][key] = float(value)
        return out

    def _save_state(self, state):
        if self._state_override is None and self._config_override is None:
            _save_state(state)
            return
        clean = {
            "last_briefing_date": state.get("last_briefing_date"),
            "alerts": {str(k): float(v) for k, v in
                       list((state.get("alerts") or {}).items())[:64]},
        }
        try:
            control_state.save(self._state_path(), clean)
        except (OSError, ValueError) as exc:
            logger.warning("[AUTOPILOT] could not save state: %s", type(exc).__name__)

    # -- guards --
    def _locked(self):
        if self.wake_lock_check is not None:
            return bool(self.wake_lock_check())
        try:
            import wake_lock
            return bool(wake_lock.locked() or wake_lock.speech_blocked())
        except Exception:
            return True

    def _speech_blocked(self):
        if self.speech_blocked_check is not None:
            return bool(self.speech_blocked_check())
        try:
            import wake_lock
            return bool(wake_lock.speech_blocked())
        except Exception:
            return True

    def _llm_enabled(self):
        if self.power_llm_enabled is not None:
            return bool(self.power_llm_enabled())
        try:
            import power_modes
            return bool(power_modes.enabled("llm"))
        except Exception:
            return True

    def _transitioning(self):
        if self.power_transitioning is not None:
            return bool(self.power_transitioning())
        try:
            import power_modes
            return bool(power_modes.manager().transitioning)
        except Exception:
            return False

    # -- public API --
    def status(self, now=None):
        cfg = self._load_config()
        state = self._load_state()
        moment = now if now is not None else self.now_fn()
        return {
            "enabled": cfg["enabled"],
            "quiet_hours": cfg["quiet_hours"],
            "in_quiet_hours": in_quiet_hours(moment, cfg["quiet_hours"]),
            "morning_briefing_enabled": cfg["morning_briefing_enabled"],
            "alert_cooldown_minutes": cfg["alert_cooldown_minutes"],
            "vram_warn_mib": cfg["vram_warn_mib"],
            "gpu_temp_warn_c": cfg["gpu_temp_warn_c"],
            "disk_free_warn_pct": cfg["disk_free_warn_pct"],
            "battery_warn_pct": cfg["battery_warn_pct"],
            "last_briefing_date": state.get("last_briefing_date"),
            "alerted": sorted((state.get("alerts") or {}).keys()),
        }

    def configure(self, patch):
        return {"ok": True, "config": self._update_config(patch),
                "status": self.status()}

    def morning_briefing(self, speak_fn=None, *, now=None, force=False):
        """Speak the once-per-day briefing when due; return a receipt or None."""
        cfg = self._load_config()
        if not cfg["enabled"] or not cfg["morning_briefing_enabled"]:
            return None
        moment = now if now is not None else self.now_fn()
        day = moment.strftime("%Y-%m-%d") if hasattr(moment, "strftime") else datetime.fromtimestamp(moment).strftime("%Y-%m-%d")
        state = self._load_state()
        if not force and state.get("last_briefing_date") == day:
            return None
        if in_quiet_hours(moment, cfg["quiet_hours"]):
            return None
        if self._locked() or self._speech_blocked():
            logger.info("[AUTOPILOT] morning briefing suppressed by wake lock or TTS off; not queued")
            return None
        if not self._llm_enabled() or self._transitioning():
            logger.info("[AUTOPILOT] morning briefing deferred by power mode")
            return None
        try:
            if self.briefing_fn is not None:
                receipt = self.briefing_fn("daily")
            else:
                from brain import briefing
                receipt = briefing.build_briefing("daily")
        except Exception as exc:
            logger.warning("[AUTOPILOT] briefing failed: %s", type(exc).__name__)
            return None
        if not isinstance(receipt, dict) or receipt.get("status") != "completed":
            return None
        spoken = receipt.get("spoken") or receipt.get("message") or ""
        if not isinstance(spoken, str) or not spoken.strip():
            spoken = "Your briefing is ready in Starlight Canvas."
        spoken = " ".join(spoken.split())[:700]
        if speak_fn is not None:
            try:
                speak_fn(spoken)
            except Exception as exc:
                logger.warning("[AUTOPILOT] briefing speak failed: %s", type(exc).__name__)
                return None
        state["last_briefing_date"] = day
        with _LOCK:
            self._save_state(state)
        logger.info("[AUTOPILOT] morning briefing delivered for %s", day)
        return {
            "kind": "morning_briefing",
            "date": day,
            "spoken": spoken,
            "briefing": receipt,
            "canvas": receipt.get("canvas"),
        }

    def check_anomalies(self, snapshot=None, *, speak_fn=None, earcon_fn=None,
                        now=None, config=None):
        """Speak a single warning + earcon for the first new threshold breach."""
        cfg = _normalize_config(config if config is not None else self._load_config())
        if not cfg["enabled"]:
            return []
        if self._locked() or self._speech_blocked():
            logger.info("[AUTOPILOT] anomaly speech suppressed by wake lock or TTS off; not queued")
            return []
        if snapshot is None:
            snapshot = self.snapshot_fn() if self.snapshot_fn is not None else collect_snapshot()
        found = anomalies(snapshot, cfg)
        if not found:
            return []
        moment = now if isinstance(now, (int, float)) else (
            now.timestamp() if now is not None else self.now_fn().timestamp())
        cooldown = cfg["alert_cooldown_minutes"] * 60.0
        state = self._load_state()
        alerted = state.setdefault("alerts", {})
        due = []
        for item in found:
            last = alerted.get(item["key"], 0.0)
            if moment - float(last) >= cooldown:
                due.append(item)
        if not due:
            return []
        item = due[0]
        if earcon_fn is None:
            earcon_fn = self.earcon_fn or self._default_earcon
        if earcon_fn is not None:
            try:
                earcon_fn(ALERT_EARCON)
            except Exception as exc:
                logger.warning("[AUTOPILOT] earcon failed: %s", type(exc).__name__)
        delivered = True
        if speak_fn is not None:
            try:
                delivered = speak_fn(item["message"]) is not False
            except Exception as exc:
                logger.warning("[AUTOPILOT] alert speak failed: %s", type(exc).__name__)
                delivered = False
        if not delivered:
            return []
        alerted[item["key"]] = float(moment)
        # Keep state bounded.
        if len(alerted) > 32:
            for key in sorted(alerted, key=lambda k: alerted[k])[:-32]:
                alerted.pop(key, None)
        with _LOCK:
            self._save_state(state)
        logger.info("[AUTOPILOT] alert %s: %s", item["key"], item["message"][:120])
        return [dict(item, ts=moment)]

    @staticmethod
    def _default_earcon(cue):
        try:
            from desktop import os_control
            return os_control.play_sound(cue)
        except Exception:
            return None

    def tick(self, speak_fn=None, *, now=None, snapshot_fn=None, earcon_fn=None):
        """Run one proactive pass (called from the heartbeat loop)."""
        briefing_receipt = self.morning_briefing(speak_fn, now=now)
        if briefing_receipt is not None:
            return {"briefing": briefing_receipt, "alerts": []}
        snapshot = snapshot_fn() if snapshot_fn is not None else (
            self.snapshot_fn() if self.snapshot_fn is not None else None)
        alerts = self.check_anomalies(snapshot, speak_fn=speak_fn,
                                      earcon_fn=earcon_fn, now=now)
        return {"briefing": None, "alerts": alerts}


_DEFAULT = None
_DEFAULT_LOCK = threading.Lock()


def get_autopilot():
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = Autopilot()
        return _DEFAULT


def reset_for_tests():
    global _DEFAULT
    with _DEFAULT_LOCK:
        _DEFAULT = None


def status():
    return get_autopilot().status()
