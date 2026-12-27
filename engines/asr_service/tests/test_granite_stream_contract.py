"""GraniteStreamState must satisfy the asr_service.server streaming contract.

Regression: server._Utterance reads ``st.utt_id`` (the NeMo StreamState
name) while GraniteStreamState only exposed ``utterance_id``, so every live
WS streaming session crashed with AttributeError after the Granite switch
while file transcription kept working. The faked engine in
test_stream_session.py has ``utt_id``, which is why this was not caught.
"""
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from asr_service.granite_engine import GraniteEngine, GraniteStreamState


def _engine_without_load():
    # new_stream/step-cancel paths touch no loaded-model state.
    return object.__new__(GraniteEngine)


def test_granite_stream_state_exposes_server_contract():
    engine = _engine_without_load()
    st = engine.new_stream("utt_123")
    assert isinstance(st, GraniteStreamState)
    # Attributes asr_service.server dereferences on every stream session.
    assert st.utt_id == "utt_123"
    assert st.utterance_id == "utt_123"
    assert st.samples_total == 0
    assert st.samples_added == 0
    assert st.audio_end_ms == 0.0
    assert st.t_first_audio is None


def _cli_capturing_engine(captured):
    engine = _engine_without_load()
    engine._partial_samples = 8000
    engine._lock = threading.Lock()
    engine.cfg = SimpleNamespace(sample_rate=16000, file_request_timeout_s=15.0)
    engine.metrics = None

    def fake_run_cli(pcm_f32, timeout_s=45.0):
        captured.append(np.asarray(pcm_f32).copy())
        return "hi", 1.0

    engine._run_cli = fake_run_cli
    return engine


def test_granite_step_normalizes_int16_stream_audio():
    # The WS decoder feeds int16 frames; without /32768 normalization the
    # CLI receives clipped square-wave audio and partials are garbage.
    captured = []
    engine = _cli_capturing_engine(captured)
    st = engine.new_stream("utt_int16")
    result = engine.step(st, np.full(16000, 16384, dtype=np.int16))
    assert result["ran"] is True
    assert captured and captured[0].dtype == np.float32
    assert float(np.max(np.abs(captured[0]))) == pytest.approx(0.5)


def test_granite_transcribe_normalizes_int16_audio():
    captured = []
    engine = _cli_capturing_engine(captured)
    text, _res = engine.transcribe(np.full(16000, 16384, dtype=np.int16))
    assert text == "hi"
    assert float(np.max(np.abs(captured[0]))) == pytest.approx(0.5)


def test_granite_cancelled_step_short_circuits_without_cli():
    engine = _engine_without_load()
    st = engine.new_stream("utt_cancel")
    st.cancelled = True
    assert engine.step(st, np.zeros(1600, dtype=np.float32)) == {
        "ran": False, "text": ""}
    assert engine.finalize(st) == {"text": "", "ms": 0.0}
