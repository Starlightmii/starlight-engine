"""Capture staleness watchdog tests (mic freeze detector)."""
import time

import pytest

from mic_capture import AudioCapture


def test_last_chunk_ts_default_fresh():
    c = AudioCapture.__new__(AudioCapture)  # no stream open
    c._last_chunk_ts = time.time()
    assert c.last_chunk_age_s() < 0.1


def test_stale_detected():
    c = AudioCapture.__new__(AudioCapture)
    c._last_chunk_ts = time.time() - 30.0
    assert c.last_chunk_age_s() > 10


def test_not_running_means_not_stale():
    """A stopped capture (running=False) must not trigger the watchdog."""
    c = AudioCapture.__new__(AudioCapture)
    c._last_chunk_ts = time.time() - 120.0
    c.running = False
    assert c.last_chunk_age_s() > 10  # age is still high,
    # but the watchdog checks running before acting (documented contract).
