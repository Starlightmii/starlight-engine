"""VAD-specific telemetry — tracks VADGate performance for the metrics dashboard.

Provides a lightweight collector that instruments the wake-path VAD gate
(VADGate or VADGateFireRed) to measure:

  - **Inference-skip ratio**: % of audio chunks where the VAD gate said
    "no speech" and the expensive wake-word inference was skipped.
    Currently tracked in WakeWordDetector._silent_chunks_skipped; this
    collector centralises it for the dashboard.

  - **False-alarm proxy**: During known silence periods (between wake
    events), count VAD "speech" verdicts. The ratio of speech frames
    during silence ≈ false alarm rate. This is a *proxy* — ground-truth
    labeling requires manual annotation sessions (see
    ``engines/voice/tests/annotate_vad.py``). Rates are WINDOW-scoped:
    numerator and denominator both come from the rolling window (the
    cumulative counters are still exposed as ``total_*``).

  - **Miss proxy**: During known speech periods (wake word fired and
    wake ONNX scored > threshold), count VAD "non-speech" verdicts
    before the first speech frame. High miss proxy = the gate is
    clipping speech onsets.

  - **Per-frame latency**: ms per VAD inference call.

  - **Probability distribution**: p05/p25/p50/p75/p95 of smoothed_prob
    during speech vs silence — used for threshold tuning.

Usage:
    from vad_metrics import VADTelemetry

    tel = VADTelemetry(gate=vad_gate, wake_detector=wake_detector)
    # In the audio loop, after each chunk:
    tel.tick(chunk, vad_result, wake_score=None)
    # At any time:
    print(tel.summary())
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field

import numpy as np

logger = logging.getLogger("moonlight.vad_metrics")

# Frame rate assumptions for time-windowed metrics
SAMPLE_RATE = 16000
CHUNK_MS = 80        # 1280 samples per audio pipeline chunk
FRAME_MS = 10        # FireRedVAD frame = 160 samples @ 16 kHz
WINDOW_S = 300       # 5-minute rolling window for rate calculations


@dataclass
class VADSample:
    """One recorded VAD verdict."""
    ts: float
    prob: float
    is_speech: bool
    chunk_len: int
    rms: float = 0.0                 # normalized RMS of the chunk (dead-air ctx)
    wake_score: float | None = None  # None = unknown / outside wake window


@dataclass
class VADTelemetry:
    """Accumulates VAD performance telemetry over a rolling window.

    Attach to a VADGate (or VADGateFireRed) and call ``tick()`` once per
    audio chunk in the main loop.
    """

    gate: object  # VADGate or VADGateFireRed — any object with process_chunk
    wake_detector: object | None = None  # WakeWordDetector for skip-ratio
    window_s: float = WINDOW_S

    # Rolling sample buffer (capped to window_s worth of 80ms chunks)
    _samples: deque = field(default_factory=deque)
    _max_samples: int = field(init=False)

    # Aggregate counters (cumulative since construction)
    total_chunks: int = 0
    total_skip: int = 0
    total_false_alarm_proxy: int = 0
    total_miss_proxy: int = 0
    total_frame_inferences: int = 0
    total_frame_ms: float = 0.0

    def __post_init__(self):
        chunk_rate = 1000.0 / CHUNK_MS
        self._max_samples = int(self.window_s * chunk_rate)

    # ------------------------------------------------------------------ #

    def tick(
        self,
        chunk: np.ndarray,
        vad_result: dict,
        wake_score: float | None = None,
    ) -> None:
        """Record one chunk's VAD verdict.

        Args:
            chunk: the float32 [-1, 1] audio chunk (for RMS context).
            vad_result: dict from gate.process_chunk() — must have
                ``is_speech`` and ``prob``.
            wake_score: the wake-word ONNX score for this chunk (or None
                if no wake inference ran this cycle).
        """
        now = time.time()
        prob = vad_result.get("prob", 0.0)
        is_speech = vad_result.get("is_speech", False)
        rms = float(np.sqrt(np.mean(chunk ** 2))) if len(chunk) else 0.0

        sample = VADSample(
            ts=now,
            prob=prob,
            is_speech=is_speech,
            chunk_len=len(chunk),
            rms=rms,
            wake_score=wake_score,
        )

        # Trim old samples
        cutoff = now - self.window_s
        while self._samples and self._samples[0].ts < cutoff:
            self._samples.popleft()
        self._samples.append(sample)

        # Aggregate counters
        self.total_chunks += 1
        if wake_score is not None:
            self.total_frame_inferences += 1
        else:
            # If no wake inference ran (VAD gate said silence + not heartbeat)
            if rms < 0.02 and not is_speech:
                self.total_skip += 1

        # Proxy false alarm: VAD says speech during low-RMS silence
        if is_speech and rms < 0.02:
            self.total_false_alarm_proxy += 1

        # Proxy miss: VAD says silence but wake word fired (speech present)
        if wake_score is not None and wake_score > 0.5 and not is_speech:
            self.total_miss_proxy += 1

        # Frame latency from the gate
        mfms = getattr(self.gate, "mean_frame_ms", 0.0)
        if mfms:
            self.total_frame_ms += mfms

    # ------------------------------------------------------------------ #

    def _window_samples(self) -> list[VADSample]:
        return list(self._samples)

    def _split_speech_silence(self) -> tuple[list[float], list[float]]:
        probs_speech = [s.prob for s in self._samples if s.is_speech]
        probs_silence = [s.prob for s in self._samples if not s.is_speech]
        return probs_speech, probs_silence

    # ------------------------------------------------------------------ #

    def summary(self) -> dict:
        """Full metrics snapshot for the dashboard."""
        samples = self._window_samples()
        if not samples:
            return {
                "status": "no_data",
                "total_chunks": self.total_chunks,
            }

        probs_speech, probs_silence = self._split_speech_silence()

        n_speech = len(probs_speech)
        n_silence = len(probs_silence)
        n_wake_inf = sum(1 for s in samples if s.wake_score is not None)
        n_skipped = n_silence - sum(1 for s in samples if s.wake_score is not None and s.is_speech)

        # Inference-skip ratio: fraction of silence frames that avoided wake inference
        # (the heartbeat cadence in wakeword.py runs wake inference on every 4th
        # silent chunk, so the denominator is silent chunks minus heartbeats)
        skip_ratio = self.total_skip / self.total_chunks if self.total_chunks else 0.0

        # WINDOW-SCOPED RATES (2026-10-18 FIX): these used to divide
        # CUMULATIVE counters by the window's sample count — after hours
        # of uptime a tiny window read as "491 transitions/min" and
        # "90% false alarms" while the live gate was healthy. Numerators
        # and denominators now both live inside the rolling window.
        low_rms = [s for s in samples if s.rms < 0.02]
        false_alarm = (
            sum(1 for s in low_rms if s.is_speech) / len(low_rms)
            if low_rms else 0.0
        )
        wake_scored = [s for s in samples if s.wake_score is not None]
        miss = (
            sum(1 for s in wake_scored
                if s.wake_score > 0.5 and not s.is_speech) / len(wake_scored)
            if wake_scored else 0.0
        )
        transitions_window = sum(
            1 for a, b in zip(samples, samples[1:]) if a.is_speech != b.is_speech
        )
        span_min = (
            (samples[-1].ts - samples[0].ts) / 60.0 if len(samples) > 1 else 0.0
        )
        transitions_per_min = (
            round(transitions_window / span_min, 2) if span_min > 0 else 0.0
        )
        speech_on_window = sum(
            1 for a, b in zip(samples, samples[1:])
            if not a.is_speech and b.is_speech
        )
        speech_off_window = sum(
            1 for a, b in zip(samples, samples[1:])
            if a.is_speech and not b.is_speech
        )

        avg_frame_ms = (
            self.total_frame_ms / self.total_frame_inferences
            if self.total_frame_inferences else 0.0
        )

        def _pct(vals: list[float], p: float) -> float:
            return round(float(np.percentile(vals, p)), 4) if vals else 0.0

        return {
            "window_s": self.window_s,
            "samples_in_window": len(samples),
            "total_chunks": self.total_chunks,
            # Inference skip
            "inference_skip_ratio": round(skip_ratio, 4),
            "total_skipped": self.total_skip,
            # False alarm proxy
            "false_alarm_proxy_rate": round(false_alarm, 4),
            "total_false_alarms": self.total_false_alarm_proxy,
            # Miss proxy
            "miss_proxy_rate": round(miss, 4),
            "total_misses": self.total_miss_proxy,
            # Latency
            "avg_frame_ms": round(avg_frame_ms, 3),
            "mean_frame_ms_current": round(
                getattr(self.gate, "mean_frame_ms", 0.0), 3
            ),
            # Probability distribution
            "silence_prob": {
                "n": n_silence,
                "p05": _pct(probs_silence, 5),
                "p50": _pct(probs_silence, 50),
                "p95": _pct(probs_silence, 95),
            },
            "speech_prob": {
                "n": n_speech,
                "p05": _pct(probs_speech, 5),
                "p50": _pct(probs_speech, 50),
                "p95": _pct(probs_speech, 95),
            },
            # Transition rates — WINDOW-scoped; *_total keeps the lifetime
            # counters for trend views.
            "speech_on_events": speech_on_window,
            "speech_off_events": speech_off_window,
            "transitions_per_min": transitions_per_min,
            "transitions_window": transitions_window,
            "speech_on_events_total": getattr(self.gate, "speech_on_events", 0),
            "speech_off_events_total": getattr(self.gate, "speech_off_events", 0),
            # Backend info
            "backend": getattr(self.gate, "_backend_name", "unknown"),
            "model_sha": getattr(self.gate, "_sha", "unknown"),
        }

    def print_summary(self) -> str:
        """Human-readable one-liner for /debug/wake output."""
        s = self.summary()
        if s.get("status") == "no_data":
            return "VAD telemetry: no data yet"
        return (
            f"VAD[{s['backend']}] "
            f"skip={s['inference_skip_ratio']:.1%} "
            f"FA_proxy={s['false_alarm_proxy_rate']:.1%} "
            f"miss_proxy={s['miss_proxy_rate']:.1%} "
            f"latency={s['avg_frame_ms']:.1f}ms "
            f"p95_sil={s['silence_prob']['p95']:.3f} "
            f"p05_speech={s['speech_prob']['p05']:.3f}"
        )
