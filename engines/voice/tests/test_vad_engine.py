"""VADEngine — FireRed-driven turn-end timing (2026-10-18).

Silero was removed (user directive: FireRed is the only VAD). The engine is
now a pure timing state machine: it consumes the gate verdict via feed() and
decides when the silence run closes the turn (semantic fire_after +
endpoint_fn + callbacks). These tests pin that contract without any model.
"""
import os
import sys
import unittest
from unittest import mock

VOICE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, VOICE)

import vad_engine  # noqa: E402
from vad_engine import VADEngine  # noqa: E402


class _FakeSemantic:
    def __init__(self, complete):
        self._complete = complete

    def is_complete(self):
        return self._complete


def _clock(*ts):
    """Fake time.time(): yields ts in order, then repeats the last value.

    Repeats instead of raising StopIteration because WARNING-level logging
    also calls time.time() for the LogRecord timestamp.
    """
    seq = list(ts)

    def _t():
        return seq.pop(0) if len(seq) > 1 else seq[0]

    return _t


class TestVADEngineTiming(unittest.TestCase):
    def test_speech_onset_fires_callback_once(self):
        vad = VADEngine()
        fired = []
        vad.on_speech_detected = lambda d: fired.append(d)
        vad.feed(True, 0.9)
        vad.feed(True, 0.95)
        self.assertTrue(vad.is_speaking)
        self.assertEqual(len(fired), 1)

    def test_no_fire_before_silence_threshold(self):
        vad = VADEngine(silence_threshold=0.7)
        fired = []
        vad.on_silence_detected = lambda d: fired.append(d)
        with mock.patch.object(vad_engine.time, "time",
                               side_effect=_clock(100.0, 100.1, 100.5, 100.9)):
            vad.feed(True, 0.9)    # t=100.0 onset
            vad.feed(False, 0.1)   # 0.1s silence — below
            vad.feed(False, 0.1)   # 0.5s — still below
            vad.feed(False, 0.05)  # 0.9s — fires
        self.assertFalse(vad.is_speaking)
        self.assertEqual(len(fired), 1)

    def test_semantic_incomplete_holds_longer(self):
        vad = VADEngine(silence_threshold=0.7, semantic_enabled=True,
                        semantic_min_silence=0.3, semantic_max_hold=1.2)
        vad.semantic_vad = _FakeSemantic(complete=False)
        fired = []
        vad.on_silence_detected = lambda d: fired.append(d)
        with mock.patch.object(vad_engine.time, "time",
                               side_effect=_clock(200.0, 200.4, 200.7, 201.3)):
            vad.feed(True, 0.9)    # t=200.0
            vad.feed(False, 0.1)   # 0.4s — below hold (1.2)
            vad.feed(False, 0.1)   # 0.7s — still below
            vad.feed(False, 0.1)   # 1.3s — fires
        self.assertEqual(len(fired), 1)

    def test_semantic_complete_fires_early(self):
        vad = VADEngine(silence_threshold=0.7, semantic_enabled=True,
                        semantic_min_silence=0.3, semantic_max_hold=1.2)
        vad.semantic_vad = _FakeSemantic(complete=True)
        fired = []
        vad.on_silence_detected = lambda d: fired.append(d)
        with mock.patch.object(vad_engine.time, "time",
                               side_effect=_clock(300.0, 300.35)):
            vad.feed(True, 0.9)    # t=300.0
            vad.feed(False, 0.1)   # 0.35s >= 0.3 — fires
        self.assertEqual(len(fired), 1)

    def test_endpoint_fn_can_shorten(self):
        vad = VADEngine(silence_threshold=0.7)
        vad.endpoint_fn = lambda fire_after: 0.25
        fired = []
        vad.on_silence_detected = lambda d: fired.append(d)
        with mock.patch.object(vad_engine.time, "time",
                               side_effect=_clock(400.0, 400.3)):
            vad.feed(True, 0.9)
            vad.feed(False, 0.1)   # 0.3s >= 0.25 — fires
        self.assertEqual(len(fired), 1)

    def test_endpoint_fn_error_falls_back_to_threshold(self):
        vad = VADEngine(silence_threshold=0.7)
        def bad(_):
            raise RuntimeError("boom")
        vad.endpoint_fn = bad
        fired = []
        vad.on_silence_detected = lambda d: fired.append(d)
        with mock.patch.object(vad_engine.time, "time",
                               side_effect=_clock(500.0, 500.3)):
            vad.feed(True, 0.9)
            vad.feed(False, 0.1)   # endpoint_fn fails → 0.7s threshold holds
        self.assertEqual(len(fired), 0)
        self.assertTrue(vad.is_speaking)

    def test_reset_clears_state(self):
        vad = VADEngine()
        vad.feed(True, 0.9)
        vad.reset()
        self.assertFalse(vad.is_speaking)
        self.assertEqual(vad.stats()["silence_duration"], 0.0)

    def test_stats_report_firered_source(self):
        st = VADEngine().stats()
        self.assertIn("FireRed", st["source"])
        self.assertTrue(st["loaded"])
        self.assertIn("silence_duration", st)


if __name__ == "__main__":
    unittest.main()
