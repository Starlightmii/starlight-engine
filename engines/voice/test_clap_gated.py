"""Clap detector + VAD gate acceptance tests.

Contract (main.py): a ClapDetector trigger only wakes when the shared VAD gate
says NOT speech (claps are non-speech transients — Silero prob stays low).
Vocal music/speech gets blocked by the VAD; instrumental snaps still have to
pass the raised crest/flatness/lowband bars.
"""
import subprocess as sp

import numpy as np

from vad_gate_firered import VADGateFireRed


def clap_burst(t=1.6, sr=16000):
    """Near-silence with two broadband impulses at t=0.5 and t=1.0 (double clap)."""
    x = 0.002 * np.random.randn(int(t * sr)).astype(np.float32)
    for ts in (0.5, 1.0):
        i = int(ts * sr)
        x[i:i + 160] += (np.random.randn(160) * 0.8).astype(np.float32)
    return x


def owner_speech():
    raw = sp.run(["ffmpeg", "-i", "/home/starlight/Documents/pankaj-voice.m4a",
                  "-ar", "16000", "-ac", "1", "-f", "f32le", "-"],
                 capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def gate_allows_clap(gate, x, step=480):
    """main.py acceptance: every candidate chunk must be not-speech + prob<0.3."""
    for i in range(0, len(x), step):
        r = gate.process_chunk(x[i:i + step])
        if r["is_speech"] or r["prob"] >= 0.3:
            return False
    return True


def test_real_clap_allowed_by_gate():
    g = VADGateFireRed(warmup_frames=8)
    # pre-roll silence for state settling
    for i in range(0, 16000, 512):
        g.process_chunk((0.002 * np.random.randn(512)).astype(np.float32))
    assert gate_allows_clap(g, clap_burst()), "real clap blocked by VAD gate"


def test_vocal_music_blocked_by_gate():
    g = VADGateFireRed(warmup_frames=8)
    # owner speech = VAD-positive audio (surrogate for vocal music/speech)
    x = owner_speech()[:16000 * 5]
    allowed = True
    for i in range(0, len(x), 480):
        r = g.process_chunk(x[i:i + 480])
        if r["is_speech"] or r["prob"] >= 0.3:
            allowed = False
            break
    assert not allowed, "VAD gate failed to flag speech — clap would be accepted"
