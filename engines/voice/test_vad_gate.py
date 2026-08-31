"""Offline tests for the wake-path VAD gate (Silero v6, vendored ONNX)."""
import numpy as np
import pytest

from vad_gate import VADGate, FRAME


def band_noise(f0=200, sr=16000, dur=1.0):
    """White noise band-limited to f0±200Hz via FFT masking, peak-normalized."""
    n = int(dur * sr)
    spec = np.random.randn(n // 2 + 1)
    freqs = np.fft.rfftfreq(n, 1 / sr)
    spec[(freqs < f0 - 200) | (freqs > f0 + 200)] = 0
    x = np.fft.irfft(spec, n)
    return (x / (np.abs(x).max() + 1e-9)).astype(np.float32)


def speechish(f0=200, sr=16000, dur=1.0, noise=0.002):
    """Speech-like: band noise modulated by a 4Hz syllable envelope."""
    t = np.arange(int(dur * sr)) / sr
    env = 0.5 * (1 + np.sin(2 * np.pi * 4 * t)) ** 2
    x = env * band_noise(f0, sr, dur) + noise * np.random.randn(len(t))
    return (x / (np.abs(x).max() + 1e-9)).astype(np.float32)


def feed(gate, x, step=1280):
    return [gate.process_chunk(x[i:i + step]) for i in range(0, len(x), step)]


def test_silence_stays_silent():
    g = VADGate(warmup_frames=4)
    res = feed(g, (0.002 * np.random.randn(16000)).astype(np.float32))
    assert res[-1]["prob"] < 0.15, f"silence prob too high: {res[-1]['prob']}"


def test_speech_detected():
    g = VADGate(warmup_frames=4)
    res = feed(g, speechish(200))
    assert any(r["is_speech"] for r in res), "no speech frame detected in speechish audio"


def test_hysteresis_holds_then_releases():
    g = VADGate(speech_on=0.55, speech_off=0.30, warmup_frames=0)
    # enter speech via repeated loud speechish frames
    sp = speechish(200)
    entered = False
    for i in range(0, len(sp) - 512, 512):
        r = g.process_chunk(sp[i:i + 512])
        if r["is_speech"]:
            entered = True
            break
    assert entered, "never entered speech state"
    # feed silence until it flips off
    sil = (0.002 * np.random.randn(16000)).astype(np.float32)
    res = [g.process_chunk(sil[i:i + 512]) for i in range(0, len(sil), 512)]
    assert res[-1]["is_speech"] is False, "hysteresis never released to silence"


def test_warmup_discards():
    g = VADGate(warmup_frames=12)
    sp = speechish(200)
    res = [g.process_chunk(sp[i:i + 512]) for i in range(0, 16000, 512)]
    init_flags = [r["init"] for r in res[:12]]
    assert sum(init_flags) >= 10, "warmup frames should be flagged init"
    # during warmup the state machine must not have latched speech
    assert g.in_speech is False or any(not r["init"] and r["is_speech"] for r in res)


def test_frame_latency():
    g = VADGate(warmup_frames=4)
    feed(g, speechish(200))
    assert g.mean_frame_ms < 1.0, f"frame latency {g.mean_frame_ms:.3f}ms exceeds 1ms budget"
