"""Event-loop stall detector for asyncio processes.

Adapted from the reference module (starlight-improvements/examples/loop_lag.py).
Run one in BOTH the ASR server and the TUI / voice-loop client process.

Why it matters here: websockets answers Ping frames and enforces Pong deadlines
from the event loop. If a loop is blocked (synchronous model call, blocking I/O,
heavy rendering, time.sleep, a lock wait ...) for longer than ping_timeout, the
side that is waiting for a Pong declares "keepalive ping timeout" and closes
with code 1011. A stall detector tells you WHICH process stalled, for HOW LONG
and -- with dump_stack_after_s -- on WHICH LINE.

    monitor = LoopLagMonitor(name="asr-server", warn_ms=200, dump_stack_after_s=2.0)
    monitor.start()              # call from inside the running loop
    monitor.stats.snapshot()     # expose on /health or on the TUI Doctor page

Canonical copy lives here; the ASR server imports it as voice.loop_lag (its
systemd unit runs with cwd=engines) with a path fallback for dev runs.

Extra diagnostic switch, no code change needed:
    PYTHONASYNCIODEBUG=1  -> asyncio logs "Executing <Task ...> took 1.234 seconds"
"""
from __future__ import annotations

import asyncio
import collections
import faulthandler
import logging
import sys
import time
from typing import IO

log = logging.getLogger("starlight.loop_lag")


class LoopLagStats:
    def __init__(self, window: int = 600) -> None:
        self.samples: collections.deque[float] = collections.deque(maxlen=window)
        self.max_ms = 0.0
        self.stalls = 0
        self.last_stall_ms = 0.0
        self.last_stall_at: float | None = None  # time.monotonic()

    def record(self, lag_ms: float, stalled: bool) -> None:
        self.samples.append(lag_ms)
        self.max_ms = max(self.max_ms, lag_ms)
        if stalled:
            self.stalls += 1
            self.last_stall_ms = lag_ms
            self.last_stall_at = time.monotonic()

    def percentile(self, q: float) -> float:
        if not self.samples:
            return 0.0
        ordered = sorted(self.samples)
        return ordered[min(len(ordered) - 1, int(q / 100.0 * len(ordered)))]

    def snapshot(self) -> dict:
        age = None if self.last_stall_at is None else round(time.monotonic() - self.last_stall_at, 1)
        return {
            "loop_lag_p50_ms": round(self.percentile(50), 1),
            "loop_lag_p99_ms": round(self.percentile(99), 1),
            "loop_lag_max_ms": round(self.max_ms, 1),
            "loop_stalls": self.stalls,
            "last_stall_ms": round(self.last_stall_ms, 1),
            "last_stall_age_s": age,
        }


class LoopLagMonitor:
    """Sleeps `interval_s` over and over and measures how late it wakes up."""

    def __init__(
        self,
        name: str = "loop",
        interval_s: float = 0.1,
        warn_ms: float = 200.0,
        dump_stack_after_s: float | None = None,
        dump_file: IO[str] | None = None,
    ) -> None:
        self.name = name
        self.interval_s = interval_s
        self.warn_ms = warn_ms
        # faulthandler's watchdog is process-global: enable stack dumps in ONE monitor per process.
        # In a TUI process stderr may be captured by the UI -> pass an opened log file instead.
        self.dump_stack_after_s = dump_stack_after_s
        self.dump_file = dump_file
        self.stats = LoopLagStats()
        self._task: asyncio.Task | None = None

    def start(self) -> asyncio.Task:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run(), name=f"loop-lag-{self.name}")
        return self._task

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        rearm_every = (self.dump_stack_after_s or 0.0) / 2.0
        last_arm = float("-inf")
        try:
            while True:
                started = loop.time()
                if self.dump_stack_after_s and started - last_arm >= rearm_every:
                    # Watchdog thread: if the loop does not come back to re-arm in time, the stack of
                    # every thread is written out WHILE the stall is happening -> the blocking line.
                    faulthandler.dump_traceback_later(
                        self.dump_stack_after_s, repeat=False, file=self.dump_file or sys.stderr
                    )
                    last_arm = started
                await asyncio.sleep(self.interval_s)
                lag_ms = max(0.0, (loop.time() - started - self.interval_s) * 1000.0)
                stalled = lag_ms >= self.warn_ms
                self.stats.record(lag_ms, stalled)
                if stalled:
                    log.warning("[%s] event loop stalled %.0f ms (stall #%d)", self.name, lag_ms, self.stats.stalls)
        finally:
            if self.dump_stack_after_s:
                faulthandler.cancel_dump_traceback_later()


def enable_slow_callback_log(threshold_s: float = 0.1) -> None:
    """Diagnostic only (adds overhead): log every callback / task step slower than threshold_s."""
    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    loop.slow_callback_duration = threshold_s
    logging.getLogger("asyncio").setLevel(logging.WARNING)
