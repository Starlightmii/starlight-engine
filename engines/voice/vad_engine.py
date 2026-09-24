"""Module 3: Voice Activity Detection — Silero VAD (POST-WAKE command VAD).

SCOPE NOTE (2026-09-20, verdict 2026-09-20-firered-vad-swap): FireRedVAD is
the sole WAKE-path VAD (vad_gate_firered, commit 96cba2d). This module is
the POST-WAKE command VAD — turn-end silence timing in the main loop — and
retains Silero BY DESIGN (main.py: "VADEngine below stays for the POST-WAKE
command VAD"). Its boot-time "[VAD] Loading Silero VAD model..." journal
line is therefore expected and does NOT contradict the wake-path swap.

Detects speech/silence in audio chunks. Fires SpeechDetected and
SilenceDetected events via callback. Integrates with SemanticVAD.
"""

import numpy as np
import torch
import time
import logging
from typing import TYPE_CHECKING, Optional, Callable

if TYPE_CHECKING:  # forward-ref only; the real hook is injected by main.py
    from semantic_vad import SemanticVAD

logger = logging.getLogger("moonlight.vad")


class VADEngine:
    """Silero VAD for speech/silence detection."""

    def __init__(
        self,
        silence_threshold: float = 0.7,
        speech_confidence: float = 0.5,
        sample_rate: int = 16000,
        semantic_enabled: bool = False,
        semantic_min_silence: float = 0.3,
        semantic_max_hold: float = 1.2,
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

        # P3 (Phase 8): semantic VAD gating.
        # When enabled, the silence-fire threshold becomes dynamic:
        #   complete thought   → fire after semantic_min_silence (0.3s)
        #   incomplete thought → hold the mic up to semantic_max_hold (1.2s)
        # Requires ASR partials during recording (LiveASR streaming provides
        # them — the original 2026-08-16 blocker no longer applies).
        self.semantic_enabled = semantic_enabled
        self.semantic_min_silence = semantic_min_silence
        self.semantic_max_hold = semantic_max_hold

        # Callbacks (event bus)
        self.on_speech_detected: Optional[Callable] = None
        self.on_silence_detected: Optional[Callable] = None

        # Semantic VAD hook (Module 6); Optional: main.py injects at line 298
        self.semantic_vad: Optional["SemanticVAD"] = None

        # hysteresis buffer for model (Silero needs 512 samples at 16kHz)
        self._buffer = np.array([], dtype=np.float32)

    def load(self):
        """Load Silero VAD model from torch hub."""
        logger.info("[VAD] Loading Silero VAD model...")
        self.model, _utils = torch.hub.load(  # pyright: ignore[reportGeneralTypeIssues] — torch stubs type hub.load's return as object, not a tuple
            repo_or_dir="snakers4/silero-vad",
            model="silero_vad",
            trust_repo=True,  # pyright: ignore[reportArgumentType] — torch stubs say str; runtime accepts bool|str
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
                # P3 (Phase 8): dynamic silence threshold via semantic VAD.
                #   complete   → fire after semantic_min_silence (0.3s)
                #   incomplete → hold up to semantic_max_hold (1.2s)
                #   disabled   → fixed silence_threshold (legacy)
                if self.semantic_enabled and self.semantic_vad is not None:
                    if self.semantic_vad.is_complete():
                        fire_after = self.semantic_min_silence
                    else:
                        fire_after = self.semantic_max_hold
                else:
                    fire_after = self.silence_threshold
                if self._silence_duration >= fire_after:
                    self.is_speaking = False
                    logger.info(
                        f"[VAD] Silence detected after {self._silence_duration:.2f}s "
                        f"(semantic={'on' if self.semantic_enabled else 'off'}, "
                        f"complete={self.semantic_vad.is_complete() if self.semantic_vad else 'n/a'}, "
                        f"fire_after={fire_after:.2f}s)"
                    )
                    if self.on_silence_detected:
                        self.on_silence_detected({
                            "duration": self._silence_duration,
                            "semantic_complete": bool(
                                self.semantic_vad.is_complete()
                            ) if self.semantic_vad else None,
                        })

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
