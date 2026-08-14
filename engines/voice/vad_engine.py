"""Module 3: Voice Activity Detection — Silero VAD.

Detects speech/silence in audio chunks. Fires SpeechDetected and
SilenceDetected events via callback. Integrates with SemanticVAD.
"""

import numpy as np
import torch
import time
import logging
from typing import Optional, Callable

logger = logging.getLogger("moonlight.vad")


class VADEngine:
    """Silero VAD for speech/silence detection."""

    def __init__(
        self,
        silence_threshold: float = 0.7,
        speech_confidence: float = 0.5,
        sample_rate: int = 16000,
    ):
        self.model = None
        self.silence_threshold = silence_threshold  # seconds of silence to fire
        self.speech_confidence = speech_confidence
        self.sample_rate = sample_rate
        self.is_speaking = False
        self.speech_start_time = 0
        self.last_speech_time = 0
        self._last_confidence = 0.0
        self._silence_duration = 0.0

        # Callbacks (event bus)
        self.on_speech_detected: Optional[Callable] = None
        self.on_silence_detected: Optional[Callable] = None

        # Semantic VAD hook (Module 6)
        self.semantic_vad = None

        # hysteresis buffer for model (Silero needs 512 samples at 16kHz)
        self._buffer = np.array([], dtype=np.float32)

    def load(self):
        """Load Silero VAD model from torch hub."""
        logger.info("[VAD] Loading Silero VAD model...")
        self.model, _utils = torch.hub.load(
            repo_or_dir="snakers4/silero-vad",
            model="silero_vad",
            trust_repo=True,
        )
        self.model.eval()
        logger.info("[VAD] Silero VAD loaded (CPU)")

    def process_chunk(self, chunk: np.ndarray) -> dict:
        """Process one audio chunk, return VAD state.

        Args:
            chunk: int16 or float32 audio at 16kHz

        Returns:
            {is_speech, confidence, silence_duration}
        """
        if self.model is None:
            return {"is_speech": False, "confidence": 0.0, "silence_duration": 0.0}

        # Convert to float32
        if chunk.dtype == np.int16:
            audio_f32 = chunk.astype(np.float32) / 32768.0
        else:
            audio_f32 = chunk.astype(np.float32)

        # Buffer to 512 samples (Silero minimum)
        self._buffer = np.concatenate([self._buffer, audio_f32])
        if len(self._buffer) < 512:
            return {
                "is_speech": self.is_speaking,
                "confidence": 0.0,
                "silence_duration": self._silence_duration,
            }

        # Take exactly 512 samples
        block = self._buffer[:512]
        self._buffer = self._buffer[512:]

        # Inference
        tensor = torch.from_numpy(block).float().unsqueeze(0)
        with torch.no_grad():
            confidence = self.model(tensor, self.sample_rate).item()
        self._last_confidence = confidence

        now = time.time()

        if confidence > self.speech_confidence:
            if not self.is_speaking:
                self.is_speaking = True
                self.speech_start_time = now
                logger.info(f"[VAD] Speech detected (conf={confidence:.3f})")
                if self.on_speech_detected:
                    self.on_speech_detected({"confidence": confidence})
            self.last_speech_time = now
            self._silence_duration = 0.0
        else:
            if self.is_speaking:
                self._silence_duration = now - self.last_speech_time
                if self._silence_duration >= self.silence_threshold:
                    self.is_speaking = False
                    # Check Semantic VAD before firing
                    semantic_complete = True
                    if self.semantic_vad:
                        semantic_complete = self.semantic_vad.is_complete()

                    if semantic_complete:
                        logger.info(
                            f"[VAD] Silence detected after {self._silence_duration:.2f}s"
                        )
                        if self.on_silence_detected:
                            self.on_silence_detected({
                                "duration": self._silence_duration,
                            })
                    else:
                        logger.info(
                            f"[VAD] Silence but semantic incomplete, keeping mic open"
                        )

        return {
            "is_speech": self.is_speaking,
            "confidence": round(confidence, 4),
            "silence_duration": round(self._silence_duration, 3),
        }

    def reset(self):
        """Reset VAD state."""
        self.is_speaking = False
        self.speech_start_time = 0
        self.last_speech_time = 0
        self._silence_duration = 0.0
        self._buffer = np.array([], dtype=np.float32)

    def stats(self) -> dict:
        return {
            "is_speaking": self.is_speaking,
            "confidence": round(self._last_confidence, 4),
            "silence_duration": round(self._silence_duration, 3),
            "silence_threshold": self.silence_threshold,
            "loaded": self.model is not None,
        }
