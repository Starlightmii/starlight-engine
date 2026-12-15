"""Tests for the dead-air silence floor in VADGateFireRed (2026-10-18).

The floor short-circuits FireRed ONNX inference on digital silence
(normalized RMS < silence_floor): a dead/muted mic must not buy 100Hz
NCNN runs, and must not churn phantom speech transitions.

Run:  pytest engines/voice/tests/test_vad_silence_floor.py -v
"""
import os
import sys

import numpy as np

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

from vad_gate_firered import VADGateFireRed  # noqa: E402


class FakeVAD:
    """Stands in for the raw adapter; counts process()/reset() calls."""

    def __init__(self, prob=0.9, speech=True):
        self.prob = prob
        self.speech = speech
        self.calls = 0
        self.resets = 0

    def process(self, frame):
        self.calls += 1
        return (self.prob, self.speech)

    def reset(self):
        self.resets += 1


def make_gate(prob=0.9, speech=True, silence_floor=0.001, **kw):
    # Bogus model_path → backend init fails fast and stays _vad=None;
    # the fake adapter below is what actually runs.
    gate = VADGateFireRed(
        model_path="/nonexistent-fire-red-model",
        silence_floor=silence_floor, **kw)
    fake = FakeVAD(prob, speech)
    gate._vad = fake
    return gate, fake


def _dead(n=1280):
    return np.zeros(n, dtype=np.float32)


def _live(n=1280):
    return np.random.randn(n).astype(np.float32) * 0.05


class TestSilenceFloor:
    def test_dead_air_skips_inference(self):
        gate, fake = make_gate()
        result = None
        for _ in range(3):
            result = gate.process_chunk(_dead())
        assert result["is_speech"] is False
        assert result["prob"] == 0.0
        assert fake.calls == 0, "inference ran on digital silence"
        assert gate.silence_skips == 3

    def test_live_audio_runs_inference(self):
        gate, fake = make_gate()
        gate.process_chunk(_live())
        assert fake.calls == 8  # 1280 samples / 160-sample frame
        assert gate.silence_skips == 0

    def test_dead_air_closes_open_turn(self):
        gate, fake = make_gate()
        gate.process_chunk(_live())           # 8 frames → speech_on
        assert gate.in_speech is True
        assert gate.speech_on_events == 1
        result = gate.process_chunk(_dead())
        assert result["changed"] is True      # dead air ends the turn
        assert result["is_speech"] is False
        assert gate.in_speech is False
        assert gate.speech_off_events == 1

    def test_leaving_dead_air_resets_backend(self):
        gate, fake = make_gate()
        gate.process_chunk(_dead())
        gate.process_chunk(_dead())
        assert fake.resets == 0
        gate.process_chunk(_live())
        assert fake.resets == 1, "stale DFSMN context survived the silence"
        assert gate._silence_skip_streak == 0

    def test_floor_zero_disables_guard(self):
        gate, fake = make_gate(silence_floor=0.0)
        gate.process_chunk(_dead())
        assert fake.calls == 8
        assert gate.silence_skips == 0

    def test_stats_exposes_guard(self):
        gate, _ = make_gate()
        gate.process_chunk(_dead())
        s = gate.stats()
        assert s["silence_skips"] == 1
        assert s["silence_floor"] == 0.001
