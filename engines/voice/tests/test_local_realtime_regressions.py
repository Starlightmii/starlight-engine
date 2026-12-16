"""Regression coverage for the local realtime development changes."""
from importlib.util import spec_from_file_location, module_from_spec
from pathlib import Path
from unittest.mock import Mock
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "engines/voice"))
spec = spec_from_file_location("dev_announce", ROOT / "scripts/dev_announce.py")
announce = module_from_spec(spec)
spec.loader.exec_module(announce)

def test_update_retries_transient_playback_status(monkeypatch):
    responses = [
        {"playing": False}, {"status": "ok"}, {"played": True},
        TimeoutError("slow HTTP status"), {"playing": False},
        {"playing": False}, {"status": "ok"},
    ]
    req = Mock(side_effect=responses)
    monkeypatch.setattr(announce, "request", req)
    monkeypatch.setattr(announce.time, "sleep", lambda _: None)
    assert announce.announce("Development update.", "moonlight")["played"]
    assert req.call_args_list[1].args[2]["listen"] is False
    assert req.call_args_list[-1].args[2] == {"playing": False}

def test_update_skips_when_audio_busy(monkeypatch):
    req = Mock(return_value={"playing": True})
    monkeypatch.setattr(announce, "request", req)
    assert announce.announce("Development update.", "moonlight")["status"] == "busy"
    assert req.call_count == 1

def test_asr_new_turn_clears_previous_latency():
    from service_asr import ServiceASRStream
    class Quick(ServiceASRStream):
        def _ensure_gate(self):
            self._gate_mode = "disabled"
        async def _stream(self):
            self._connected.set()
    st = Quick()
    st.finish_latency_s = 5.0
    st.last_final_latency_s = 10.0
    st.start()
    assert st.finish_latency_s is None
    assert st.last_final_latency_s is None
    st.stop()

def test_asr_timeout_records_this_wait_not_previous_final():
    from service_asr import ServiceASRStream
    st = ServiceASRStream()
    st.active = True
    st._server_utt_open = True
    st.finish_latency_s = 8.0
    st.last_partial = "partial"
    assert st.finish(timeout=0) == ""  # retry full audio, never trust a timed-out partial
    assert 0 <= st.finish_latency_s < 1
    assert st.last_final_latency_s is None

def test_queued_latency_includes_live_asr_once():
    from voice_loop import VoiceLoop
    loop = VoiceLoop.__new__(VoiceLoop)
    loop.timeline = [{"event": "asr_start", "t": 0},
                     {"event": "asr_done", "t": 0},
                     {"event": "tts_say_0", "t": .6},
                     {"event": "tts_done_0", "t": 1.1}]
    loop._pre_asr_ms = 250
    loop._first_llm_sentence_t = None
    stage = loop._compute_stage_ms()
    assert stage["asr_ms"] == 250
    assert stage["first_audio_queued_ms"] == 1350
    assert stage["turn_latency_ms"] == 1350


def test_direct_listening_opens_on_first_confirmed_firered_chunk(monkeypatch):
    from types import SimpleNamespace
    import numpy as np
    from engines.voice.main import VoicePipeline
    import engines.voice.main as M

    monkeypatch.setattr(M, "_assistant_sleeping", lambda: False)
    monkeypatch.setattr(M.CAPTIONS, "token", lambda: None)
    pipeline = VoicePipeline.__new__(VoicePipeline)
    pipeline.listen_all = True
    pipeline.post_wake = False
    pipeline.barge_in = SimpleNamespace(is_playing=False)
    pipeline.vad_gate = SimpleNamespace(in_speech=True)
    pipeline.last_wake_persona = "zero_two"
    pipeline._conv_speech_streak = 1
    pipeline._on_wake = Mock()
    pipeline._ambient_rms_ema = 0.004
    pipeline._listen_peak_rms = 0.0
    chunk = np.full(1280, 3276, dtype=np.int16)  # RMS 0.1, speech-level
    # Idle listen-all requires sustained speech above the ambient floor:
    # a single confirmed FireRed chunk (steady room noise reaches
    # in_speech too) must not open a turn.
    VoicePipeline._wake_and_clap(pipeline, True, chunk, False, False)
    pipeline._on_wake.assert_not_called()
    pipeline._conv_speech_streak = 5  # ~400 ms sustained
    VoicePipeline._wake_and_clap(pipeline, True, chunk, False, False)
    pipeline._on_wake.assert_called_once()
    assert pipeline._on_wake.call_args.args[0]["persona"] == "zero_two"
