"""Module 2: Acoustic Echo Cancellation — filter TTS audio from mic input.

Uses webrtc_audio_processing if available, falls back to simple
spectral subtraction, or passthrough if neither available.
"""

import numpy as np
import logging
from collections import deque
from typing import Optional

logger = logging.getLogger("moonlight.aec")


class EchoCanceller:
    """Cancel TTS playback echo from microphone input."""

    def __init__(self, sample_rate: int = 16000, enabled: bool = True):
        self.sample_rate = sample_rate
        self.enabled = enabled
        self.aec = None          # WebRTC AudioProcessing instance
        self.reference_buffer = deque(maxlen=20)  # TTS playback chunks
        self._init_attempted = False
        self._fallback_mode = "none"  # "webrtc" | "simple" | "none"

    def init(self):
        """Initialize AEC engine. Call once before use."""
        self._init_attempted = True

        # Try WebRTC AudioProcessing
        try:
            import webrtc_audio_processing as wap
            self.aec = wap.AudioProcessing()
            self.aec.aec_enable(True)
            self.aec.ns_enable(True)    # noise suppression
            self.aec.agc_enable(True)   # auto gain control
            self._fallback_mode = "webrtc"
            logger.info("[AEC] WebRTC AudioProcessing initialized (aec+ns+agc)")
            return
        except ImportError:
            logger.info("[AEC] webrtc_audio_processing not available, trying fallback")

        # Fallback: simple spectral subtraction
        self._fallback_mode = "simple"
        logger.info("[AEC] Using simple echo suppression (no WebRTC)")

    def set_reference(self, tts_chunk: np.ndarray):
        """Feed TTS playback audio as echo reference signal.

        Call this when TTS plays audio through speakers.
        """
        if self.enabled:
            self.reference_buffer.append(tts_chunk.copy())

    def process(self, mic_chunk: np.ndarray) -> np.ndarray:
        """Cancel echo from mic input using reference signal.

        Args:
            mic_chunk: int16 or float32 audio from mic

        Returns:
            clean_chunk: same dtype, echo-subtracted
        """
        if not self.enabled or not self.reference_buffer:
            return mic_chunk

        if self._fallback_mode == "webrtc" and self.aec:
            return self._process_webrtc(mic_chunk)
        elif self._fallback_mode == "simple":
            return self._process_simple(mic_chunk)
        else:
            return mic_chunk

    def _process_webrtc(self, mic_chunk: np.ndarray) -> np.ndarray:
        """WebRTC AEC processing."""
        try:
            ref = self.reference_buffer[-1]
            # WebRTC expects float32
            if mic_chunk.dtype == np.int16:
                mic_f32 = mic_chunk.astype(np.float32) / 32768.0
            else:
                mic_f32 = mic_chunk.astype(np.float32)

            if ref.dtype == np.int16:
                ref_f32 = ref.astype(np.float32) / 32768.0
            else:
                ref_f32 = ref.astype(np.float32)

            # Pad to same length
            min_len = min(len(mic_f32), len(ref_f32))
            mic_f32 = mic_f32[:min_len]
            ref_f32 = ref_f32[:min_len]

            # Process
            clean = self.aec.process(mic_f32, ref_f32)

            # Back to int16 if input was int16
            if mic_chunk.dtype == np.int16:
                return (np.clip(clean, -1.0, 1.0) * 32767).astype(np.int16)
            return clean
        except Exception as e:
            logger.warning(f"[AEC] WebRTC process failed: {e}")
            return mic_chunk

    def _process_simple(self, mic_chunk: np.ndarray) -> np.ndarray:
        """Simple echo suppression: subtract scaled reference from mic.

        Not as good as WebRTC but prevents self-triggering.
        """
        ref = self.reference_buffer[-1]

        # Convert to float32 for processing
        mic_f32 = mic_chunk.astype(np.float32) / 32768.0
        ref_f32 = ref.astype(np.float32) / 32768.0 if ref.dtype == np.int16 else ref.astype(np.float32)

        # Align lengths
        min_len = min(len(mic_f32), len(ref_f32))

        # Simple subtraction with attenuation factor
        attenuation = 0.6  # how much of the reference to subtract
        clean_f32 = mic_f32[:min_len] - attenuation * ref_f32[:min_len]

        # Clamp and convert back
        clean_f32 = np.clip(clean_f32, -1.0, 1.0)
        if mic_chunk.dtype == np.int16:
            return (clean_f32 * 32767).astype(np.int16)
        return clean_f32

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "mode": self._fallback_mode,
            "reference_buffered": len(self.reference_buffer),
        }
