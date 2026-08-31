"""Wake detector VAD gating tests: silence skips inference, speech runs full cadence.

cooldown=0 in tests: the default 2s cooldown would mask cadence (a fire → 2s
mute → undercounts inference). We are testing the GATE, not the cooldown.
"""
import subprocess as sp

import numpy as np

from vad_gate import VADGate
from wakeword import WakeWordDetector


def _spy(w):
    calls = {"n": 0}
    for name in list(w._onnx_sessions):
        orig = w._onnx_sessions[name]

        class Wrap:
            def __init__(self, s):
                self.s = s

            def run(self, *a, **k):
                calls["n"] += 1
                return self.s.run(*a, **k)

            def get_inputs(self):
                return self.s.get_inputs()

        w._onnx_sessions[name] = Wrap(orig)
    return calls


def _silence(seconds=2.0, sr=16000):
    return (0.002 * np.random.randn(int(seconds * sr))).astype(np.float32)


def _owner_speech():
    raw = sp.run(
        ["ffmpeg", "-i", "/home/starlight/Documents/pankaj-voice.m4a",
         "-ar", "16000", "-ac", "1", "-f", "f32le", "-"],
        capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def test_silence_skips_most_inference():
    w = WakeWordDetector(models_dir="data/wakeword_models", cooldown=0)
    w.load_models()
    w.vad_gate = VADGate("vendor/silero_v6.onnx", warmup_frames=4)
    spy = _spy(w)
    sil = _silence(2.0)
    n_chunks = 0
    for i in range(0, len(sil), 1280):
        w.check_wake(sil[i:i + 1280])
        n_chunks += 1
    # 2s = 25 chunks of 80ms; heartbeat allows inference every 4th silent chunk
    assert spy["n"] <= (n_chunks // 4) + 2, \
        f"inference ran {spy['n']}x on 2s silence, expected <= {n_chunks // 4 + 2}"
    assert w._silent_chunks_skipped >= n_chunks - 6


def test_speech_runs_full_cadence():
    w = WakeWordDetector(models_dir="data/wakeword_models", cooldown=0)
    w.load_models()
    w.vad_gate = VADGate("vendor/silero_v6.onnx", warmup_frames=4)
    spy = _spy(w)
    speech = _owner_speech()
    n_chunks = 0
    for i in range(0, len(speech) - 1280, 1280):
        w.check_wake(speech[i:i + 1280])
        n_chunks += 1
    # in speech (minus 2s window fill), inference should run on a strong majority
    assert spy["n"] >= n_chunks * 0.7, \
        f"inference only ran {spy['n']}/{n_chunks} chunks in speech"


def test_ungated_fallback_unchanged():
    """No vad_gate → inference every chunk after the 2s window fills (old behavior)."""
    w = WakeWordDetector(models_dir="data/wakeword_models", cooldown=0)
    w.load_models()
    assert w.vad_gate is None
    spy = _spy(w)
    sil = _silence(2.5)
    n_chunks = 0
    for i in range(0, len(sil), 1280):
        w.check_wake(sil[i:i + 1280])
        n_chunks += 1
    # 2.5s = 31.25 chunks → 32; window (2s=25 chunks) fills at chunk 25,
    # inference runs on every chunk from 25..32 → ~7 runs
    assert n_chunks == 32
    assert spy["n"] >= 5, f"ungated fallback ran only {spy['n']} inferences (expect ~7)"
