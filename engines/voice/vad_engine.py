"""Module 3: Voice Activity Detection — FireRed-driven turn-end timing.

SCOPE (2026-10-18, user directive: "we only using firered vad no other vad
needed"): FireRedVAD (vad_gate_firered, via omnivad/NCNN) is the ONLY VAD in
the pipeline. This module no longer runs a model of its own — the Silero
inference was removed. It is the POST-WAKE command VAD state machine: it
consumes the FireRed gate's per-chunk verdict (fed once per chunk by the main
loop) and keeps the turn-end timing contract on top of it:

    silence run -> semantic fire_after (complete/incomplete thought)
                -> endpoint_fn (service_asr smart endpoint)
                -> on_silence_detected (CommandBuffer closes the recording)

Fires SpeechDetected and SilenceDetected events via callback. Integrates
with SemanticVAD (transcript-completeness heuristic, not an audio model).
"""

import time
import logging
from typing import TYPE_CHECKING, Optional, Callable

if TYPE_CHECKING:  # forward-ref only; the real hook is injected by main.py
    from semantic_vad import SemanticVAD

logger = logging.getLogger("moonlight.vad")


class VADEngine:
    """FireRed-driven speech/silence timing state machine (no model of its own).

    The FireRed gate already provides smoothed probabilities + hysteresis
    (min_speech_frame / min_silence_frame); this class must not add a second
    detector — it only measures how long the silence has lasted and decides
    when that silence closes the turn.
    """

    def __init__(
        self,
        silence_threshold: float = 0.7,
        speech_confidence: float = 0.5,
        sample_rate: int = 16000,
        semantic_enabled: bool = False,
        semantic_min_silence: float = 0.3,
        semantic_max_hold: float = 1.2,
    ):
        self.silence_threshold = silence_threshold  # seconds of silence to fire
        self.speech_confidence = speech_confidence  # informational (gate decides)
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

        # Semantic VAD hook (Module 6); Optional: main.py injects after init
        self.semantic_vad: Optional["SemanticVAD"] = None

        # P1 smart endpoint hook (service_asr.smart_endpoint_after). Called
        # with the computed fire_after; may only SHORTEN it (250 ms when the
        # live transcript ends in . ? !). Flag-gated in service_asr; when the
        # flag is off the hook returns the value unchanged.
        self.endpoint_fn: Optional[Callable[[float], float]] = None

    def feed(self, is_speech: bool, confidence: float = 0.0) -> dict:
        """Advance the timing state machine with the FireRed verdict for
        the current chunk (call once per chunk, after feeding the gate).

        Args:
            is_speech: the FireRed gate's current in_speech decision
            confidence: the gate's last smoothed probability (telemetry)

        Returns:
            {is_speech, confidence, silence_duration}
        """
        self._last_confidence = float(confidence or 0.0)
        now = time.time()

        if is_speech:
            if not self.is_speaking:
                self.is_speaking = True
                self.speech_start_time = now
                logger.info(f"[VAD] Speech detected (FireRed, prob={self._last_confidence:.3f})")
                if self.on_speech_detected:
                    self.on_speech_detected({"confidence": self._last_confidence})
            self.last_speech_time = now
            self._silence_duration = 0.0
        elif self.is_speaking:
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
            if self.endpoint_fn is not None:
                try:
                    fire_after = float(self.endpoint_fn(fire_after))
                except Exception as e:
                    logger.warning(f"[VAD] endpoint_fn failed: {e}")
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
            "confidence": round(self._last_confidence, 4),
            "silence_duration": round(self._silence_duration, 3),
        }

    def reset(self):
        """Reset VAD state."""
        self.is_speaking = False
        self.speech_start_time = 0
        self.last_speech_time = 0
        self._silence_duration = 0.0

    def stats(self) -> dict:
        return {
            "is_speaking": self.is_speaking,
            "confidence": round(self._last_confidence, 4),
            "silence_duration": round(self._silence_duration, 3),
            "silence_threshold": self.silence_threshold,
            "source": "FireRed gate (vad_gate_firered)",
            "loaded": True,  # backend proven at pipeline init (fails loud otherwise)
        }
