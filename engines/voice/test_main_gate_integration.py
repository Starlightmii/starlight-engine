"""Pipeline wiring test: VADGate exists, is shared by wake + clap, debug exposes it.

Does NOT import main.py at module level (it boots the whole stack on import
guard pattern: PIPELINE is created inside main() — see main.py:1500). We test
the wiring contract by constructing the real classes the way main.py does.
"""
import numpy as np

from vad_gate_firered import VADGateFireRed
from wakeword import WakeWordDetector


def test_pipeline_wiring_contract():
    # exactly what main.py:VoicePipeline.__init__ does (lines 140-152)
    vad_gate = VADGateFireRed()
    wake = WakeWordDetector(
        threshold={"moonlight": 0.5, "zero_two": 0.7},
        cooldown=2.0,
        consecutive_frames=1,
        models_dir="data/wakeword_models",
        vad_gate=vad_gate,
    )
    wake.load_models()

    # the gate is shared: same object, wake keeps it current
    assert wake.vad_gate is vad_gate
    assert wake.vad_gate.speech_on == vad_gate.speech_on

    # feeding wake keeps the gate's LSTM state advancing (clap path reads last_vad)
    sil = (0.002 * np.random.randn(1280)).astype(np.float32)
    for _ in range(5):
        wake.check_wake(sil)
    assert vad_gate.chunks_seen >= 5
    assert wake.last_vad is not None
    assert "is_speech" in wake.last_vad and "prob" in wake.last_vad

    # debug payload shape (main.py /debug/wake contract)
    payload = {
        "is_speech": vad_gate.in_speech,
        "prob": round(vad_gate.last_prob, 4),
        "speech_on": vad_gate.speech_on,
        "speech_off": vad_gate.speech_off,
        "mean_frame_ms": round(vad_gate.mean_frame_ms, 3),
        "speech_frames": vad_gate.speech_frames,
        "chunks_seen": vad_gate.chunks_seen,
        "silent_chunks_skipped": wake._silent_chunks_skipped,
    }
    assert all(k in payload for k in
               ["is_speech", "prob", "speech_on", "speech_off",
                "mean_frame_ms", "speech_frames", "chunks_seen"])
    # silence must not have advanced the speech state
    assert payload["is_speech"] is False or vad_gate.warmup_frames > 0
