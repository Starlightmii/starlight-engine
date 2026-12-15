"""Tests for audio_levels — the single source of truth for dBFS, the gate
decision and the TUI meter (2026-10-18).

The panel used to print "rms 0-1 (rel 28k int16)" next to "thr 5716":
two units for one number. These tests pin the reference conversions and
the meter/threshold consistency the panel now relies on.

Run:  pytest engines/voice/tests/test_audio_levels.py -v
"""
import math
import os
import sys

import numpy as np

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

from audio_levels import (  # noqa: E402
    EnergyGate, GateConfig, INT16_FULL_SCALE, SILENCE_DBFS,
    dbfs_to_int16, frame_levels, int16_to_dbfs, meter, pcm16_to_float,
)


def test_reference_conversions():
    # The two anchor values from the reference module docstring.
    assert int16_to_dbfs(5716) == -15.2 or abs(int16_to_dbfs(5716) + 15.16) < 0.1
    assert abs(int16_to_dbfs(28000) + 1.37) < 0.1
    assert int16_to_dbfs(0) == SILENCE_DBFS
    assert int16_to_dbfs(-5) == SILENCE_DBFS


def test_dbfs_to_int16_roundtrip():
    for value in (100.0, 1000.0, 5716.0, 28000.0, 32767.0):
        assert abs(dbfs_to_int16(int16_to_dbfs(value)) - value) < 0.01


def test_meter_mapping():
    assert meter(0.0) == 1.0
    assert meter(-60.0) == 0.0
    assert meter(-120.0) == 0.0
    assert meter(6.0) == 1.0
    assert abs(meter(-30.0) - 0.5) < 1e-9


def test_threshold_marker_and_decision_agree():
    # The panel draws the gate row with int16_to_dbfs(v*VU_HI) >= thr_db
    # and the detector fires on rms_v >= qth. Monotonicity of the dB
    # mapping means the two agree on every sample; pin that.
    VU_HI = 28000.0
    qth = 5716.0
    thr_db = int16_to_dbfs(qth)
    for v_int16 in (100.0, 1500.0, 5715.0, 5716.0, 5717.0, 28000.0):
        drawn = int16_to_dbfs(v_int16) >= thr_db
        fired = v_int16 * 1.0 >= qth
        assert drawn == fired


def test_pcm16_to_float():
    pcm = np.array([0, 16384, -32768, 32767], dtype="<i2").tobytes()
    x = pcm16_to_float(pcm)
    assert abs(x[1] - 0.5) < 1e-6
    assert abs(x[2] + 1.0) < 1e-6
    assert abs(x[3] - (32767 / INT16_FULL_SCALE)) < 1e-6


def test_frame_levels_silence_and_tone():
    silence = np.zeros(1600, dtype=np.float32)
    rms_db, peak_db = frame_levels(silence)
    assert rms_db == SILENCE_DBFS and peak_db == SILENCE_DBFS

    tone = (0.5 * np.sin(np.linspace(0, 100, 1600))).astype(np.float32)
    rms_db, peak_db = frame_levels(tone)
    assert abs(rms_db - (20 * math.log10(0.5 / math.sqrt(2)))) < 0.05
    assert abs(peak_db - 20 * math.log10(0.5)) < 0.05


def test_energy_gate_opens_on_speech_and_learns_floor():
    rng = np.random.default_rng(7)
    cfg = GateConfig(initial_floor_dbfs=-60.0)
    gate = EnergyGate(cfg)
    # 2 s of quiet hiss at ~ -55 dBFS: floor learns upward, gate stays shut
    for _ in range(20):
        gate.process((rng.normal(0, 10 ** (-55 / 20), 1600)).astype(np.float32))
    assert not gate.is_open
    assert gate.floor_db > -60.0
    # loud speech-level frames open the gate once
    opened = False
    for _ in range(10):
        r = gate.process((0.1 * rng.normal(0, 1, 1600)).astype(np.float32))
        opened = opened or r.opened_now
    assert opened and gate.is_open
    # silence closes again after hangover
    closed = False
    for _ in range(12):
        r = gate.process((rng.normal(0, 1e-4, 1600)).astype(np.float32))
        closed = closed or r.closed_now
    assert closed and not gate.is_open


def test_energy_gate_threshold_clamp():
    gate = EnergyGate(GateConfig(initial_floor_dbfs=-10.0))
    open_thr, close_thr = gate.thresholds()
    assert open_thr == GateConfig().max_open_dbfs  # never above the speech clamp
    assert close_thr <= open_thr - GateConfig().min_hysteresis_db
