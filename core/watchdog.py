#!/usr/bin/env python3
"""Starlight Engine Watchdog — Self-healing resilience.

Pings all critical services every 5 seconds. If any service wedges
(stops responding, returns non-200, or crashes), the watchdog:
1. Logs the event
2. Executes systemctl --user restart <service> automatically
3. Fires a SystemStatus event on the Event Bus so the TUI/API can show alerts
4. Persists a heartbeat log for post-mortem analysis
"""

import asyncio
import logging
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from core.event_bus import get_bus, system_status, TAG_SYSTEM_STATUS

logger = logging.getLogger("starlight.watchdog")

# ── Configuration ────────────────────────────────────────────────────

SERVICES: Dict[str, str] = {
    "asr": "starlight-asr.service",          # :8780 (Parakeet-Unified 0.6B buffered streaming)
    "tts": "moonlight-tts.service",          # :9880
    "rvc": "moonlight-tts-rvc.service",      # :9882 (optional)
    "kokoro": "moonlight-tts-kokoro.service",# :9881 (optional)
}

PING_ENDPOINTS: Dict[str, str] = {
    "asr": "http://127.0.0.1:8780/health/ready",
    "tts": "http://127.0.0.1:9880/health",
    "rvc": "http://127.0.0.1:9882/health",
    "kokoro": "http://127.0.0.1:9881/health",
}

PING_INTERVAL = 5.0  # seconds
MAX_FAILURES = 3     # restart after N consecutive failures
HEARTBEAT_LOG = "/home/starlight/.hermes/moonlight-tts/watchdog-heartbeat.log"


# ── State ────────────────────────────────────────────────────────────

_failure_counts: Dict[str, int] = {}
_watchdog_task: Optional[asyncio.Task] = None
_shutdown_requested = False


# ── Helpers ────────────────────────────────────────────────────────────

def _log_heartbeat(service: str, status: str, details: str = "") -> None:
    """Append a heartbeat line to the persistent log."""
    line = f"{datetime.now().isoformat()} | {service} | {status}"
    if details:
        line += f" | {details}"
    try:
        os.makedirs(os.path.dirname(HEARTBEAT_LOG), exist_ok=True)
        with open(HEARTBEAT_LOG, "a") as f:
            f.write(line + "\n")
    except Exception as e:
        logger.debug(f"Could not write heartbeat log: {e}")


def _ping(endpoint: str) -> Tuple[bool, str]:
    """Ping a single HTTP endpoint. Returns (ok, status_text)."""
    import urllib.request
    try:
        req = urllib.request.Request(endpoint, method="GET")
        with urllib.request.urlopen(req, timeout=3) as resp:
            code = resp.getcode()
            body = resp.read().decode(errors="ignore")[:80]
            return code == 200, f"HTTP {code}: {body}"
    except Exception as e:
        return False, str(e)[:60]


def _restart_service(service_key: str, service_name: str) -> None:
    """Restart a systemd user service."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "restart", service_name],
            capture_output=True, text=True, timeout=15,
        )
        ok = result.returncode == 0
        output = result.stdout[:100] if ok else result.stderr[:100]
        logger.info(f"[watchdog] Restarted {service_key} ({service_name}): {output}")
        _log_heartbeat(service_key, "restarted", output)
    except Exception as e:
        logger.error(f"[watchdog] Failed to restart {service_key}: {e}")
        _log_heartbeat(service_key, "restart_failed", str(e))


# ── Core Watchdog Logic ──────────────────────────────────────────────

async def _watchdog_iteration() -> None:
    """Run one round of pings + possible restarts."""
    for key, service_name in SERVICES.items():
        endpoint = PING_ENDPOINTS.get(key)
        if not endpoint:
            continue

        ok, status = _ping(endpoint)
        now = time.time()

        if ok:
            # Success — reset failure counter
            _failure_counts[key] = 0
            _log_heartbeat(key, "ok", status)
        else:
            # Failure — increment counter
            _failure_counts[key] = _failure_counts.get(key, 0) + 1
            logger.warning(
                f"[watchdog] {key} failure #"
                f"{_failure_counts[key]}/{MAX_FAILURES}: {status}"
            )
            _log_heartbeat(key, "failed", status)

            if _failure_counts[key] >= MAX_FAILURES:
                logger.critical(
                    f"[watchdog] {key} exceeded max failures — restarting"
                )
                _restart_service(key, service_name)
                _failure_counts[key] = 0  # reset after restart action

    # Publish system status so TUI/API can show green/red indicator
    bus = get_bus()
    failed = [k for k, v in _failure_counts.items() if v >= 1]
    details = f"failures: {failed}" if failed else "all ok"
    await system_status(f"watchdog check — {details}", {"checks": PING_INTERVAL})


# ── Main Watchdog Loop ───────────────────────────────────────────────

async def watchdog_loop() -> None:
    """Run forever, pinging every PING_INTERVAL seconds."""
    global _watchdog_task, _shutdown_requested

    logger.info(f"[watchdog] Starting watchdog loop — interval {PING_INTERVAL}s")
    _log_heartbeat("watchdog", "started", f"interval={PING_INTERVAL}")

    while not _shutdown_requested:
        try:
            await _watchdog_iteration()
        except Exception as e:
            logger.error(f"[watchdog] iteration error: {e}")
        await asyncio.sleep(PING_INTERVAL)


def start_watchdog() -> asyncio.Task:
    """Call once from main.py to launch the watchdog in the background."""
    global _watchdog_task
    loop = asyncio.get_event_loop()
    _watchdog_task = loop.create_task(watchdog_loop())
    return _watchdog_task


def stop_watchdog() -> None:
    """Call from main.py shutdown hook."""
    global _shutdown_requested
    _shutdown_requested = True
    if _watchdog_task:
        _watchdog_task.cancel()


# ── Signal handler for clean init ──────────────────────────────────────

def setup_signal_handlers() -> None:
    """Allow Ctrl+C to stop the watchdog gracefully."""

    def _handle_sigint(signum, frame):
        logger.info("[watchdog] Received SIGINT — shutting down")
        stop_watchdog()

    signal.signal(signal.SIGINT, _handle_sigint)
    signal.signal(signal.SIGTERM, _handle_sigint)