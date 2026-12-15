"""Deterministic tests for the ordered playback coordinator.

No sound card, no GPU: the player is a fake that records concurrency.
The invariant under test: at most ONE active assistant playback at a time,
released in ``seq`` order within a turn.
"""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import playback as pb  # noqa: E402


class FakePlayer:
    """Tracks overlap so a test can assert it never happened."""

    def __init__(self, delay=0.05):
        self.delay = delay
        self.live = 0
        self.max_live = 0
        self.order = []
        self.lock = threading.Lock()
        self.cancelled = []

    def __call__(self, path):
        with self.lock:
            self.live += 1
            self.max_live = max(self.max_live, self.live)
        p = _Proc(self, path)
        time.sleep(self.delay)
        return p

    def _exit(self, path):
        with self.lock:
            self.live -= 1
            self.order.append(path)


class _Proc:
    def __init__(self, owner, path):
        self.owner, self.path = owner, path

    def wait(self, timeout=None):
        self.owner._exit(self.path)

    def terminate(self):
        self.owner._exit(self.path)

    kill = terminate


def _mk(**kw):
    f = FakePlayer()
    return pb.PlaybackCoordinator(play=f, grace_s=kw.pop("grace_s", 0.4),
                                  idle_ttl_s=30), f


class TestOrdering(unittest.TestCase):
    def test_sequential_segments_play_in_order(self):
        c, f = _mk()
        for i in range(4):
            c.submit("t1", i, f"s{i}.wav")
        self.assertTrue(c.wait_idle(10))
        self.assertEqual(f.order, ["s0.wav", "s1.wav", "s2.wav", "s3.wav"])

    def test_out_of_order_arrival_still_plays_in_seq_order(self):
        """Parallel synthesis finishing 3,2,1,0 must play 0,1,2,3."""
        c, f = _mk()
        for i in (3, 2, 1, 0):
            c.submit("t1", i, f"s{i}.wav")
        self.assertTrue(c.wait_idle(10))
        self.assertEqual(f.order, ["s0.wav", "s1.wav", "s2.wav", "s3.wav"])

    def test_max_one_active_playback_under_parallel_submit(self):
        """THE acceptance invariant."""
        c, f = _mk()
        ts = [threading.Thread(target=c.submit, args=("t1", i, f"s{i}.wav"))
              for i in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertTrue(c.wait_idle(15))
        self.assertEqual(f.max_live, 1)
        self.assertEqual(c.stats["max_active_playbacks"], 1)

    def test_two_turns_never_overlap(self):
        c, f = _mk()
        for i in range(3):
            threading.Thread(target=c.submit, args=("tA", i, f"A{i}")).start()
        for i in range(3):
            threading.Thread(target=c.submit, args=("tB", i, f"B{i}")).start()
        self.assertTrue(c.wait_idle(15))
        self.assertEqual(f.max_live, 1, "two personas overlapped")

    def test_persona_turns_do_not_interleave_mid_segment(self):
        """Runs of one persona must be contiguous (no A,B,A,B ping-pong)."""
        c, f = _mk()
        for i in range(3):
            c.submit("tA", i, f"A{i}")
        for i in range(3):
            c.submit("tB", i, f"B{i}")
        self.assertTrue(c.wait_idle(15))
        runs = [k for k, _ in __import__("itertools").groupby(
            p[0] for p in f.order)]
        self.assertEqual(len(runs), len(set(runs)),
                         f"persona playback interleaved: {f.order}")
        self.assertEqual(f.order[:3], ["A0", "A1", "A2"])


class TestDedup(unittest.TestCase):
    def test_duplicate_segment_is_not_played_twice(self):
        c, f = _mk()
        c.submit("t1", 0, "s0")
        c.submit("t1", 0, "s0")          # duplicate delivery
        c.submit("t1", 0, "s0")
        self.assertTrue(c.wait_idle(10))
        self.assertEqual(f.order.count("s0"), 1)

    def test_late_duplicate_after_release_is_ignored(self):
        c, f = _mk()
        c.submit("t1", 0, "s0")
        self.assertTrue(c.wait_idle(10))
        c.submit("t1", 0, "s0")          # arrives after it already played
        self.assertEqual(f.order.count("s0"), 1)
        self.assertGreaterEqual(c.stats["out_of_order"], 1)

    def test_ui_redraw_cannot_double_play(self):
        c, f = _mk()
        for _ in range(20):
            c.submit("t1", 0, "s0")
        self.assertTrue(c.wait_idle(10))
        self.assertEqual(f.order.count("s0"), 1)


class TestGapsAndFailures(unittest.TestCase):
    def test_missing_segment_does_not_stall_the_turn(self):
        """seq 1 never arrives -> 2 must still play after the grace window."""
        c, f = _mk(grace_s=0.3)
        c.submit("t1", 0, "s0.wav")
        c.submit("t1", 2, "s2.wav")          # 1 is missing
        self.assertTrue(c.wait_idle(10))
        self.assertIn("s2.wav", f.order)
        self.assertEqual(c.stats["skipped_gap"], 1)

    def test_player_error_does_not_deadlock_queue(self):
        boom = {"n": 0}

        def flaky(path):
            boom["n"] += 1
            if boom["n"] == 1:
                raise RuntimeError("device busy")
            return FakePlayer(0.01)(path)

        c = pb.PlaybackCoordinator(play=flaky, grace_s=0.3, idle_ttl_s=30)
        c.submit("t1", 0, "s0")
        c.submit("t1", 1, "s1")
        self.assertTrue(c.wait_idle(10))
        self.assertEqual(c.stats["failed"], 1)
        self.assertEqual(c.stats["played"], 1, "queue stalled after failure")

    def test_repeated_failure_does_not_leak_the_player_lock(self):
        c = pb.PlaybackCoordinator(play=lambda p: (_ for _ in ()).throw(
            OSError("no sink")), grace_s=0.2, idle_ttl_s=30)
        for i in range(5):
            c.submit("t1", i, f"s{i}")
        self.assertTrue(c.wait_idle(10))
        self.assertEqual(c.snapshot()["active_playbacks"], 0)


class TestCancellation(unittest.TestCase):
    def test_cancel_drops_pending_and_stops_player(self):
        c, f = _mk()
        c.submit("t1", 0, "s0")
        c.submit("t1", 5, "s5")          # far future, stays queued
        c.cancel("t1")
        self.assertTrue(c.wait_idle(5))
        self.assertNotIn("s5.wav", f.order)
        self.assertEqual(c.snapshot()["active_playbacks"], 0)

    def test_cancel_all_turns(self):
        c, f = _mk()
        c.submit("tA", 0, "A0")
        c.submit("tB", 0, "B0")
        c.cancel(None)
        # Cancellation is deliberately nonblocking. Queued work is dropped
        # immediately, while the worker retains ownership until spawn/exit.
        self.assertEqual(c.snapshot()["pending"], {})
        self.assertTrue(c.wait_idle(5))
        self.assertEqual(c.snapshot()["active_playbacks"], 0)

    def test_cancel_during_player_spawn(self):
        entered = threading.Event()
        release = threading.Event()
        terminated = threading.Event()

        class Proc:
            def terminate(self):
                terminated.set()
            kill = terminate
            def wait(self, timeout=None):
                return 0 if terminated.wait(2) else 1

        def spawn(path):
            entered.set()
            if not release.wait(2):
                raise RuntimeError("test spawn timed out")
            return Proc()

        c = pb.PlaybackCoordinator(play=spawn, grace_s=.1)
        c.submit("t1", 0, "first.wav")
        self.assertTrue(entered.wait(2))
        c.cancel(None)
        self.assertTrue(c.snapshot()["busy"])
        self.assertFalse(c.wait_idle(.02))
        release.set()
        self.assertTrue(c.wait_idle(5))
        self.assertTrue(terminated.is_set())
        self.assertEqual(c.stats["played"], 0)
        self.assertEqual(c.snapshot()["active_playbacks"], 0)

    def test_stale_turn_cannot_play_after_cancel(self):
        c, f = _mk()
        c.cancel("t1")
        self.assertFalse(c.submit("t1", 0, "s0"))
        self.assertTrue(c.wait_idle(5))
        c.submit("t2", 0, "s2")
        self.assertTrue(c.wait_idle(5))
        self.assertEqual(f.order, ["s2"])
        self.assertLessEqual(f.max_live, 1)

    def test_cancel_check_hook_blocks_playing(self):
        pb.set_cancel_check(lambda t: True)
        try:
            f = FakePlayer(0.0)
            c = pb.PlaybackCoordinator(play=f, grace_s=0.2, idle_ttl_s=30)
            c.submit("t1", 0, "s0")
            self.assertTrue(c.wait_idle(5))
            self.assertEqual(c.stats["played"], 0)
        finally:
            pb.set_cancel_check(None)


class TestUnordered(unittest.TestCase):
    def test_submission_without_seq_still_plays(self):
        c, f = _mk()
        c.submit("_unordered", 0, "solo.wav")
        self.assertTrue(c.wait_idle(5))
        self.assertIn("solo.wav", f.order)


if __name__ == "__main__":
    unittest.main()
