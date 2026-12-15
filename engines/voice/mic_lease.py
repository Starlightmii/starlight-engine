"""Microphone ownership lease with fencing tokens.

Improvements over "owner + heartbeat + expiry":
  * Every acquire increments a TOKEN. Heartbeat / release must present the
    token, so a stale owner (old TUI, late teardown callback) can never
    extend or release a NEWER owner's lease.
  * Mute is DERIVED from the lease (`muted_for(consumer)`), never stored as a
    separate boolean that can be left behind. An expired lease mutes nobody.
  * The clock is CLOCK_BOOTTIME on Linux: it keeps counting during laptop
    suspend, so a lease taken before suspend expires after resume instead of
    looking fresh. It is also immune to wall-clock steps (NTP, timezone).
  * Heartbeat interval defaults to ttl/3. If the heartbeat period equals the
    TTL, one late heartbeat is enough to flap ownership.

Wired in main.py (2026-10-18): POST /config mic_muted=true acquires with
preempt; the TUI4 panel heartbeat re-acquires every 5s against
MIC_MUTE_LEASE_S; the watchdog derives CONFIG["mic_muted"] from
MIC_LEASE.owner() instead of trusting stored timestamps, so a stale release
from a dead TUI can no longer unmute a newer holder (and a dead holder can no
longer mute forever).

    lease = MicLease(ttl_s=5.0)
    async with hold_mic(lease, "stt_page"):        # STT page mount ... unmount
        ...
    # voice loop, per frame:
    if lease.muted_for("voice_loop"):
        continue
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from dataclasses import dataclass
from typing import AsyncIterator, Callable

log = logging.getLogger("moonlight.mic_lease")


def boot_clock() -> float:
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


@dataclass(frozen=True)
class Grant:
    owner: str
    token: int


class MicBusy(RuntimeError):
    pass


class MicLease:
    def __init__(self, ttl_s: float = 5.0,
                 clock: Callable[[], float] = boot_clock) -> None:
        self.ttl_s = ttl_s
        self._clock = clock
        self._lock = threading.Lock()  # callers live on the loop AND on audio threads
        self._owner: str | None = None
        self._token = 0
        self._expires = 0.0
        self.history: list[tuple[float, str, str, int]] = []  # (t, event, owner, token), last 50

    def _record(self, event: str, owner: str, token: int) -> None:
        self.history.append((self._clock(), event, owner, token))
        del self.history[:-50]
        log.info("mic lease %s owner=%s token=%d", event, owner, token)

    def _live(self, now: float) -> bool:
        return self._owner is not None and now < self._expires

    @property
    def token(self) -> int:
        with self._lock:
            return self._token

    def acquire(self, owner: str, *, preempt: bool = False) -> Grant | None:
        with self._lock:
            now = self._clock()
            if self._live(now) and self._owner != owner:
                if not preempt:
                    return None
                self._record("preempted", self._owner, self._token)  # type: ignore[arg-type]
            self._token += 1
            self._owner = owner
            self._expires = now + self.ttl_s
            self._record("acquired", owner, self._token)
            return Grant(owner, self._token)

    def heartbeat(self, grant: Grant) -> bool:
        with self._lock:
            now = self._clock()
            if grant.token != self._token or not self._live(now):
                return False
            self._expires = now + self.ttl_s
            return True

    def release(self, grant: Grant) -> bool:
        with self._lock:
            if grant.token != self._token or self._owner is None:
                return False  # stale holder: a newer owner exists -- do not touch it
            self._record("released", grant.owner, grant.token)
            self._owner = None
            return True

    def owner(self) -> str | None:
        with self._lock:
            return self._owner if self._live(self._clock()) else None

    def muted_for(self, consumer: str) -> bool:
        """True only while ANOTHER live owner holds the mic."""
        current = self.owner()
        return current is not None and current != consumer


@contextlib.asynccontextmanager
async def hold_mic(
    lease: MicLease, owner: str, *, preempt: bool = True,
    heartbeat_s: float | None = None
) -> AsyncIterator[Grant]:
    """Acquire, keep alive with heartbeats, and ALWAYS release on exit
    (navigation, error, cancel)."""
    grant = lease.acquire(owner, preempt=preempt)
    if grant is None:
        raise MicBusy(f"mic held by {lease.owner()}")
    period = heartbeat_s if heartbeat_s is not None else lease.ttl_s / 3.0

    async def beat() -> None:
        while True:
            await asyncio.sleep(period)
            if not lease.heartbeat(grant):
                log.warning("mic lease lost by %s (token %d)", owner, grant.token)
                return

    task = asyncio.create_task(beat(), name=f"mic-lease-{owner}")
    try:
        yield grant
    finally:
        task.cancel()
        lease.release(grant)  # no-op if someone newer already owns the mic
