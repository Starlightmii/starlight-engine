"""GET /playing regression tests (2026-10-18).

Root cause these lock down: the Lite TTS server never implemented
GET /playing. The voice loop's tts_wait_done() polled it, got HTTPError 404,
swallowed it in a broad except and slept 0.2s until its FULL timeout (60s on
the main path, 30s in process_command, 15s on acks). Live evidence: a
2-second reply "played" from 16:37:32 to 16:38:38 (66s, loop_complete
68.984s) with barge_in.is_playing=True the whole time -- and that latch
suppresses EVERY wake trigger, so she appeared to stop listening after every
reply.

The fix has three parts, all asserted here or in
engines/voice/tests/test_tts_wait_done.py:
  1. the server exposes GET /playing backed by the playback coordinator;
  2. the coordinator snapshot reports waiting_gap so a synthesis hole cannot
     read as "idle" mid-reply;
  3. tts_wait_done falls back to /health when /playing is missing.
"""
import ast
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import playback as pb  # noqa: E402


class TestCoordinatorSnapshot(unittest.TestCase):
    def _mk(self):
        # play returns None -> playback "completes" instantly; no sound card.
        return pb.PlaybackCoordinator(play=lambda p: None,
                                      grace_s=5.0, idle_ttl_s=30)

    def test_snapshot_reports_waiting_gap_key(self):
        c = self._mk()
        self.assertIn("waiting_gap", c.snapshot())

    def test_no_gap_for_clean_sequential_turn(self):
        c = self._mk()
        c.submit("t1", 0, "a.wav")
        time.sleep(0.1)
        self.assertFalse(c.snapshot().get("waiting_gap"))

    def test_gap_detected_when_a_sequence_never_arrives(self):
        c = self._mk()
        c.submit("t1", 0, "a.wav")
        time.sleep(0.1)
        c.submit("t1", 2, "c.wav")  # hole at seq 1
        self.assertTrue(
            c.snapshot().get("waiting_gap"),
            "a waiting-on-hole turn must not read as idle mid-reply")


class TestLiteServerRoute(unittest.TestCase):
    """Source-level: importing lite_server pulls torch and loads models."""

    def setUp(self):
        self.path = os.path.join(HERE, "..", "lite_server.py")
        with open(self.path, encoding="utf-8") as fh:
            self.src = fh.read()
        self.tree = ast.parse(self.src)

    def _do_get(self):
        for fn in ast.walk(self.tree):
            if isinstance(fn, ast.FunctionDef) and fn.name == "do_GET":
                return ast.get_source_segment(self.src, fn)
        self.fail("do_GET not found")

    def test_playing_route_exists(self):
        body = self._do_get()
        self.assertIn('"/playing"', body,
                      "GET /playing must be routed (tts_wait_done polls it)")

    def test_playing_route_uses_coordinator_truth(self):
        body = self._do_get()
        self.assertIn("_COORD.snapshot()", body)
        for key in ("playing", "busy", "pending_segments", "waiting_gap",
                    "remaining_s"):
            self.assertIn(key, body)

    def test_playing_is_busy_or_pending_or_gap(self):
        body = self._do_get()
        self.assertIn("busy or pending > 0", body,
                      "idle only when nothing plays, nothing queued and no gap")


if __name__ == "__main__":
    unittest.main()
