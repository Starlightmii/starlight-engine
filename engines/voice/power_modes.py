"""Process-level power control for the three local engines.

Only the voice coordinator writes intent. Readers (including the systemd
ExecCondition) never need CUDA and never start a service. Unit state, health,
and GPU accounting are observed separately from the persisted request.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import control_state

MODES = {
    "boost": {"stt": True, "tts": True, "llm": True},
    "balanced": {"stt": False, "tts": True, "llm": True},
    "power_save": {"stt": False, "tts": False, "llm": False},
}
UNITS = {"stt": "parakeet-asr.service", "tts": "starlight-ggml-tts.service",
         "llm": "starlight-llm.service"}
ASR_UNITS = {"starlight-asr.service", "parakeet-asr.service"}
HEALTH = {"stt": (8780, "/health/ready"), "tts": (9880, "/health"), "llm": (8081, "/health")}


def _target(mode):
    if mode == "stt_off":
        mode = "balanced"
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("Choose boost, balanced, or power_save.")
    return MODES[mode].copy()


def mode_for(components):
    return next((name for name, flags in MODES.items() if flags == components), "custom")


def _read_target(path):
    data = control_state.load(path)
    if not data:
        return _target("boost")
    flags = data.get("components")
    if not isinstance(flags, dict) or flags.keys() != UNITS.keys() or any(
            type(v) is not bool for v in flags.values()) or mode_for(flags) != data.get("mode"):
        raise ValueError("Invalid power state")
    return flags


def _run(*args, timeout=3.0):
    proc = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout,
                          check=False, env={**os.environ, "LC_ALL": "C"})
    if proc.returncode:
        raise OSError(f"{args[0]} failed ({proc.returncode})")
    return proc.stdout


def _http(port, path, body=None, timeout=1.0):
    # No redirects, netrc, proxy, configured cloud endpoint or forwarded tokens.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST" if body is not None else "GET", path,
                     json.dumps(body) if body is not None else None,
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return {}
        result = json.loads(response.read(65536))
        return result if isinstance(result, dict) else {}
    finally:
        conn.close()


_ERRORS = (OSError, subprocess.SubprocessError, ValueError, http.client.HTTPException)


class LocalHost:
    """Small testable boundary. No service name is supplied by a tool or a client."""

    def units(self):
        from asr_watchdog import asr_target
        _, asr = asr_target()
        if asr not in ASR_UNITS:
            raise ValueError("ASR uses an unmanaged endpoint. No services changed.")
        return dict(UNITS, stt=asr)

    def inspect(self, unit):
        if unit not in {*UNITS.values(), *ASR_UNITS}:
            raise ValueError("Unmanaged service")
        raw = _run("systemctl", "--user", "show", unit, "--no-pager",
                   "--property=LoadState,ActiveState,MainPID,ControlGroup,Result")
        info = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
        if info.get("LoadState") != "loaded":
            raise ValueError(f"{unit} is unavailable")
        pid = int(info.get("MainPID", "0"))
        pids = {pid} if pid else set()
        group = info.get("ControlGroup", "")
        if group and group.startswith("/user.slice/") and ".." not in group:
            try:
                pids.update(map(int, (Path("/sys/fs/cgroup" + group) / "cgroup.procs").read_text().split()))
            except FileNotFoundError:
                pass
        return {"state": info["ActiveState"], "pid": pid, "pids": sorted(pids),
                "result": info.get("Result", "unknown")}

    def change(self, unit, on):
        if unit not in {*UNITS.values(), *ASR_UNITS}:
            raise ValueError("Unmanaged service")
        # Start jobs can include a long ExecStartPost. Observe readiness below.
        # A synchronous stop waits for systemd's SIGTERM and reaping of the cgroup.
        _run("systemctl", "--user", "start" if on else "stop", unit,
             *(["--no-block"] if on else []), timeout=8.0 if on else 30.0)

    def healthy(self, component, unit):
        endpoint = HEALTH[component]
        if component == "stt" and unit == "parakeet-asr.service":
            endpoint = (8766, "/health")
        try:
            data = _http(*endpoint)
            if component == "tts":
                return data.get("ready") is True and not data.get("degraded")
            if component == "stt":
                return (data.get("state", data.get("status")) in ("ready", "ok", "healthy")
                        and data.get("worker_alive") is not False and data.get("ready") is not False)
            return data.get("status") == "ok"
        except _ERRORS:
            return False

    def warm(self):
        props = _http(8081, "/props", timeout=2)
        body = {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1,
                "temperature": 0, "stream": False, "chat_template_kwargs": {"enable_thinking": False}}
        if isinstance(props.get("model_alias"), str):
            body["model"] = props["model_alias"]
        reply = _http(8081, "/v1/chat/completions", body, timeout=12)
        usage = reply.get("usage")
        return (bool(reply.get("choices")) and isinstance(usage, dict)
                and usage.get("completion_tokens") == 1)

    def gpu(self):
        try:
            raw = _run("nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits")
            total = sum(int(line.strip()) for line in raw.splitlines() if line.strip())
            if not raw.strip():
                return None
            raw = _run("nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits")
            by_pid = {}
            for line in raw.splitlines():
                if line.strip():
                    pid, used = map(int, line.split(","))
                    by_pid[pid] = by_pid.get(pid, 0) + used
            return total, by_pid
        except _ERRORS:
            return None


def _gpu_view(sample, tracked):
    if sample is None:
        return {"used_mib": None, "starlight_mib": None}
    used, processes = sample
    return {"used_mib": used, "starlight_mib": sum(processes.get(pid, 0) for pid in tracked)}


@contextmanager
def _writer(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class PowerManager:
    def __init__(self, path=None, *, host=None, timeout=120.0, on_change=None):
        self.path = Path(path) if path else control_state.directory() / "power_mode.json"
        self.host = host or LocalHost()
        self.timeout = timeout
        self.on_change = on_change
        self._lock = threading.Lock()
        self.transitioning = False
        self._warmed_pid = self._failed_warm_pid = 0
        self._unreleased = {key: frozenset() for key in UNITS}
        self.last_result = None
        self._verified_at = None
        self.state_error = False
        try:
            self.desired = _read_target(self.path)
        except (ValueError, OSError):
            # No automatic power-on or watchdog restart on unreadable state.
            self.desired = _target("power_save")
            self.state_error = True

    @property
    def mode(self):
        return mode_for(self.desired)

    def telemetry(self):
        """Fast intent and last verification for the high-frequency /stats feed."""
        result = self.last_result or {}
        age = time.monotonic() - self._verified_at if self._verified_at else None
        current = (not self.transitioning and result.get("requested_mode") == self.mode
                   and age is not None and age <= 45)
        return {"requested_mode": self.mode, "components": self.desired.copy(),
                "transitioning": self.transitioning,
                "mode": result.get("mode") if current else None,
                "verified_age_s": round(age, 1) if current else None,
                "errors": result.get("errors", [])[:2] if current else []}

    def set_mode(self, mode):
        if mode == "status":
            return self.status()
        return self._change(_target(mode), None)

    def set_component(self, component, enabled):
        if not isinstance(component, str) or component not in UNITS or type(enabled) is not bool:
            raise ValueError("Choose stt, tts or llm and a boolean enabled value.")
        return self._change({component: enabled}, component)

    def restore(self, flags):
        if (not isinstance(flags, dict) or flags.keys() != UNITS.keys()
                or any(type(v) is not bool for v in flags.values())):
            raise ValueError("Invalid component state.")
        return self._change(flags, None)

    def _inspect(self, units):
        return {key: {**self.host.inspect(unit), "unit": unit} for key, unit in units.items()}

    @staticmethod
    def _pids(rows):
        return {pid for row in rows.values() for pid in row["pids"]}

    def _report(self, rows, tracked, before=None, errors=None):
        errors = list(errors or ())
        flags = self.desired.copy()
        for key, row in rows.items():
            active = row["state"] == "active" and bool(row["pid"])
            row["enabled"] = flags[key]
            row["ready"] = active and self.host.healthy(key, row["unit"])
            if flags[key]:
                if not row["ready"]:
                    errors.append(f"{key} is not ready")
            elif (row["state"] != "inactive" or row["pids"]
                  or row.get("result", "success") != "success"):
                errors.append(f"{key} has not stopped cleanly")
        if self._failed_warm_pid and self._failed_warm_pid == rows["llm"]["pid"]:
            errors.append("LLM warmup was not confirmed")
        # nvidia-smi may lag a few samples behind systemd's cgroup reaping.
        # Track previous PIDs across status polls, not just the transition
        # itself. Never report zero just because MainPID has become zero.
        removed = {k: v for k, v in self._unreleased.items() if not flags[k] and v}
        sample = self.host.gpu()
        if before is not None and removed:
            until = time.monotonic() + min(self.timeout, 2.0)
            while (sample is not None and any(ids.intersection(sample[1]) for ids in removed.values())
                   and time.monotonic() < until):
                time.sleep(.12)
                sample = self.host.gpu()
        gpu = _gpu_view(sample, tracked.union(self._pids(rows), *removed.values()))
        if sample is not None:
            for key, row in rows.items():
                pids = set(row["pids"]).union(removed.get(key, ()))
                row["gpu_mib"] = sum(sample[1].get(pid, 0) for pid in pids)
                if key in removed:
                    if removed[key].intersection(sample[1]):
                        errors.append(f"{key} is still on the GPU")
                    elif before is not None:
                        self._unreleased[key] = frozenset()
        if self.state_error:
            errors.append("Cannot read saved power state")
        if sample is None:
            errors.append("GPU usage could not be verified")
        elif self.mode == "power_save" and gpu["starlight_mib"] != 0:
            errors.append("GPU memory remains allocated")
        if before is not None and before["used_mib"] is None:
            errors.append("Initial GPU usage could not be verified")
        if self.transitioning:
            errors.append("Power transition in progress")
        result = dict(ok=not errors, mode=self.mode if not errors else "partial",
                      requested_mode=self.mode, components=rows, gpu=gpu,
                      transitioning=self.transitioning, errors=errors,
                      warmed=bool(self._warmed_pid and rows["llm"]["pid"] == self._warmed_pid))
        if before is not None:
            used, after = before["used_mib"], gpu["used_mib"]
            result.update(before_mib=used, after_mib=after,
                          freed_mib=used - after if used is not None and after is not None else None,
                          starlight_before_mib=before["starlight_mib"], starlight_after_mib=gpu["starlight_mib"])
        if not self.transitioning:
            self.last_result = result
            self._verified_at = time.monotonic()
        return result

    def _failure(self, message):
        result = {"ok": False, "mode": "partial", "requested_mode": self.mode,
                  "transitioning": self.transitioning, "errors": [message]}
        if not self.transitioning:
            self.last_result = result
            self._verified_at = time.monotonic()
        return result

    def status(self):
        try:
            return self._report(self._inspect(self.host.units()), set())
        except _ERRORS as exc:
            return self._failure(f"Service state unavailable ({type(exc).__name__})")

    def _change(self, updates, only):
        if not self._lock.acquire(blocking=False):
            return self._failure("Power transition in progress")
        try:
            with _writer(self.path):
                return self._apply(updates, only)
        except _ERRORS as exc:
            return self._failure(f"Could not complete power transition ({type(exc).__name__}). Check status.")
        finally:
            self.transitioning = False
            self._lock.release()

    def _apply(self, updates, only):
        if only is not None and self.state_error:
            return self._failure("Choose a full mode to repair the power state.")
        units = self.host.units()
        initial = self._inspect(units)
        tracked = self._pids(initial)
        before = _gpu_view(self.host.gpu(), tracked.union(*self._unreleased.values()))
        flags = {**self.desired, **updates}
        self.transitioning = True
        # Durable intent first, so crash recovery and watchdogs cannot undo a stop.
        control_state.save(self.path, {"mode": mode_for(flags), "components": flags})
        self.desired, self.state_error = flags, False
        for key, row in initial.items():
            self._unreleased[key] = (frozenset() if flags[key] else
                                     self._unreleased[key].union(row["pids"]))
        if self.on_change:
            self.on_change(flags)
        errors = []
        pending = set()
        for enabled in (False, True):
            for key in ("stt", "tts", "llm"):
                if key not in updates or flags[key] != enabled:
                    continue
                row = initial[key]
                if not enabled and row["state"] == "inactive" and not row["pids"]:
                    continue
                try:
                    if not enabled or row["state"] not in ("active", "activating"):
                        self.host.change(units[key], enabled)
                    if enabled:
                        pending.add(key)
                except _ERRORS:
                    errors.append(f"Could not {'start' if enabled else 'stop'} {units[key]}")
        deadline = time.monotonic() + self.timeout
        while pending:
            for key in tuple(pending):
                unit = units[key]
                row = self.host.inspect(unit)
                if row["state"] == "failed":
                    errors.append(f"{unit} failed")
                    pending.remove(key)
                elif row["state"] == "active" and row["pid"] and self.host.healthy(key, unit):
                    pending.remove(key)
                    if key == "llm" and self._warmed_pid != row["pid"]:
                        try:
                            warmed = self.host.warm()
                        except _ERRORS:
                            warmed = False
                        if warmed:
                            self._warmed_pid = row["pid"]
                            self._failed_warm_pid = 0
                        else:
                            self._failed_warm_pid = row["pid"]
            if not pending or time.monotonic() >= deadline:
                break
            time.sleep(0.35)
        self.transitioning = False
        return self._report(self._inspect(units), tracked, before, errors)


_DEFAULT = None
_DEFAULT_LOCK = threading.Lock()


def manager():
    global _DEFAULT
    path = control_state.directory() / "power_mode.json"
    if _DEFAULT is None or _DEFAULT.path != path:
        with _DEFAULT_LOCK:
            if _DEFAULT is None or _DEFAULT.path != path:
                _DEFAULT = PowerManager(path, on_change=_power_changed)
    return _DEFAULT


def _power_changed(flags):
    import wake_lock
    wake_lock.controller().configure(flags)


def enabled(component):
    return manager().desired[component]


def set_mode(mode):
    return manager().set_mode(mode)


def set_component(component, enabled):
    return manager().set_component(component, enabled)


def status():
    return manager().status()


def allow_start(component):
    try:
        return _read_target(control_state.directory() / "power_mode.json")[component]
    except (OSError, ValueError, KeyError):
        return False


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--check-start" or sys.argv[2] not in UNITS:
        raise SystemExit("Use the local /power API to change modes.")
    raise SystemExit(0 if allow_start(sys.argv[2]) else 1)
