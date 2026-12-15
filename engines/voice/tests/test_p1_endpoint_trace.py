"""Tests for the P1 turn-latency pieces: turn_trace + smart endpoint.

Run:  python -m pytest tests/test_p1_endpoint_trace.py -v
"""
import os
import sys

import pytest

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

import service_asr  # noqa: E402
import turn_trace  # noqa: E402
from service_asr import smart_endpoint_after  # noqa: E402


# ---------------------------------------------------------------- smart endpoint

def test_smart_endpoint_flag_off_returns_fallback(monkeypatch):
    monkeypatch.setattr(service_asr, "SMART_ENDPOINT_ENABLED", False)
    assert smart_endpoint_after("Turn on the lights.", 1.2) == 1.2
    assert smart_endpoint_after("Turn on the lights.", 0.2) == 0.2


def test_smart_endpoint_punctuation_shortens(monkeypatch):
    monkeypatch.setattr(service_asr, "SMART_ENDPOINT_ENABLED", True)
    assert smart_endpoint_after("Turn on the lights.", 1.2) == 0.25
    assert smart_endpoint_after("Is it ready?", 1.2) == 0.25
    assert smart_endpoint_after("Stop!", 1.2) == 0.25
    assert smart_endpoint_after("close the window \u0964", 1.2) == 0.25


def test_smart_endpoint_never_below_200ms(monkeypatch):
    monkeypatch.setattr(service_asr, "SMART_ENDPOINT_ENABLED", True)
    assert smart_endpoint_after("Turn on the lights.", 0.2) == 0.2
    assert smart_endpoint_after("Turn on the lights.", 0.15) == 0.2


def test_smart_endpoint_never_longer_than_fallback(monkeypatch):
    monkeypatch.setattr(service_asr, "SMART_ENDPOINT_ENABLED", True)
    assert smart_endpoint_after("Turn on the lights.", 0.22) == 0.22


def test_smart_endpoint_keeps_incomplete_thoughts(monkeypatch):
    monkeypatch.setattr(service_asr, "SMART_ENDPOINT_ENABLED", True)
    assert smart_endpoint_after("turn on the", 1.2) == 1.2
    assert smart_endpoint_after("", 1.2) == 1.2
    assert smart_endpoint_after("wait.", 1.2) == 0.25  # single word, but terminal


# ---------------------------------------------------------------- turn trace

def _fake_clock(monkeypatch, start=1.0, step=0.1):
    """Monotonic that advances deterministically (the JSONL/marks use it)."""
    state = {"t": start}

    def mono():
        state["t"] += step
        return state["t"]

    monkeypatch.setattr(turn_trace.time, "monotonic", mono)
    return state


def test_turn_trace_marks_and_stages(monkeypatch, caplog, tmp_path):
    monkeypatch.setenv("TURN_TRACE_PATH", str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(turn_trace, "ENABLED", True)
    turn_trace.begin_turn()
    _fake_clock(monkeypatch)
    for name in turn_trace.ORDER:
        turn_trace.mark(name)
    with caplog.at_level("INFO", logger="moonlight.turn_trace"):
        payload = turn_trace.end_turn({"turn": 1})
    assert payload["turn"] == 1
    assert payload["marks_ms"]["wake"] == 0.0
    assert payload["marks_ms"]["tts_first_audio_out"] == pytest.approx(900.0, abs=0.1)
    # 0.1s per mark; input_commit is 6th, transcript_final 7th in ORDER
    assert payload["stages_ms"]["input_commit->transcript_final"] == pytest.approx(100.0, abs=0.1)
    assert len(caplog.records) == 1
    assert '"evt": "turn_trace"' in caplog.records[0].message
    assert turn_trace.snapshot() == {}

    import json as _json
    recs = [_json.loads(line) for line in
            open(tmp_path / "t.jsonl", encoding="utf-8") if line.strip()]
    assert [r["stage"] for r in recs][-1] == "turn_done"
    assert {"asr_final", "llm_done", "speech_plan", "tts_ready",
            "play_start", "play_end"} <= {r["stage"] for r in recs}


def test_turn_trace_end_without_marks_is_silent(monkeypatch):
    monkeypatch.setattr(turn_trace, "ENABLED", True)
    turn_trace.begin_turn()
    assert turn_trace.end_turn() is None


def test_turn_trace_disabled(monkeypatch):
    monkeypatch.setattr(turn_trace, "ENABLED", False)
    turn_trace.begin_turn()
    assert turn_trace.mark("vad_endpoint") is None
    assert turn_trace.end_turn() is None


def test_turn_trace_later_mark_overwrites(monkeypatch, tmp_path):
    monkeypatch.setenv("TURN_TRACE_PATH", str(tmp_path / "t.jsonl"))
    monkeypatch.setattr(turn_trace, "ENABLED", True)
    turn_trace.begin_turn()
    _fake_clock(monkeypatch)
    turn_trace.mark("last_voiced_sample")
    turn_trace.mark("last_voiced_sample")
    payload = turn_trace.end_turn()
    assert payload["marks_ms"] == {"last_voiced_sample": 0.0}
