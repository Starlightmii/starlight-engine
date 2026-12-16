"""Idle listen-all gate: steady room noise must not open a turn.

The gate under test is VoicePipeline._listen_all_speech_ready, driven
through _wake_and_clap exactly as the capture loop drives it (80 ms
chunks, _conv_speech_streak maintained by the loop). Wake-word mode and
the caption path must keep their previous immediate behaviour.
"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import voice_loop as V


def frame(rms, n=1280):
    return np.full(n, int(round(rms * 32768)), dtype=np.int16)


@pytest.fixture
def pipe(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "_listen_pipeline_test", Path(V.__file__).with_name("main.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "_tts_playing_watchdog", lambda: None)
    monkeypatch.setattr(m, "_assistant_sleeping", lambda: False)
    monkeypatch.setattr(m.CAPTIONS, "token", lambda: None)
    p = m.VoicePipeline.__new__(m.VoicePipeline)
    p.listen_all = True
    p.post_wake = False
    p.last_wake_persona = "moonlight"
    p.barge_in = SimpleNamespace(is_playing=False)
    p.vad_gate = SimpleNamespace(in_speech=False)
    p._conv_speech_streak = 0
    p._ambient_rms_ema = 0.0
    p._listen_peak_rms = 0.0
    p._tts_stop_time = 0.0
    wakes = []
    p._on_wake = lambda info: wakes.append(info)
    return m, p, wakes


def feed(p, chunk, vad_state):
    # Mirror the capture loop: streak maintained there, gate called after.
    p._conv_speech_streak = p._conv_speech_streak + 1 if vad_state else 0
    p._wake_and_clap(vad_state, chunk, False, in_conversation=False)


def ambient(p, rms, n):
    p.vad_gate.in_speech = False
    for _ in range(n):
        feed(p, frame(rms), False)


def speech(p, rms, n):
    p.vad_gate.in_speech = True
    for _ in range(n):
        feed(p, frame(rms), True)


def test_steady_ambient_noise_never_wakes(pipe):
    _, p, wakes = pipe
    ambient(p, 0.008, 40)
    assert p._ambient_rms_ema == pytest.approx(0.008, abs=0.001)
    # FireRed happily reports speech on steady room noise; RMS stays at
    # the ambient level, below max(0.012, 1.8*ema)=0.0144.
    speech(p, 0.008, 25)
    assert wakes == []


def test_real_speech_wakes_after_sustained_onset(pipe):
    _, p, wakes = pipe
    ambient(p, 0.006, 30)
    p.vad_gate.in_speech = True
    for rms in (0.010, 0.020, 0.030, 0.040):
        feed(p, frame(rms), True)
        assert wakes == []          # <5 chunks: sustained-speech not yet proven
    feed(p, frame(0.050), True)     # 5th chunk (~400 ms), peak above floor
    assert len(wakes) == 1
    assert wakes[0]["conversation"] is True


def test_quiet_speech_below_absolute_floor_rejected(pipe):
    _, p, wakes = pipe
    ambient(p, 0.002, 20)
    speech(p, 0.008, 12)            # sustained but under the 0.012 floor
    assert wakes == []


def test_adaptive_margin_above_loud_ambient(pipe):
    _, p, wakes = pipe
    ambient(p, 0.020, 20)           # loud room: floor becomes 1.8*0.020
    speech(p, 0.030, 8)             # above absolute floor, below adaptive
    assert wakes == []
    speech(p, 0.050, 1)             # peak now clears the adaptive floor
    assert len(wakes) == 1


def test_wake_word_mode_unchanged(pipe):
    _, p, wakes = pipe
    p.listen_all = False
    p.wake = SimpleNamespace(
        mode="keyword",
        last_vad={"prob": 1.0, "is_speech": True},
        check_wake=lambda chunk, armed=True: "moonlight" if armed else None)
    p.clap = SimpleNamespace(process=lambda chunk: False)
    p.backchannel = SimpleNamespace(is_muted=lambda: False)
    p.vad_gate.in_speech = True
    feed(p, frame(0.050), True)     # gated mode wakes on the first chunk
    assert len(wakes) == 1


def test_caption_turn_keeps_immediate_onset(pipe, monkeypatch):
    m, p, wakes = pipe
    monkeypatch.setattr(m.CAPTIONS, "token", lambda: "caption-token")
    p.vad_gate.in_speech = True
    feed(p, frame(0.050), True)     # caption sessions are not floor-gated
    assert len(wakes) == 1
