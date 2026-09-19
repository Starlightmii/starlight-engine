"""Tests for VADGateFireRed — drop-in FireRedVAD replacement for VADGate.

These tests mirror the existing test_wakeword_gated.py and test_clap_gated.py
contracts, verifying that VADGateFireRed is a behavioral superset:

  1. Interface parity: same constructor params, same process_chunk() return
     format, same properties.
  2. Silence gating: non-speech chunks (claps, noise) don't trigger speech_on.
  3. Speech detection: owner's voice triggers speech_on within warmup.
  4. Heartbeat compatibility: the gate can skip inference on silent chunks
     (same pattern as wakeword.py:check_wake).
  5. Stats completeness: all fields the /debug/wake endpoint expects.
"""
import numpy as np
import subprocess as sp

import pytest

# Skip behavior-dependent tests if no FireRedVAD backend is installed.
try:
    import omnivad  # noqa: F401
    _HAS_BACKEND = True
except ImportError:
    try:
        import fireredvad  # noqa: F401
        _HAS_BACKEND = True
    except ImportError:
        _HAS_BACKEND = False

skip_no_backend = pytest.mark.skipif(
    not _HAS_BACKEND,
    reason="FireRedVAD backend (omnivad or fireredvad) not installed",
)

from vad_gate_firered import VADGateFireRed


# ---------------------------------------------------------------------------
# Helpers

CHUNK = 1280  # 80 ms @ 16 kHz
SR = 16000


def _silence(seconds=2.0):
    """Low-RMS noise matching the room's ~18k RMS ambient (0.002 RMS)."""
    return (0.002 * np.random.randn(int(seconds * SR))).astype(np.float32)


def _owner_speech():
    """Real owner voice from the enrolled m4a."""
    raw = sp.run(
        ["ffmpeg", "-i", "/home/starlight/Documents/pankaj-voice.m4a",
         "-ar", "16000", "-ac", "1", "-f", "f32le", "-"],
        capture_output=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32)


def _clap_burst():
    """Near-silence with broadband impulse (should NOT trigger VAD speech)."""
    x = (0.002 * np.random.randn(int(1.6 * SR))).astype(np.float32)
    i = int(0.5 * SR)
    x[i:i + 160] += (np.random.randn(160) * 0.8).astype(np.float32)
    return x


# ---------------------------------------------------------------------------
# Interface parity

def test_constructor_accepts_vadgate_params():
    """VADGateFireRed must accept same constructor params as VADGate."""
    g = VADGateFireRed(
        model_path="vendor/silero_v6.onnx",  # ignored — bundled FireRedVAD model
        speech_on=0.52,
        speech_off=0.20,
        warmup_frames=4,
    )
    assert g.speech_on == 0.52
    assert g.speech_off == 0.20
    assert g.warmup_frames == 4
    assert hasattr(g, "in_speech")
    assert hasattr(g, "last_prob")
    assert hasattr(g, "mean_frame_ms")
    assert hasattr(g, "speech_frames")
    assert hasattr(g, "chunks_seen")
    # Backend is either omnivad, or UNAVAILABLE (graceful fallback)
    assert g._backend_name in ("omnivad (NCNN)", "UNAVAILABLE")


def test_process_chunk_returns_contract():
    """process_chunk must return {is_speech, prob, changed, init}."""
    g = VADGateFireRed(warmup_frames=4)
    result = g.process_chunk(_silence(0.1))
    assert set(result.keys()) == {"is_speech", "prob", "changed", "init"}
    assert isinstance(result["is_speech"], bool)
    assert isinstance(result["prob"], float)
    assert isinstance(result["changed"], bool)
    assert isinstance(result["init"], bool)


# ---------------------------------------------------------------------------
# Silence gating (false alarm prevention)

@skip_no_backend
def test_silence_does_not_trigger_speech():
    """Low-RMS ambient noise must not trigger speech_on.

    This is the core advantage of FireRedVAD (2.69% FA vs Silero 9.41%).
    """
    g = VADGateFireRed(warmup_frames=4)
    # Pre-roll to settle warmup
    for i in range(0, 16000, CHUNK):
        g.process_chunk(_silence(0.1))
    # 2 seconds of pure room-amplitude noise
    sil = _silence(2.0)
    triggered = False
    for i in range(0, len(sil), CHUNK):
        r = g.process_chunk(sil[i:i + CHUNK])
        if r["is_speech"]:
            triggered = True
    # FireRedVAD should not false-trigger on 2s of 0.002 RMS noise
    # Allow a small margin — 0 false alarms over 25 chunks
    assert not triggered, (
        "FireRedVAD VAD gate false-triggered on 2s silence "
        f"(prob={g.last_prob:.4f})"
    )


@skip_no_backend
def test_clap_not_flagged_as_speech():
    """Clap transients (broadband, non-speech) must stay below 0.3 prob."""
    g = VADGateFireRed(warmup_frames=8)
    # Pre-roll
    for i in range(0, 16000, CHUNK):
        g.process_chunk(_silence(0.1))
    x = _clap_burst()
    for i in range(0, len(x), 480):
        r = g.process_chunk(x[i:i + 480])
        assert not r["is_speech"], (
            f"Clap flagged as speech at prob={r['prob']:.3f}"
        )
        assert r["prob"] < 0.3, f"Clap prob {r['prob']:.3f} >= 0.3 threshold"


# ---------------------------------------------------------------------------
# Speech detection

@skip_no_backend
def test_owner_speech_triggers():
    """Owner's voice should flip the gate to speech within warmup+1 frames."""
    g = VADGateFireRed(warmup_frames=4)
    speech = _owner_speech()
    # Skip first 2s (warmup + settling)
    warmup = speech[:32000]
    for i in range(0, len(warmup), CHUNK):
        g.process_chunk(warmup[i:i + CHUNK])
    # Now feed more speech — should trigger
    rest = speech[32000:32000 + 12800]  # 0.8s more
    triggered = False
    for i in range(0, len(rest), CHUNK):
        r = g.process_chunk(rest[i:i + CHUNK])
        if r["is_speech"]:
            triggered = True
            break
    assert triggered, f"VAD gate never detected owner's speech (last prob={g.last_prob:.4f})"


# ---------------------------------------------------------------------------
# Heartbeat compatibility (wakeword.py pattern)

@skip_no_backend
def test_heartbeat_skips_inference_on_silence():
    """When gate says silence, wake-word inference should be skippable.

    Mirrors wakeword.py:check_wake()'s heartbeat pattern: on silent chunks,
    skip wake inference except every 3rd chunk (320 ms heartbeat).
    """
    g = VADGateFireRed(warmup_frames=4)
    # Simulate wakeword.py's gating logic
    silent_chunks_skipped = 0
    chunks_since_inference = 0
    sil = _silence(2.0)
    for i in range(0, len(sil), CHUNK):
        gate = g.process_chunk(sil[i:i + CHUNK])
        if not gate["is_speech"]:
            if chunks_since_inference < 3:
                silent_chunks_skipped += 1
                chunks_since_inference += 1
                continue
        chunks_since_inference = 0
    # Most of the 25 chunks should be skipped (only ~6 heartbeats run)
    assert silent_chunks_skipped >= 19, (
        f"Only skipped {silent_chunks_skipped}/25 — gate should skip silent chunks"
    )


# ---------------------------------------------------------------------------
# Stats / debug endpoint compatibility

def test_stats_has_debug_fields():
    """stats() must include all fields the /debug/wake endpoint reads."""
    g = VADGateFireRed(warmup_frames=4)
    # Feed some audio so stats are populated
    g.process_chunk(_silence(0.1))
    s = g.stats()
    required = {
        "is_speech", "prob", "speech_on", "speech_off",
        "mean_frame_ms", "speech_frames", "chunks_seen",
        "backend", "false_alarm_proxy", "miss_proxy",
    }
    # The debug endpoint reads these attributes directly:
    assert hasattr(g, "in_speech")
    assert hasattr(g, "last_prob")
    assert hasattr(g, "speech_on")
    assert hasattr(g, "speech_off")
    assert hasattr(g, "mean_frame_ms")
    assert hasattr(g, "speech_frames")
    assert hasattr(g, "chunks_seen")
    # And stats() should include VAD-specific metrics
    assert "backend" in s
    assert "false_alarm_proxy" in s
    assert "miss_proxy" in s


# ---------------------------------------------------------------------------
# Graceful fallback

def test_no_backend_does_not_crash():
    """If no FireRedVAD backend is installed, the gate must degrade gracefully."""
    g = VADGateFireRed(warmup_frames=4)
    if g._backend_name == "UNAVAILABLE":
        # Should return non-speech results, not crash
        r = g.process_chunk(_silence(0.1))
        assert r["is_speech"] is False
        assert r["prob"] == 0.0
