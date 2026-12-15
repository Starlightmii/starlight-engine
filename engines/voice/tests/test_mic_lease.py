"""Tests for MicLease fencing (3.1).

Run:  pytest engines/voice/tests/test_mic_lease.py -v
"""
import asyncio
import os
import sys
import time

import pytest

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

from mic_lease import Grant, MicBusy, MicLease, boot_clock, hold_mic  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_acquire_release_and_history():
    clk = FakeClock()
    lease = MicLease(ttl_s=10.0, clock=clk)
    g = lease.acquire("a")
    assert g == Grant("a", 1)
    assert lease.owner() == "a"
    assert lease.muted_for("voice_loop") and not lease.muted_for("a")
    assert not lease.release(Grant("a", 0))          # never-issued token
    assert lease.release(g)
    assert lease.owner() is None
    assert lease.muted_for("voice_loop") is False    # expired/released mutes nobody
    events = [e[1] for e in lease.history]
    assert events == ["acquired", "released"]


def test_no_preempt_when_not_requested():
    clk = FakeClock()
    lease = MicLease(ttl_s=10.0, clock=clk)
    assert lease.acquire("a") is not None
    assert lease.acquire("b") is None                 # busy
    assert lease.owner() == "a"


def test_preempt_and_stale_owner_cannot_release_the_new_one():
    clk = FakeClock()
    lease = MicLease(ttl_s=10.0, clock=clk)
    ga = lease.acquire("old_tui")
    gb = lease.acquire("new_tui", preempt=True)
    assert gb is not None and gb.token == ga.token + 1
    # the old holder wakes up late and tries to let go of "its" mic
    assert not lease.heartbeat(ga)
    assert not lease.release(ga)
    assert lease.owner() == "new_tui"                 # fencing held
    assert lease.release(gb)
    assert lease.owner() is None


def test_expiry_needs_no_release_and_stale_heartbeat_fails():
    clk = FakeClock()
    lease = MicLease(ttl_s=20.0, clock=clk)
    g = lease.acquire("tui4:stt")
    clk.t += 19.9
    assert lease.heartbeat(g)                          # renewed in time
    clk.t += 19.9
    assert lease.owner() == "tui4:stt"
    clk.t += 20.1                                      # no renewal -> expired
    assert lease.owner() is None
    assert not lease.heartbeat(g)
    # a re-appearing TUI acquires again with a NEW token; old grant is dead
    g2 = lease.acquire("tui4:stt")
    assert g2.token == g.token + 1
    assert not lease.release(g)


def test_hold_mic_heartbeats_releases_and_raises_when_busy():
    async def scenario():
        lease = MicLease(ttl_s=0.3)
        async with hold_mic(lease, "stt_page", preempt=False,
                            heartbeat_s=0.05):
            await asyncio.sleep(0.5)                   # > ttl: heartbeats kept it
            assert lease.owner() == "stt_page"
        assert lease.owner() is None                   # released on exit

        async with hold_mic(lease, "first", preempt=False):
            with pytest.raises(MicBusy):
                async with hold_mic(lease, "second", preempt=False):
                    pass
        assert lease.owner() is None

    asyncio.run(scenario())


def test_boot_clock_ticks_forward():
    t0 = boot_clock()
    time.sleep(0.01)
    assert boot_clock() > t0
