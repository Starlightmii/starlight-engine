"""Tests for the event-loop stall detector (loop_lag) — 2026-10-18.

The 1011 keepalive storm needs attribution: this monitor is the instrument
that says WHICH process stalled and for how long. These tests pin the
recording math, the stall accounting and the snapshot contract that the
ASR /health endpoint and the TUI expose.

Run:  pytest engines/voice/tests/test_loop_lag.py -v
"""
import asyncio
import os
import sys
import time

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

from loop_lag import LoopLagMonitor, LoopLagStats  # noqa: E402


def test_stats_record_and_snapshot_contract():
    s = LoopLagStats(window=3)
    for lag in (5.0, 250.0, 10.0):
        s.record(lag, stalled=lag >= 200.0)
    snap = s.snapshot()
    for key in ("loop_lag_p50_ms", "loop_lag_p99_ms", "loop_lag_max_ms",
                "loop_stalls", "last_stall_ms", "last_stall_age_s"):
        assert key in snap
    assert snap["loop_lag_max_ms"] == 250.0
    assert snap["loop_stalls"] == 1
    assert snap["last_stall_ms"] == 250.0
    assert snap["last_stall_age_s"] is not None


def test_stats_window_and_empty():
    s = LoopLagStats(window=2)
    s.record(1.0, False)
    s.record(2.0, False)
    s.record(3.0, False)      # evicts 1.0
    assert min(s.samples) == 2.0
    assert LoopLagStats().snapshot()["last_stall_age_s"] is None


async def _run_monitor(warn_ms: float, block_s: float) -> dict:
    mon = LoopLagMonitor(name="test", interval_s=0.02, warn_ms=warn_ms)
    mon.start()
    await asyncio.sleep(0.05)          # let it settle on a quiet loop
    time.sleep(block_s)                # a REAL stall: the loop cannot wake
    await asyncio.sleep(0.05)
    snap = mon.stats.snapshot()
    await mon.stop()
    return snap


def test_monitor_detects_stall():
    snap = asyncio.run(_run_monitor(warn_ms=200.0, block_s=0.3))
    assert snap["loop_stalls"] >= 1
    assert snap["loop_lag_max_ms"] >= 250.0


def test_monitor_clean_loop_no_stalls():
    snap = asyncio.run(_run_monitor(warn_ms=200.0, block_s=0.0))
    assert snap["loop_stalls"] == 0
    assert snap["loop_lag_max_ms"] < 200.0


def test_monitor_start_idempotent_and_stop():
    async def scenario():
        mon = LoopLagMonitor(name="test", interval_s=0.02)
        t1 = mon.start()
        t2 = mon.start()
        assert t1 is t2
        await mon.stop()
        assert mon._task is None
    asyncio.run(scenario())
