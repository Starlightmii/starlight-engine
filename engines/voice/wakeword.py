"""Module 4: Wake Word Detector — Custom ONNX models via AudioFeatures

Primary: Custom ONNX DNN models (moonlight_v1.onnx, zero_two_v1.onnx)
  - Trained on real voice samples with openwakeword's AudioFeatures.embed_clips
  - Processes 2-second sliding windows (32000 samples → 16 feature frames × 96-dim)
  - ONNX inference directly on features (matches training distribution)

Secondary: Keyword matching on ASR transcript partials (when ASR available)
"""

import numpy as np
import time
import logging
import os
from typing import Optional, Callable, Dict, Any

try:
    from vad_metrics import VADTelemetry
except ImportError:
    VADTelemetry = None

logger = logging.getLogger("moonlight.wake")

# 2 seconds at 16kHz = 32000 samples → produces exactly 16 feature frames
WINDOW_SAMPLES = 32000
CHUNK_SIZE = 1280  # 80ms per feature frame
# N3: minimum audio before we start scoring (zero-padded up to WINDOW_SAMPLES).
# Short wake words (~1s) were missed because we waited for a full 2s buffer,
# diluting the word with trailing silence. 0.8s is enough for a clean score.
MIN_SCORE_SAMPLES = 12800  # 0.8s
# N3: a score above this triggers on a SINGLE frame (no consecutive requirement).
# The moonlight model peaks lower (~0.4-0.8) than zero_two (~0.96), so requiring
# 2 consecutive frames dropped valid single-peak detections.
STRONG_SCORE = 0.6


class WakeWordDetector:
    """Wake word detection using custom ONNX models with AudioFeatures."""

    WAKE_KEYWORDS = {
        "moonlight": ["moonlight", "moon lite", "moon light", "moonlite"],
        "zero_two": ["zero two", "zero2", "zero too", "002", "zero to"],
    }

    def __init__(
        self,
        threshold: "float | dict" = 0.5,
        cooldown: float = 2.0,
        models_dir: str = "data/wakeword_models",
        consecutive_frames: int = 2,
        vad_gate=None,
    ):
        self.threshold = threshold if isinstance(threshold, dict) else {"moonlight": 0.5, "zero_two": 0.7}
        self.cooldown = cooldown
        self.models_dir = models_dir
        self.consecutive_frames = consecutive_frames
        self.vad_gate = vad_gate            # optional VAD gate (VADGateFireRed; Silero retired 2026-09-19)
        self.last_vad = None              # last gate verdict dict (for /debug)
        self._silent_chunks_skipped = 0   # metric: wake inferences avoided
        self.vad_telemetry: Optional[Any] = None  # VADTelemetry (set by VoicePipeline in main.py)
        self.models: Dict[str, dict] = {}
        self.last_wake_time = 0
        self.running = False
        self.last_scores: Dict[str, float] = {}
        self._consecutive_hits: Dict[str, int] = {}

        self.on_wake_detected: Optional[Callable] = None
        self._mode = "keyword"  # "onnx" | "keyword"
        self._audio_features = None  # openwakeword.utils.AudioFeatures
        self._onnx_sessions: Dict[str, object] = {}  # name → onnxruntime session
        self._audio_buffer = np.array([], dtype=np.int16)  # rolling audio buffer
        self._chunks_since_inference = 0
        self._inference_interval = 1  # run ONNX every chunk (80ms) — embed_clips is fast

    def load_models(self):
        """Load custom ONNX models and AudioFeatures."""
        try:
            os.environ["PYTHONPATH"] = ""
            import onnxruntime as ort
            from openwakeword.utils import AudioFeatures

            onnx_files = {
                # v6 (2026-09-02): word-keyed semantics restored — owner-saying-
                # "moonlight" clips moved from negatives (v4's flaw) to positives;
                # live-room noise augmentation (ambient @0-25dB SNR, p=0.6).
                # Bench: 60/60 pos ≥0.951, noise-proof @15dB, zt-speech max 0.604
                # (stateless ≤0.125; v3's was 0.978). Deployed with threshold 0.5.
                "moonlight": os.path.join(self.models_dir, "moonlight_v6.onnx"),
                # v3 (2026-09-02): same noise-aug recipe. Root-cause fix —
                # v2 (clean phone clips) collapsed on the live mic (0.002-0.008)
                # because the room's ~18k-RMS ambient at just 20dB SNR was out
                # of distribution. v3: 60/60 pos, 0.999 @15dB SNR, zt-word cross 0.003.
                "zero_two": os.path.join(self.models_dir, "zero_two_v3.onnx"),
            }
            # Superseded models (moonlight v1-v5, zero_two v1/v2) pruned 2026-09-19.
            # If a live model is missing, `available` stays empty -> keyword mode.

            available = {name: path for name, path in onnx_files.items() if os.path.isfile(path)}

            if available:
                # Initialize AudioFeatures (same feature extractor used in training)
                self._audio_features = AudioFeatures(device='cpu')
                # Warmup: first embed_clips call initializes internal models
                _ = self._audio_features.embed_clips(
                    np.zeros((1, WINDOW_SAMPLES), dtype=np.int16), batch_size=1, ncpu=1
                )

                for name, path in available.items():
                    # Cap threads: default (0=auto) spawns up to cpu_count (12)
                    # per inference. Wake model is tiny + runs every 80ms, so a
                    # 12-thread pool per call pegs CPU (~630% observed). 2 threads
                    # is plenty for this model and keeps the loop cool.
                    so = ort.SessionOptions()
                    so.intra_op_num_threads = 2
                    so.inter_op_num_threads = 1
                    sess = ort.InferenceSession(path, sess_options=so, providers=['CPUExecutionProvider'])
                    self._onnx_sessions[name] = sess
                    self.models[name] = {"persona": name, "last_score": 0.0}
                    self.last_scores[name] = 0.0
                    self._consecutive_hits[name] = 0
                    logger.info(f"[WAKE] ONNX loaded: {name} ({os.path.getsize(path)} bytes)")

                self._mode = "onnx"
                logger.info(f"[WAKE] ONNX mode: {list(available.keys())}, threshold={self.threshold}")
            else:
                self._mode = "keyword"
                logger.warning("[WAKE] No ONNX models found, keyword-only mode")

        except Exception as e:
            self._mode = "keyword"
            logger.warning(f"[WAKE] ONNX load failed ({e}), keyword-only mode")

        # Keyword mode always available as fallback
        if not self.models:
            for name in self.WAKE_KEYWORDS:
                self.models[name] = {"persona": name, "last_score": 0.0}
                self.last_scores[name] = 0.0
                self._consecutive_hits[name] = 0

    def check_keyword(self, transcript: str) -> Optional[str]:
        """Check ASR transcript for wake phrases. Secondary detection method."""
        if not transcript:
            return None
        text = transcript.lower().strip()

        now = time.time()
        if now - self.last_wake_time < self.cooldown:
            return None

        for persona, keywords in self.WAKE_KEYWORDS.items():
            for kw in keywords:
                if kw in text:
                    self.last_wake_time = now
                    logger.info(f"[WAKE] Keyword '{kw}' → persona={persona}")
                    return persona
        return None

    def _predict_window(self, audio_window: np.ndarray) -> Dict[str, float]:
        """Run ONNX models on a 2s audio window using embed_clips features.

        audio_window: int16 numpy array, exactly WINDOW_SAMPLES (32000) samples
        Returns {name: score}
        """
        scores = {}
        if self._audio_features is None or not self._onnx_sessions:
            return scores
        try:
            # Compute features using SAME method as training (embed_clips)
            features = self._audio_features.embed_clips(
                audio_window[None, :], batch_size=1, ncpu=1
            )  # (1, 16, 96)

            for name, sess in self._onnx_sessions.items():
                input_name = sess.get_inputs()[0].name
                score = sess.run(None, {input_name: features.astype(np.float32)})[0]
                s = float(score.max())
                self.models[name]["last_score"] = s
                self.last_scores[name] = s
                scores[name] = s
        except Exception as e:
            logger.debug(f"[WAKE] predict error: {e}")
            for name in self.models:
                scores[name] = 0.0
        return scores

    def flush(self) -> None:
        """Drop the rolling window and hit counters.

        A time cooldown alone cannot stop re-detection: the 2s window still
        HOLDS the wake word that just triggered, so as soon as the cooldown
        lapses the same audio scores 0.999 again. With a presence ack in the
        room (and no AEC reference — feed_tts_reference has no callers) that
        became a self-sustaining wake storm: every wake played an ack, the
        ack kept the mic hot, and the retained wake word re-fired.
        """
        self._audio_buffer = np.zeros(0, dtype=np.int16)
        self._consecutive_hits = {}
        self._chunks_since_inference = 0
        self.last_scores = {k: 0.0 for k in self.models}

    def check_wake(self, chunk: np.ndarray, armed: bool = True,
                     allow_trigger: bool = True) -> Optional[str]:
        """Audio wake detection (ONNX mode, primary).

        Accumulates audio chunks into a rolling 2s buffer, then runs
        ONNX inference on the full window. Triggers when score > threshold
        for consecutive_frames consecutive windows.

        `armed=False` (playback in the room: TTS, or a presence ack) still
        feeds the VAD gate and telemetry — F1's "hearing" readout and
        /debug/wake stay live — but neither scores the window nor consumes
        the cooldown. Scoring our own output is what turned every reply
        into a fresh wake; consuming the cooldown while disarmed would
        swallow the user's real wake word right after she finishes.

        `allow_trigger=False` scores and publishes last_scores (the F1 wake
        meters) but returns no persona: that is the ASR-wake mode, where
        FireRed alone opens turns and the TRANSCRIPT decides whether she
        answers (engines/voice/wake_words.py).
        """
        if self._mode != "onnx" or not self._onnx_sessions:
            return None

        # VAD gating (2026-09-01): the FireRed gate decides whether this
        # chunk contains speech. In silence we skip wake inference entirely
        # except on a 320ms heartbeat (every 4th chunk) to keep the rolling
        # buffer fresh and catch slow speech onsets. This cut the idle CPU of
        # the loop from ~250% (feature extraction on every 80ms chunk of
        # noise) to a fraction, and removes score-noise on non-speech audio
        # (claps, music, keyboard).
        # NOTE (2026-10-18): check_wake READS the current gate verdict — it no
        # longer feeds the gate itself. The main loop feeds it exactly once per
        # chunk (main.py section 3); feeding here too double-advanced the
        # frame clock in listen-all (hysteresis ran at 2x real time) and could
        # starve the gate in gated mode when wake.mode != "onnx". last_vad
        # (read by the clap path in main.py) stays current even during the
        # post-wake cooldown window.
        if self.vad_gate is not None:
            gate = {
                "is_speech": self.vad_gate.in_speech,
                "prob": self.vad_gate.last_prob,
            }
            self.last_vad = gate
            if self.vad_telemetry is not None:
                fchunk = chunk.astype(np.float32) / 32768.0 if chunk.dtype == np.int16 else chunk.astype(np.float32)
                self.vad_telemetry.tick(fchunk, gate, wake_score=None)
            if not gate["is_speech"]:
                self._silent_chunks_skipped += 1
                if self._chunks_since_inference < 3:  # heartbeat cadence 320ms
                    self.last_scores = {k: 0.0 for k in self.models}
                    return None
                # else fall through: heartbeat inference on this silent chunk
            else:
                self._chunks_since_inference = 0  # full cadence in speech

        # disarmed (TTS / presence ack playing): the gate + telemetry above
        # already ran, so stop here — no window growth, no inference, no
        # cooldown burn
        if not armed:
            return None

        now = time.time()
        if now - self.last_wake_time < self.cooldown:
            return None

        # Ensure chunk is int16
        if chunk.dtype != np.int16:
            chunk = (chunk * 32767).astype(np.int16)

        # Append to rolling buffer
        self._audio_buffer = np.concatenate([self._audio_buffer, chunk])
        # Keep last WINDOW_SAMPLES
        if len(self._audio_buffer) > WINDOW_SAMPLES:
            self._audio_buffer = self._audio_buffer[-WINDOW_SAMPLES:]

        # Need a full 2s window — the ONNX models were trained on full windows;
        # zero-padding short buffers produces out-of-distribution features and
        # FALSE POSITIVES (measured: negatives 0.04 → 0.33 when padded). Do not pad.
        if len(self._audio_buffer) < WINDOW_SAMPLES:
            return None

        # Run inference every N chunks (not every chunk — embed_clips is expensive)
        self._chunks_since_inference += 1
        if self._chunks_since_inference < self._inference_interval:
            return None
        self._chunks_since_inference = 0

        scores = self._predict_window(self._audio_buffer)

        for name, score in scores.items():
            thresh = self.threshold.get(name, 0.5) if isinstance(self.threshold, dict) else self.threshold
            if score > thresh:
                self._consecutive_hits[name] = self._consecutive_hits.get(name, 0) + 1
                # N3: a strong score triggers immediately (single peak); weaker
                # scores still need consecutive_frames to guard against noise.
                # The moonlight model peaks lower (~0.4-0.8) than zero_two (~0.96),
                # so requiring 2 consecutive frames dropped valid single-peak hits.
                strong = score >= STRONG_SCORE
                if strong or self._consecutive_hits[name] >= self.consecutive_frames:
                    persona = self.models[name]["persona"]
                    self.last_wake_time = now
                    self._consecutive_hits[name] = 0
                    # flush the window that produced this hit (see flush())
                    self._audio_buffer = np.zeros(0, dtype=np.int16)
                    logger.info(f"[WAKE] ONNX {name}: score={score:.3f} persona={persona}{' (strong)' if strong else ''}")
                    if allow_trigger:
                        return persona
            else:
                self._consecutive_hits[name] = 0
        return None

    @property
    def mode(self) -> str:
        return self._mode

    def stats(self) -> dict:
        return {
            "mode": self._mode,
            "threshold": self.threshold,
            "cooldown": self.cooldown,
            "consecutive_frames": self.consecutive_frames,
            "last_scores": {k: round(v, 4) for k, v in self.last_scores.items()},
            "models_loaded": list(self.models.keys()),
            "buffer_len": len(self._audio_buffer),
        }
