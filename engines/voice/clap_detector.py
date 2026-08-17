"""Clap activation detector — wake Moonlight with a clap (GOAL.md Workstream M).

Pure-DSP transient detector, no model needed. A clap is a sharp, broadband
impulse: very high peak-to-RMS ratio (crest factor), energy spread across the
spectrum (high spectral flatness), and a very fast attack. Speech and music are
tonal/sustained and fail these tests.

To avoid false triggers we require `claps_required` distinct claps (default 2,
a double-clap) within `window_s`. Each physical clap spans several 30ms chunks,
so candidates closer than `debounce_s` are merged into one clap.

Fed the same AEC-cleaned 16kHz int16 chunks as the wake-word detector, so TTS
echo is already cancelled.
"""
from __future__ import annotations

import logging
import time
from collections import deque

import numpy as np

logger = logging.getLogger("clap")


class ClapDetector:
    def __init__(
        self,
        sample_rate: int = 16000,
        claps_required: int = 2,
        window_s: float = 1.6,
        debounce_s: float = 0.12,
        cooldown_s: float = 3.0,
        peak_floor_ratio: float = 6.0,
        min_peak: float = 0.04,
        crest_min: float = 4.0,
        flatness_min: float = 0.10,
        floor_seconds: float = 2.0,
        enabled: bool = True,
    ):
        self.sr = sample_rate
        self.claps_required = claps_required
        self.window_s = window_s
        self.debounce_s = debounce_s
        self.cooldown_s = cooldown_s
        self.peak_floor_ratio = peak_floor_ratio
        self.min_peak = min_peak          # absolute peak (0-1) to even consider
        self.crest_min = crest_min
        self.flatness_min = flatness_min
        self.enabled = enabled

        # Rolling noise floor (RMS) over the last floor_seconds
        self._floor: deque = deque(maxlen=int(floor_seconds * 33))  # ~30ms chunks
        self._last_candidate_ts = 0.0
        self._clap_ts: list[float] = []
        self._last_trigger_ts = 0.0
        self.stats = {"claps": 0, "triggers": 0}

    def _spectral_flatness(self, chunk: np.ndarray) -> float:
        """Geometric-mean / arithmetic-mean of the power spectrum (0-1).

        High = noise-like/broadband (clap); low = tonal (speech/music).
        """
        x = chunk.astype(np.float32)
        if x.size < 64:
            return 0.0
        spec = np.abs(np.fft.rfft(x * np.hanning(x.size)))
        power = spec[1:] ** 2 + 1e-12  # drop DC
        geo = np.exp(np.mean(np.log(power)))
        arith = np.mean(power)
        return float(geo / (arith + 1e-12))

    def process(self, chunk: np.ndarray) -> bool:
        """Feed one 16kHz int16 chunk. Returns True when the clap pattern fires."""
        if not self.enabled:
            return False

        x = chunk.astype(np.float32) / 32768.0
        if x.size == 0:
            return False

        rms = float(np.sqrt(np.mean(x ** 2)))
        peak = float(np.max(np.abs(x)))

        # Maintain noise floor (only from quiet-ish chunks so claps don't pollute it)
        now = time.time()
        if rms < self.min_peak:
            self._floor.append(rms)

        floor = float(np.median(self._floor)) if self._floor else 0.002
        floor = max(floor, 1e-4)

        in_cooldown = (now - self._last_trigger_ts) < self.cooldown_s

        # Candidate tests: loud vs floor, absolute loud, spiky (high crest), broadband
        crest = peak / (rms + 1e-9)
        is_loud = peak >= self.min_peak and peak >= floor * self.peak_floor_ratio
        if is_loud and not in_cooldown:
            flat = self._spectral_flatness(chunk)
            if crest >= self.crest_min and flat >= self.flatness_min:
                # Debounce: merge chunks belonging to the same physical clap
                if now - self._last_candidate_ts >= self.debounce_s:
                    self._clap_ts.append(now)
                    self.stats["claps"] += 1
                    logger.info(
                        f"[CLAP] clap #{len(self._clap_ts)} "
                        f"peak={peak:.3f} crest={crest:.1f} flat={flat:.2f}"
                    )
                self._last_candidate_ts = now

        # Keep only claps within the window
        self._clap_ts = [t for t in self._clap_ts if now - t <= self.window_s]

        if len(self._clap_ts) >= self.claps_required and not in_cooldown:
            self._clap_ts.clear()
            self._last_trigger_ts = now
            self.stats["triggers"] += 1
            logger.info(f"[CLAP] ACTIVATION ({self.claps_required} claps) — waking")
            return True

        return False
