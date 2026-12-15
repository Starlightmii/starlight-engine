"""GPU streaming tests — run with:
    PYTHONPATH=engines /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/asr_service/tests/test_engine_gpu.py -m gpu -q
(the parakeet-asr venv lacks pytest; moonlight-v2 has the identical torch/nemo stack)
"""
import os

import pytest

from asr_service import protocol as P
from asr_service.audio import decode_wav
from asr_service.config import CFG
from asr_service.engine import Engine, normalize_text

pytestmark = pytest.mark.gpu

PANKAJ = "/home/starlight/tmp/asrbench/spoken_pankaj_20.wav"


@pytest.fixture(scope="module")
def engine():
    eng = Engine(CFG)
    if not eng.load():
        pytest.fail(f"engine failed to load: {eng.last_error}")
    return eng


def test_load_warmup_canary(engine):
    assert engine.status == "ready"
    assert engine.canary["ok"] is True
    assert engine.warmup["ms"] > 0
    assert engine.load_info["vram_mib"] < 2000


def test_canary_transcribe(engine):
    wav, dur = decode_wav(CFG.canary_wav.read_bytes())
    assert 1.9 < dur < 2.2
    text, res = engine.transcribe(wav, record=False)
    assert normalize_text(text) == normalize_text(CFG.canary_text.read_text())
    assert res["finalize_ms"] < 1000


@pytest.mark.skipif(not os.path.exists(PANKAJ), reason="pankaj fixture not present")
def test_pankaj_20s_streaming(engine):
    wav, dur = decode_wav(open(PANKAJ, "rb").read())
    st = engine.new_stream("t_pankaj")
    prev_committed = ""
    partials = 0
    for i in range(0, wav.size, 1600):  # feed in 100 ms frames
        out = engine.step(st, wav[i:i + 1600], record=False)
        if out["ran"]:
            committed, _ = P.split_committed_provisional(out["text"])
            P.check_append_only(prev_committed, committed)
            prev_committed = committed
            partials += 1
    res = engine.finalize(st, record=False)
    assert partials >= 100
    assert len(res["text"].strip()) > 40
    assert res["audio_end_ms"] == pytest.approx(20000, abs=200)


def test_preset_supported_values(engine):
    snaps = engine.status_snapshot()
    assert snaps["streaming_preset"]["encoder_frames"] == (70, 2, 5)
    assert snaps["cuda_graphs_decoder"] == "no_graphs"
    assert snaps["boosting"]["supported"] is True


def test_offline_finalizer_restores_model_state(engine):
    """P1-3: model.transcribe() sets training=True without restoring it.
    An offline finalize must leave eval mode and the streaming preset intact,
    so subsequent streaming decodes are unaffected."""
    import dataclasses

    orig = engine.cfg
    engine.cfg = dataclasses.replace(orig, finalizer="offline")
    try:
        wav, _ = decode_wav(CFG.canary_wav.read_bytes())
        text_off, _ = engine.transcribe(wav, record=False)
        assert normalize_text(text_off) == normalize_text(CFG.canary_text.read_text())
        assert engine.model.training is False
        assert list(engine.model.encoder.att_context_size) == [70, 2, 5]
    finally:
        engine.cfg = orig
    text_stream, _ = engine.transcribe(wav, record=False)
    assert normalize_text(text_stream) == normalize_text(CFG.canary_text.read_text())
