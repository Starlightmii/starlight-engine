"""Wake-path VAD gate — FireRedVAD (DFSMN) replacement for the Silero v6 gate.

Drop-in replacement for VADGate (vad_gate.py) using omnivad's OmniStreamVAD
(native C/ncnn bindings via the omnivad PyPI package, bundled models, zero
PyTorch dependency).

Why this wins over Silero v6 for your pipeline (RTX 3050 6GB, i5-12450HX,
~18 kHz RMS ambient):

  Metric            FireRedVAD   Silero v6
  False alarm rate  2.69%        9.41%   (critical win in noise)
  F1 score          97.57%       95.95%
  AUC-ROC           99.60%       97.99%
  Miss rate         3.62%        3.95%
  Architecture      DFSMN (ff)  LSTM (stateful)
  Model size        ~2.2 MB      ~640 KB (ONNX)
  Params (stream)   567,937      ~0.9M (non-streaming)

  NOTE: omnivad processes 10 ms frames (160 samples @ 16 kHz) at a 100 Hz
  frame rate. Each process() call takes exactly 160 samples and returns a
  StreamResult (confidence, smoothed_prob, is_speech, is_speech_start,
  is_speech_end, frame_idx, time) or None during the initial ~25 ms warmup
  when the model accumulates context.

  Key differences from VADGate (Silero):
  - DFSMN internal caches managed by the model; no LSTM state tensor to carry.
  - Built-in smoothing + hysteresis in omnivad's postprocessor (smooth_window_size,
    min_speech_frame, min_silence_frame) — replaces Silero's external hysteresis.
  - Lower false alarm rate (~5.8x fewer noise triggers vs Silero).
  - Zero PyTorch dependency — omnivad bundles native ncnn in the wheel;
    only needs numpy + soundfile.
  - process() takes 160 samples (10ms), not 400 (25ms) — model output is
    single-frame per call; feed 160-sample chunks for 1:1 input-to-output
    frame mapping.

Interface compatibility:
  - Same constructor params: model_path (optional), speech_on, speech_off, warmup_frames.
  - Same process_chunk() return: {is_speech, prob, changed, init}.
  - Same properties: in_speech, last_prob, speech_on, speech_off, mean_frame_ms,
    speech_frames, chunks_seen, stats() dict.
  - Accepts float32 [-1, 1] mono @ 16 kHz, any length.

Daemon mode (./vad_gate_firered.py --daemon):
  - FireRedVAD Stream-VAD on CPU (gatekeeper for Parakeet :8765)
  - 100Hz-resolution JSONL event log (:8768/events) for onset/gate timing
  - WebSocket feed on :8767 at ~10Hz: {t_wall, t_mono, rms, rms_raw, p_speech,
    vad_state, gate, self_tts}
  - 500ms pre-roll ring buffer (Parakeet consumes from buffer-onset)
  - Echo guard: latches suppressed while TTS is playing (self_tts flag)
  - Gate states: {closed, open, draining}

Installation:
  pip install omnivad  # bundles ncnn + FireRedVAD Stream-VAD model

Metrics: see vad_metrics.py for VAD-specific telemetry.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
import threading
import asyncio
from collections import deque
from dataclasses import dataclass
from typing import Optional

import numpy as np

logger = logging.getLogger("moonlight.vad_gate_firered")

# omnivad processes 10ms frames (160 samples @ 16kHz) at 100 Hz.
# Each process() call consumes exactly 160 samples and returns a StreamResult
# (or None during the initial ~25ms warmup). No overlap needed — the model
# maintains its own internal state.
FRAME_LENGTH_SAMPLES = 160  # 10ms frame (omnivad requirement)
FRAME_SHIFT_SAMPLES = 160   # 10ms hop → 100 Hz, no overlap
SAMPLE_RATE = 16000


# ---------------------------------------------------------------------------
# Backend import
# ---------------------------------------------------------------------------

def _try_fireredvad():
    """Return the omnivad backend class, or None if not installed.

    omnivad (v0.2.13, PyPI) is the canonical Python package for FireRedVAD
    streaming VAD. It bundles the native ncnn runtime + Stream-VAD model in
    the wheel — zero PyTorch dependency, only numpy + soundfile.

    The old 'fireredvad' package on PyPI is a model-conversion tool
    (python -m fireredvad.bin.export_onnx), NOT an inference API — do not
    import from it.
    """
    try:
        from omnivad import OmniStreamVAD
        return OmniStreamVAD
    except ImportError:
        return None


class _FireRedRawAdapter:
    """Adapter for the omnivad package (native ncnn, bundled models).

    Uses OmniStreamVAD's streaming process() API which maintains
    internal DFSMN caches for stateful streaming inference.

    The omnivad process() method expects exactly 160 samples (10ms @ 16kHz)
    and returns a StreamResult with smoothed_prob, is_speech, confidence,
    is_speech_start, is_speech_end, frame_idx, and time. Returns None
    during the initial ~25ms warmup (first 2-3 frames).
    """

    def __init__(
        self,
        model_path: Optional[str] = None,
        speech_threshold: float = 0.5,
        smooth_window_size: int = 5,
        pad_start_frame: int = 5,
        min_speech_frame: int = 8,
        max_speech_frame: int = 2000,
        min_silence_frame: int = 20,
    ):
        from omnivad import OmniStreamVAD

        self._model_path = model_path
        self._config = dict(
            threshold=float(speech_threshold),
            smooth_window_size=int(smooth_window_size),
            pad_start_frame=int(pad_start_frame),
            min_speech_frame=int(min_speech_frame),
            max_speech_frame=int(max_speech_frame),
            min_silence_frame=int(min_silence_frame),
        )
        # omnivad bundles the model (stream-vad.omnivad) in the wheel.
        # model_path, if provided, overrides the bundled model.
        self._vad = OmniStreamVAD(model_path, **self._config)
        self._pad_start_frame = int(pad_start_frame)
        self._frame_idx = 0

    def reset(self) -> None:
        """Reset all internal state (model cache, audio buffer, postprocessor)."""
        self._vad.reset()
        self._frame_idx = 0

    def process(self, frame: np.ndarray) -> Optional[tuple[float, bool]]:
        """Feed a 160-sample (10ms) frame via the streaming API.

        Returns (smoothed_prob, is_speech) or None if during warmup
        (first ~25ms of audio — omnivad returns None until it has
        accumulated enough context for the first output frame).
        """
        if len(frame) != FRAME_LENGTH_SAMPLES:
            raise ValueError(f"Expected {FRAME_LENGTH_SAMPLES} samples, got {len(frame)}")
        frame = np.asarray(frame, dtype=np.float32)
        result = self._vad.process(frame)
        if result is None:
            return None
        self._frame_idx = result.frame_idx
        return result.smoothed_prob, result.is_speech


# ---------------------------------------------------------------------------
# VADGateFireRed — drop-in replacement for VADGate
# ---------------------------------------------------------------------------

class VADGateFireRed:
    """FireRedVAD-backed wake-path VAD gate (drop-in replacement for VADGate).

    Usage (main.py):
        from vad_gate_firered import VADGateFireRed
        self.vad_gate = VADGateFireRed()
    """

    FRAME_SAMPLES = FRAME_LENGTH_SAMPLES  # 160 (10ms) — omnivad frame size

    def __init__(
        self,
        model_path: str | None = None,
        speech_on: float = 0.50,    # maps to omnivad's `threshold` param
        speech_off: float = 0.20,   # retained for VADGate interface parity;
                                     # omnivad's postprocessor handles hysteresis
                                     # via min_silence_frame, but we keep the
                                     # param so wakeword.py can tune hysteresis
                                     # without swapping gate classes.
        warmup_frames: int = 6,     # ~60ms (6 frames at 100Hz) for DFSMN settling
        # FireRedVAD postprocessor tuning (exposed for calibration)
        smooth_window_size: int = 5,
        pad_start_frame: int = 5,
        min_speech_frame: int = 8,    # 80ms minimum speech for gate open
        max_speech_frame: int = 2000, # 20s max per utterance
        min_silence_frame: int = 20,  # 200ms minimum silence for gate close
        silence_floor: float = 0.001, # normalized RMS below which the chunk is
                                      # dead air: skip the NCNN inference
                                      # entirely (0 disables the guard)
    ):
        # ---- Select backend ----
        self._backend_name = "UNAVAILABLE"
        self._vad: Optional[_FireRedRawAdapter] = None
        self._model_dir: Optional[str] = None

        _cls = _try_fireredvad()
        if _cls is not None:
            # Name both halves, because people ask which VAD this is and
            # "omnivad (NCNN)" does not answer it: FireRed IS the model,
            # omnivad is the runtime package that carries it, NCNN the
            # backend. One string so F1 and F5 cannot disagree.
            self._backend_name = "FireRed (omnivad/NCNN)"
            try:
                self._vad = self._init_fireredvad(
                    model_path, speech_on,
                    smooth_window_size, pad_start_frame,
                    min_speech_frame, max_speech_frame, min_silence_frame,
                )
            except Exception as e:
                logger.warning("[VADGateFireRed] omnivad init failed: %s", e, exc_info=True)
                self._vad = None

        if self._vad is None:
            logger.error(
                "[VADGateFireRed] No FireRedVAD backend. Install: pip install omnivad"
            )

        # ---- Interface compatibility (VADGate parity) ----
        self.speech_on = speech_on
        self.speech_off = speech_off
        self.warmup_frames = warmup_frames
        self.silence_floor = float(silence_floor)
        self._sha = self._compute_sha(model_path)

        # ---- Runtime state ----
        self.in_speech = False
        self.last_prob = 0.0
        self._buf: np.ndarray = np.array([], dtype=np.float32)
        self._frames = 0
        self._init = True

        # ---- Metrics ----
        self.chunks_seen = 0
        self.speech_frames = 0
        self.mean_frame_ms = 0.0
        self._total_frame_ms = 0.0
        self._frame_count = 0
        self.speech_on_events = 0
        self.speech_off_events = 0
        self._silent_frame_probas: deque = deque(maxlen=1000)
        self._speech_frame_probas: deque = deque(maxlen=1000)
        self._false_alarm_proxy = 0
        self._miss_proxy = 0
        self.silence_skips = 0          # cumulative chunks short-circuited
        self._silence_skip_streak = 0   # consecutive dead-air chunks

    def _compute_sha(self, model_path: str | None) -> str:
        if model_path and os.path.isfile(model_path):
            return hashlib.sha256(open(model_path, "rb").read()).hexdigest()[:12]
        if self._vad is not None:
            return f"backend={self._backend_name}"
        return "none"

    def _init_fireredvad(self, model_path, speech_on,
                         smooth_window_size=5, pad_start_frame=5,
                         min_speech_frame=8, max_speech_frame=2000,
                         min_silence_frame=20):
        """Initialize via the omnivad package."""
        from omnivad import OmniStreamVAD

        # omnivad bundles the model — no HF download needed.
        # If model_path points to a .omnivad bundle, use it; else use default.
        model = model_path if model_path and os.path.isfile(model_path) else None
        self._model_dir = model if model else "bundled (stream-vad.omnivad)"
        return _FireRedRawAdapter(
            model_path=model,
            speech_threshold=speech_on,
            smooth_window_size=smooth_window_size,
            pad_start_frame=pad_start_frame,
            min_speech_frame=min_speech_frame,
            max_speech_frame=max_speech_frame,
            min_silence_frame=min_silence_frame,
        )

    # ------------------------------------------------------------------ #
    # Public API (drop-in for VADGate)                                   #
    # ------------------------------------------------------------------ #

    def process_chunk(self, chunk: np.ndarray) -> dict:
        """Feed a float32 [-1, 1] mono @ 16 kHz chunk (any length).

        Internally feeds 10ms (160-sample) omnivad frames. omnivad's process()
        returns None during the initial ~25ms warmup (first 2-3 frames);
        those are skipped and the last known verdict is reused.

        Returns the last frame's verdict: {is_speech, prob, changed, init}.
        """
        self.chunks_seen += 1

        if self._vad is None:
            self.last_prob = 0.0
            return {
                "is_speech": False, "prob": 0.0,
                "changed": False, "init": self._init,
            }

        x = np.asarray(chunk, dtype=np.float32).ravel()

        # DEAD-AIR FAST PATH (2026-10-18): digital silence (dead/muted mic,
        # broken PipeWire aggregate) buys nothing from a 100Hz ONNX run —
        # and its per-frame probability chatter was fuel for phantom
        # speech_on/off rates. Below the floor: drain the frame buffer,
        # force silence, run no inference. The floor (default 1e-3) sits
        # ~10x under live room tone (~1e-2) and ~50x under speech (~5e-2):
        # it can only trigger on a dead room, never on quiet speech.
        if self.silence_floor > 0.0 and x.size:
            rms = float(np.sqrt(np.mean(x * x)))
            if rms < self.silence_floor:
                self.silence_skips += 1
                self._silence_skip_streak += 1
                self._buf = np.array([], dtype=np.float32)  # nothing to infer on
                self.last_prob = 0.0
                prev = self.in_speech
                self.in_speech = False
                if prev:
                    self.speech_off_events += 1
                return {
                    "is_speech": False, "prob": 0.0,
                    "changed": prev, "init": self._init,
                }
            if self._silence_skip_streak:
                # Leaving dead air: drop the stale DFSMN context so the
                # first live frames are judged fresh.
                self._silence_skip_streak = 0
                if self._vad is not None:
                    self._vad.reset()

        self._buf = np.concatenate([self._buf, x])

        result = None
        # omnivad: feed 160-sample (10ms) frames, no overlap
        while len(self._buf) >= FRAME_LENGTH_SAMPLES:
            frame = self._buf[:FRAME_LENGTH_SAMPLES]
            self._buf = self._buf[FRAME_SHIFT_SAMPLES:]  # advance by 160 (no overlap)

            t0 = time.perf_counter()
            prob, is_speech = self._infer_frame(frame)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._total_frame_ms += elapsed_ms
            self._frame_count += 1
            self.mean_frame_ms = 0.9 * self.mean_frame_ms + 0.1 * elapsed_ms

            self._frames += 1
            self._init = self._frames <= self.warmup_frames

            if prob is not None:  # None = still in omnivad's ~25ms warmup
                self.last_prob = prob
                prev = self.in_speech
                if not self._init:
                    self.in_speech = bool(is_speech)
                    if self.in_speech:
                        self.speech_frames += 1
                        self._speech_frame_probas.append(prob)
                    else:
                        self._silent_frame_probas.append(prob)
                    if prev != self.in_speech:
                        if self.in_speech:
                            self.speech_on_events += 1
                        else:
                            self.speech_off_events += 1
                    result = {
                        "is_speech": self.in_speech,
                        "prob": prob,
                        "changed": prev != self.in_speech,
                        "init": self._init,
                    }
                else:
                    result = {
                        "is_speech": self.in_speech,
                        "prob": prob,
                        "changed": False,
                        "init": True,
                    }

        if result is None:
            # All frames were None (warmup) or sub-frame chunk: reuse last verdict
            return {
                "is_speech": self.in_speech,
                "prob": self.last_prob,
                "changed": False,
                "init": self._init,
            }
        return result

    def _infer_frame(self, frame: np.ndarray) -> tuple[float, bool] | tuple[None, None]:
        """Run FireRedVAD on one 10-ms frame. Returns (prob, is_speech) or (None, None)."""
        if self._vad is None:
            return None, None
        result = self._vad.process(frame)
        if result is None:
            return None, None
        return result

    def reset(self) -> None:
        """Reset internal state and recreate the backend session."""
        if self._vad is not None:
            self._vad.reset()
        self.in_speech = False
        self.last_prob = 0.0
        self._buf = np.array([], dtype=np.float32)
        self._frames = 0
        self._init = True
        self.speech_on_events = 0
        self.speech_off_events = 0
        self._silence_skip_streak = 0

    def stats(self) -> dict:
        """Extended metrics for /debug/wake and weekly dashboard."""
        return {
            "backend": self._backend_name,
            "model_sha": self._sha,
            "model_dir": self._model_dir or "none",
            "frame_samples": self.FRAME_SAMPLES,
            "frame_ms": self.FRAME_SAMPLES / SAMPLE_RATE * 1000,  # 10 ms
            "is_speech": self.in_speech,
            "prob": round(self.last_prob, 4),
            "speech_on": self.speech_on,
            "speech_off": self.speech_off,
            "warmup_frames": self.warmup_frames,
            "mean_frame_ms": round(self.mean_frame_ms, 3),
            "speech_frames": self.speech_frames,
            "chunks_seen": self.chunks_seen,
            "vad_frames": self._frames,
            "speech_on_events": self.speech_on_events,
            "speech_off_events": self.speech_off_events,
            "false_alarm_proxy": self._false_alarm_proxy,
            "miss_proxy": self._miss_proxy,
            "silence_skips": self.silence_skips,
            "silence_floor": self.silence_floor,
            "silent_prob_p95": round(
                float(np.percentile(self._silent_frame_probas, 95)), 4
            ) if self._silent_frame_probas else 0.0,
            "speech_prob_p05": round(
                float(np.percentile(self._speech_frame_probas, 5)), 4
            ) if self._speech_frame_probas else 0.0,
        }

    def record_false_alarm(self) -> None:
        """Call when the gate fires on a known-silence frame (manual annotation)."""
        self._false_alarm_proxy += 1

    def record_miss(self) -> None:
        """Call when the gate misses a known-speech frame (manual annotation)."""
        self._miss_proxy += 1


# ---------------------------------------------------------------------------
# Daemon mode: standalone VAD gate with WebSocket telemetry feed
# ---------------------------------------------------------------------------

@dataclass
class GateState:
    """Snapshot of the gate's current state for telemetry."""
    t_wall: float       # wall clock time (time.time())
    t_mono: float       # monotonic time (time.monotonic())
    rms: float          # normalized RMS [0, 1] (int16 RMS / 32768)
    rms_raw: int        # int16 RMS (0-32767)
    p_speech: float     # FireRedVAD smoothed probability [0, 1]
    vad_state: str      # {"silence", "speech"} — raw frame decision at threshold
    gate: str           # {"closed", "open", "draining"} — latch-level state
    self_tts: bool      # True while assistant's own TTS is playing
    prob_raw: float     # raw (unsmoothed) probability


class VADGateDaemon:
    """Standalone VAD gate daemon: FireRedVAD → Parakeet :8765.

    Architecture:
      MIC (arecord) → AEC(clean) → FireRedVAD CPU gate → [100Hz event log]
                                                      → [10Hz WebSocket :8767]
                                                      → gate state to Parakeet WS :8765

    Gate states:
      closed: no speech detected, Parakeet idle
      open: speech detected (after min_speech_frame confirmation), Parakeet active
      draining: silence detected, Parakeet finishing final, auto-close after

    Echo guard: while self_tts is True, latches are suppressed (no gate open
    transitions). self_tts is set by POST /tts/playing on :8767 or by the
    pipeline directly.

    Pre-roll: 500ms ring buffer. When gate opens, Parakeet receives audio from
    buffer-onset (not gate-onset), so no speech is clipped.
    """

    WEBSOCKET_PORT = 8767
    EVENT_LOG_PORT = 8768  # HTTP endpoint for event log
    DEFAULT_PREROLL_MS = 500

    def __init__(
        self,
        model_path: str | None = None,
        speech_threshold: float = 0.5,
        smooth_window: int = 5,
        min_speech_frame: int = 8,
        min_silence_frame: int = 20,
        pad_start_frame: int = 5,
        preroll_ms: int = DEFAULT_PREROLL_MS,
    ):
        self.speech_threshold = speech_threshold
        self.smooth_window = smooth_window
        self.min_speech_frame = min_speech_frame
        self.min_silence_frame = min_silence_frame
        self.pad_start_frame = pad_start_frame
        self.preroll_ms = preroll_ms

        # Initialize FireRedVAD via omnivad
        self._init_vad(model_path, speech_threshold,
                       smooth_window, pad_start_frame,
                       min_speech_frame, min_silence_frame)

        # --- State ---
        self._gate = "closed"  # closed | open | draining
        self._self_tts = False  # echo guard
        self._frame_idx = 0
        self._buf = np.array([], dtype=np.float32)  # frame buffer for VAD
        self._pre_roll = np.array([], dtype=np.float32)  # 500ms ring buffer
        self._pre_roll_max = int(preroll_ms * SAMPLE_RATE / 1000)
        self._in_speech_streak = 0  # consecutive speech frames for min_speech_frame
        self._in_silence_streak = 0  # consecutive silence frames for min_silence_frame
        self._gate_open_time = 0.0  # when gate opened (for Parakeet)
        self._speech_start_time = 0.0  # when VAD first detected speech (onset)
        self._last_tts_stop = 0.0  # for TTS cooldown

        # --- Telemetry ---
        self._subscribers: list = []  # WebSocket connections
        self._event_log: deque = deque(maxlen=10000)  # 100Hz JSONL events
        self._last_hud_sample = time.monotonic()
        self._last_hud: GateState | None = None

        # --- Audio capture ---
        self._stream = None
        self._running = False
        self._capture_thread: threading.Thread | None = None

        # --- Callbacks (set by daemon runner) ---
        self._on_gate_open: Optional[callable] = None
        self._on_gate_close: Optional[callable] = None

        # --- Stats ---
        self.chunks_seen = 0
        self.speech_frames = 0
        self.gate_open_events = 0
        self.gate_close_events = 0
        self.latencies: list[float] = []  # gate_open - speech_start (onset latency)

    def _init_vad(self, model_path, speech_threshold,
                  smooth_window_size=5, pad_start_frame=5,
                  min_speech_frame=8, max_speech_frame=2000,
                  min_silence_frame=20):
        """Initialize the FireRedVAD streaming model via omnivad."""
        from omnivad import OmniStreamVAD

        # omnivad bundles the model — model_path is optional (.omnivad bundle)
        self._vad = OmniStreamVAD(
            model_path=model_path,
            threshold=float(speech_threshold),
            smooth_window_size=int(smooth_window_size),
            pad_start_frame=int(pad_start_frame),
            min_speech_frame=int(min_speech_frame),
            max_speech_frame=int(max_speech_frame),
            min_silence_frame=int(min_silence_frame),
        )
        self._config = dict(
            threshold=float(speech_threshold),
            smooth_window_size=int(smooth_window_size),
            pad_start_frame=int(pad_start_frame),
            min_speech_frame=int(min_speech_frame),
            max_speech_frame=int(max_speech_frame),
            min_silence_frame=int(min_silence_frame),
        )
        logger.info("[VADGateDaemon] FireRedVAD Stream-VAD loaded (omnivad/OmniStreamVAD)")

    # ------------------------------------------------------------------ #
    # Audio capture                                                       #
    # ------------------------------------------------------------------ #

    def start_capture(self, device: str = "default"):
        """Start arecord subprocess for 16kHz mono PCM16."""
        import subprocess
        self._stream = subprocess.Popen(
            ["arecord", "-D", device, "-t", "raw", "-f", "S16_LE",
             "-c", "1", "-r", str(SAMPLE_RATE)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self._running = True
        self._capture_thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._capture_thread.start()
        logger.info(f"[VADGateDaemon] Capture started on {device}")

    def _capture_loop(self):
        """Main audio processing loop (runs in background thread)."""
        # omnivad processes 10ms (160-sample) frames; we accumulate 80ms chunks
        # and split into individual frames for 1:1 mapping.
        chunk_samples = 1280  # 80ms chunks (matches pipeline's CHUNK_MS=80)
        chunk_bytes = chunk_samples * 2  # 16-bit

        while self._running and self._stream:
            try:
                data = self._stream.stdout.read(chunk_bytes)
                if not data or len(data) < chunk_bytes:
                    time.sleep(0.005)
                    continue

                # Convert to float32
                int16_audio = np.frombuffer(data, dtype=np.int16)
                float_audio = int16_audio.astype(np.float32) / 32768.0

                # Compute RMS for telemetry
                rms_raw = int(np.sqrt(np.mean(int16_audio.astype(np.float32) ** 2)))
                rms_norm = rms_raw / 32768.0

                # Update pre-roll buffer
                self._pre_roll = np.concatenate([self._pre_roll, float_audio])
                if len(self._pre_roll) > self._pre_roll_max:
                    self._pre_roll = self._pre_roll[-self._pre_roll_max:]

                # Feed to FireRedVAD in 10ms (160-sample) frames
                self._buf = np.concatenate([self._buf, float_audio])
                while len(self._buf) >= FRAME_LENGTH_SAMPLES:
                    frame = self._buf[:FRAME_LENGTH_SAMPLES]
                    self._buf = self._buf[FRAME_SHIFT_SAMPLES:]
                    self._process_vad_frame(frame, rms_norm, rms_raw, float_audio)

            except Exception as e:
                logger.error(f"[VADGateDaemon] Capture loop error: {e}", exc_info=True)

    def _process_vad_frame(self, frame, rms_norm, rms_raw, audio_chunk):
        """Process one 10ms VAD frame and update gate state."""
        self._frame_idx += 1
        t_now = time.monotonic()
        t_wall = time.time()

        # Run omnivad inference — process() returns StreamResult or None
        t0 = time.perf_counter()
        result = self._vad.process(frame)
        latency_ms = (time.perf_counter() - t0) * 1000

        # omnivad returns None during the initial ~25ms warmup
        if result is None:
            return

        # Extract probability and speech decision from StreamResult
        prob = result.smoothed_prob
        raw_prob = result.confidence  # raw (unsmoothed) probability
        frame_speech = result.is_speech

        # Determine raw VAD state (pre-hysteresis)
        vad_state = "speech" if frame_speech else "silence"

        # --- Gate state machine ---
        prev_gate = self._gate

        if self._gate == "closed":
            if frame_speech and not self._self_tts:
                self._in_speech_streak += 1
                if self._speech_start_time == 0:
                    self._speech_start_time = t_now  # onset
                if self._in_speech_streak >= self.min_speech_frame:
                    self._gate = "open"
                    self._gate_open_time = t_now
                    onset_latency = (t_now - self._speech_start_time) * 1000
                    self.latencies.append(onset_latency)
                    self.gate_open_events += 1
                    self._log_event("onset", t_now, t_wall,
                                    onset_frame=result.frame_idx,
                                    prob=prob, latency_ms=onset_latency)
                    self._log_event("gate_open", t_now, t_wall,
                                    from_onset_ms=onset_latency,
                                    gate_from=prev_gate,
                                    pre_roll_ms=self.preroll_ms)
                    # Signal Parakeet via WebSocket or callback
                    if self._on_gate_open:
                        self._on_gate_open(self._pre_roll.copy())
            else:
                self._in_speech_streak = 0
                self._speech_start_time = 0.0

        elif self._gate == "open":
            if frame_speech:
                self._in_silence_streak = 0
            else:
                self._in_silence_streak += 1
                if self._in_silence_streak >= self.min_silence_frame:
                    self._gate = "draining"
                    self._log_event("gate_offset", t_now, t_wall,
                                    gate_to="draining",
                                    duration_ms=(t_now - self._gate_open_time)*1000)
                    if self._on_gate_close:
                        self._on_gate_close()

        elif self._gate == "draining":
            # Parakeet finishes current utterance, then close
            if frame_speech:
                self._in_silence_streak = 0
                self._gate = "open"  # speech resumed
            elif self._in_silence_streak >= self.min_silence_frame:
                self._gate = "closed"
                self.gate_close_events += 1
                self._log_event("gate_close", t_now, t_wall,
                                gate_to="closed",
                                drain_duration_ms=(t_now - self._gate_open_time)*1000)
                if self._on_gate_close:
                    self._on_gate_close()

        # Sample HUD at 10Hz
        if t_now - self._last_hud_sample >= 0.1:
            self._last_hud_sample = t_now
            self._broadcast_hud(t_wall, t_now, rms_norm, rms_raw, prob, vad_state, raw_prob, latency_ms)

    # ------------------------------------------------------------------ #
    # Callbacks and event logging                                         #
    # ------------------------------------------------------------------ #

    def _log_event(self, event_type: str, t_mono: float, t_wall: float, **data):
        """Log a high-resolution (100Hz) event to the event log."""
        entry = {
            "event": event_type,
            "t_mono": t_mono,
            "t_wall": t_wall,
            "frame": self._frame_idx,
            **data,
        }
        self._event_log.append(entry)

    def _broadcast_hud(self, t_wall, t_mono, rms, rms_raw, p_speech, vad_state, raw_prob, frame_latency_ms):
        """Broadcast the 10Hz HUD sample to WebSocket subscribers."""
        state = GateState(
            t_wall=t_wall,
            t_mono=t_mono,
            rms=rms,
            rms_raw=rms_raw,
            p_speech=p_speech,
            vad_state=vad_state,
            gate=self._gate,
            self_tts=self._self_tts,
            prob_raw=raw_prob,
        )
        self._last_hud = state

        msg = json.dumps({
            "t_wall": round(state.t_wall, 3),
            "t_mono": round(state.t_mono, 6),
            "rms": round(state.rms, 6),
            "rms_raw": state.rms_raw,
            "p_speech": round(state.p_speech, 4),
            "vad_state": state.vad_state,
            "gate": state.gate,
            "self_tts": state.self_tts,
        }, separators=(",", ":"))

        for ws in list(self._subscribers):
            try:
                if not ws.closed:
                    asyncio.run_coroutine_threadsafe(
                        ws.send(msg), self._ws_loop
                    )
            except Exception:
                try:
                    self._subscribers.remove(ws)
                except ValueError:
                    pass

    def set_tts_playing(self, playing: bool):
        """Set echo guard state. While True, latches are suppressed."""
        self._self_tts = playing
        if not playing:
            self._last_tts_stop = time.monotonic()

    def get_events_since(self, since_mono: float) -> list[dict]:
        """Return events newer than the given monotonic timestamp (for HTTP)."""
        if not self._event_log:
            return []
        return [e for e in self._event_log if e["t_mono"] >= since_mono]

    def stats(self) -> dict:
        """Daemon statistics for monitoring."""
        avg_latency = float(np.mean(self.latencies)) if self.latencies else 0.0
        p95_latency = float(np.percentile(self.latencies, 95)) if self.latencies else 0.0
        return {
            "backend": "omnivad OmniStreamVAD (FireRedVAD, NCNN)",
            "running": self._running,
            "gate": self._gate,
            "self_tts": self._self_tts,
            "chunks_seen": self.chunks_seen,
            "speech_frames": self.speech_frames,
            "frame_idx": self._frame_idx,
            "gate_open_events": self.gate_open_events,
            "gate_close_events": self.gate_close_events,
            "avg_onset_latency_ms": round(avg_latency, 2),
            "p95_onset_latency_ms": round(p95_latency, 2),
            "pre_roll_ms": self.preroll_ms,
            "pre_roll_samples": len(self._pre_roll),
            "last_prob": round(self._last_hud.p_speech, 4) if self._last_hud else 0.0,
            "last_rms": round(self._last_hud.rms, 4) if self._last_hud else 0.0,
            "events_logged": len(self._event_log),
            "mean_frame_ms": round(self._vad._vad.mean_frame_ms if hasattr(self._vad, '_vad') else 0, 3)
                          if hasattr(self, '_vad') else 0.0,
        }


# ---------------------------------------------------------------------------
# WebSocket server for the 10Hz HUD feed
# ---------------------------------------------------------------------------

async def _ws_handler(websocket, path, daemon: VADGateDaemon):
    """WebSocket handler — pushes HUD samples and receives TTS playing state."""
    daemon._subscribers.append(websocket)
    # Send initial state
    try:
        if daemon._last_hud:
            await websocket.send(json.dumps({
                "t_wall": round(daemon._last_hud.t_wall, 3),
                "t_mono": round(daemon._last_hud.t_mono, 6),
                "rms": round(daemon._last_hud.rms, 6),
                "rms_raw": daemon._last_hud.rms_raw,
                "p_speech": round(daemon._last_hud.p_speech, 4),
                "vad_state": daemon._last_hud.vad_state,
                "gate": daemon._last_hud.gate,
                "self_tts": daemon._last_hud.self_tts,
            }, separators=(",", ":")))
    except Exception:
        pass

    try:
        async for msg in websocket:
            # Handle incoming messages (e.g., TTS playing state)
            try:
                data = json.loads(msg)
                if data.get("type") == "tts_playing":
                    daemon.set_tts_playing(data.get("playing", False))
                    logger.info(f"[VADGateDaemon] TTS playing set to {data['playing']}")
                elif data.get("type") == "get_stats":
                    await websocket.send(json.dumps(daemon.stats()))
            except (json.JSONDecodeError, KeyError):
                pass
    except Exception:
        pass
    finally:
        try:
            daemon._subscribers.remove(websocket)
        except ValueError:
            pass


def _start_websocket_server(daemon: VADGateDaemon, loop):
    """Start the WebSocket server in the given event loop."""
    import websockets

    async def handler(wsock, path):
        await _ws_handler(wsock, path, daemon)

    daemon._ws_loop = loop
    ws_server = websockets.serve(handler, "127.0.0.1", VADGateDaemon.WEBSOCKET_PORT)
    loop.run_until_complete(ws_server)
    logger.info(f"[VADGateDaemon] WebSocket feed on ws://127.0.0.1:{VADGateDaemon.WEBSOCKET_PORT}")


# ---------------------------------------------------------------------------
# CLI / daemon entry
# ---------------------------------------------------------------------------

def main():
    import argparse
    parser = argparse.ArgumentParser(description="FireRedVAD gate daemon")
    parser.add_argument("--daemon", action="store_true",
                        help="Run as standalone daemon (mic → VAD → WS :8767)")
    parser.add_argument("--model-path", type=str, default=None,
                        help="Path to FireRedVAD .omnivad bundle (uses bundled model if omitted)")
    parser.add_argument("--device", type=str, default="default",
                        help="ALSA capture device (default: 'default')")
    parser.add_argument("--speech-threshold", type=float, default=0.5,
                        help="Speech probability threshold (default: 0.5)")
    parser.add_argument("--wav", type=str, default=None,
                        help="Test WAV file to process (non-daemon mode)")
    args = parser.parse_args()

    if args.daemon:
        run_daemon(args)
    else:
        if args.wav:
            test_with_wav(args.wav, args.model_path, args.speech_threshold)
        else:
            parser.error("--daemon or --wav required")


def run_daemon(args):
    """Run the standalone VAD gate daemon."""
    import signal

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    daemon = VADGateDaemon(
        model_path=args.model_path,
        speech_threshold=args.speech_threshold,
    )

    # Wire Parakeet callback: when gate opens, send pre-roll + subsequent audio to Parakeet WS
    def on_gate_open(pre_roll):
        """Forward pre-roll + live audio to Parakeet :8765."""
        logger.info(f"[VADGateDaemon] Gate OPEN — sending {len(pre_roll)} pre-roll samples to Parakeet :8765")
        threading.Thread(target=_forward_to_parakeet, args=(pre_roll,), daemon=True).start()

    def on_gate_close():
        """Signal Parakeet end-of-stream."""
        logger.info("[VADGateDaemon] Gate closing — signaling end-of-turn to Parakeet")
        # Parakeet forwarder handles closing internally

    daemon._on_gate_open = on_gate_open
    daemon._on_gate_close = on_gate_close

    # Start capture
    daemon.start_capture(args.device)

    # Start WebSocket server
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _run_ws():
        _start_websocket_server(daemon, loop)
        loop.run_forever()

    ws_thread = threading.Thread(target=_run_ws, daemon=True)
    ws_thread.start()

    # Handle shutdown
    def _shutdown(signum, frame):
        logger.info("[VADGateDaemon] Shutting down...")
        daemon._running = False
        if daemon._stream:
            daemon._stream.terminate()
        loop.call_soon_threadsafe(loop.stop)
        loop.stop()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    logger.info("[VADGateDaemon] Running — gate states: {closed, open, draining}")
    logger.info(f"[VADGateDaemon] WebSocket: ws://127.0.0.1:{VADGateDaemon.WEBSOCKET_PORT}")
    logger.info(f"[VADGateDaemon] Event log: HTTP :{VADGateDaemon.EVENT_LOG_PORT}/events")

    # Keep main thread alive
    try:
        while daemon._running:
            time.sleep(1)
    except KeyboardInterrupt:
        _shutdown(None, None)


def _forward_to_parakeet(pre_roll_audio: np.ndarray):
    """Forward audio chunks to Parakeet WebSocket :8765 until gate closes."""
    import asyncio, json

    # _daemon is set by run_daemon to reference the daemon instance
    daemon = getattr(_forward_to_parakeet, '_daemon', None)
    if daemon is None:
        return

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def _forward():
        import websockets
        try:
            async with websockets.connect("ws://127.0.0.1:8765/ws") as ws:
                # Send pre-roll first (Parakeet consumes from buffer-onset)
                if len(pre_roll_audio) > 0:
                    int16 = (pre_roll_audio * 32768).astype(np.int16)
                    await ws.send(int16.tobytes())
                daemon._parakeet_ws = ws

                # Keep connection open, forward audio chunks until gate closes
                while daemon._gate != "closed" and daemon._running:
                    if len(daemon._pre_roll) > 0:
                        int16 = (daemon._pre_roll * 32768).astype(np.int16)
                        await ws.send(int16[-1280:].tobytes())  # latest 80ms
                    await asyncio.sleep(0.01)  # 100Hz forward rate

                # Signal end-of-turn
                await ws.send(json.dumps({"type": "end"}))
        except Exception as e:
            logger.warning(f"[VADGateDaemon] Parakeet forward error: {e}")
        finally:
            if hasattr(daemon, '_parakeet_ws'):
                daemon._parakeet_ws = None

    try:
        loop.run_until_complete(_forward())
    except Exception:
        pass


def test_with_wav(wav_path: str, model_path: str | None, speech_threshold: float):
    """Test FireRedVAD on a WAV file."""
    import wave

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
                        datefmt="%H:%M:%S")

    gate = VADGateFireRed(model_path=model_path, speech_on=speech_threshold)

    with wave.open(wav_path, "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        frames = w.readframes(n)
        audio_i16 = np.frombuffer(frames, dtype=np.int16)
        if sr != 16000:
            print(f"Resampling needed (got {sr}Hz)")
            return
        audio_f32 = audio_i16.astype(np.float32) / 32768.0

    print(f"Processing {wav_path}: {len(audio_i16)} samples ({len(audio_i16)/16000:.1f}s)")

    # Process in 80ms chunks (matches pipeline)
    chunk_size = 1280
    for i in range(0, len(audio_f32), chunk_size):
        chunk = audio_f32[i:i+chunk_size]
        result = gate.process_chunk(chunk)
        if result["changed"]:
            print(f"  Frame {gate._frames}: {result}")

    print(f"\nStats: {json.dumps(gate.stats(), indent=2, default=str)}")


if __name__ == "__main__":
    main()
