"""Module 7: Speaker Verification — ECAPA-TDNN (SpeechBrain).

Verifies the speaker is the owner (Starlight) before processing command.

NOTE: The owner embedding file (starlight_embedding.pt) was deleted with
the old moonlight-engine dir (2026-08-06 cleanup). To restore:
  1. Run enroll_voice.py with a recording of Starlight
  2. Save embedding to data/biometrics/starlight_embedding.pt
  3. Set VERIFY_EMBEDDING config to point to it

Until then, this module runs in DISABLED mode (all speakers verified).
"""

import numpy as np
import time
import logging
import os
from typing import Optional, Callable

logger = logging.getLogger("moonlight.verify")


class SpeakerVerifier:
    """ECAPA-TDNN speaker verification via SpeechBrain."""

    def __init__(
        self,
        threshold: float = 0.55,
        cache_seconds: float = 30.0,
        fast_path_threshold: float = 0.9,
        embedding_path: str = "data/biometrics/starlight_embedding.pt",
    ):
        self.classifier = None
        self.owner_embedding = None
        self.threshold = threshold
        self.cache_seconds = cache_seconds
        self.fast_path_threshold = fast_path_threshold
        self.embedding_path = embedding_path
        self.last_verified_time = 0
        self.last_score = 0.0
        self._enabled = False

        self.on_verified: Optional[Callable] = None
        self.on_rejected: Optional[Callable] = None

    def load(self):
        """Load SpeechBrain ECAPA model and owner embedding."""
        # Check embedding exists
        if not os.path.isfile(self.embedding_path):
            logger.warning(
                f"[VERIFY] Owner embedding not found at {self.embedding_path}. "
                f"Running in DISABLED mode (all speakers verified). "
                f"To enable: record Starlight's voice and create embedding."
            )
            return

        try:
            import torch
            from speechbrain.inference.speaker import EncoderClassifier
            self.classifier = EncoderClassifier.from_hparams(
                source="speechbrain/spkrec-ecapa-voxceleb",
                run_opts={"device": "cpu"},
            )
            # Load owner embedding
            self.owner_embedding = torch.load(self.embedding_path).squeeze()
            self._enabled = True
            logger.info(
                f"[VERIFY] Loaded: classifier + owner embedding "
                f"(threshold={self.threshold})"
            )
        except ImportError:
            logger.warning(
                "[VERIFY] speechbrain not installed — DISABLED mode"
            )
        except Exception as e:
            logger.warning(f"[VERIFY] Load failed: {e} — DISABLED mode")

    def verify(self, audio: np.ndarray, wake_confidence: float = 0.0) -> dict:
        """Verify speaker identity.

        Args:
            audio: int16 or float32 audio at 16kHz
            wake_confidence: wake word score (high = skip full verify)

        Returns:
            {verified: bool, score: float, cached: bool}
        """
        # Disabled mode: always verified
        if not self._enabled:
            return {"verified": True, "score": 1.0, "cached": False, "mode": "disabled"}

        now = time.time()

        # Fast path: very high wake confidence + recent verify
        if (wake_confidence > self.fast_path_threshold and
                now - self.last_verified_time < self.cache_seconds):
            logger.info(f"[VERIFY] Fast path (wake={wake_confidence:.2f}, cached)")
            return {"verified": True, "score": 1.0, "cached": True, "mode": "fastpath"}

        # Cache: verified within last 30s
        if now - self.last_verified_time < self.cache_seconds:
            logger.info("[VERIFY] Cached (recent verify)")
            return {"verified": True, "score": self.last_score, "cached": True, "mode": "cached"}

        # Full verification
        try:
            if audio.dtype == np.int16:
                audio_f32 = audio.astype(np.float32) / 32768.0
            else:
                audio_f32 = audio.astype(np.float32)

            # Minimum audio energy check — skip verify if recording is too quiet
            rms = float(np.sqrt(np.mean(audio_f32 ** 2)))
            if rms < 0.01:
                logger.warning(f"[VERIFY] Audio too quiet (rms={rms:.4f}), skipping verification")
                return {"verified": False, "score": 0.0, "cached": False, "mode": "too_quiet"}

            import torch
            tensor = torch.from_numpy(audio_f32).unsqueeze(0)
            embedding = self.classifier.encode_batch(tensor).squeeze()

            score = torch.nn.functional.cosine_similarity(
                self.owner_embedding.unsqueeze(0),
                embedding.unsqueeze(0),
            ).item()
            self.last_score = score

            verified = score > self.threshold
            if verified:
                self.last_verified_time = now
                logger.info(f"[VERIFY] Verified (score={score:.3f})")
                if self.on_verified:
                    self.on_verified({"score": score})
            else:
                logger.warning(f"[VERIFY] Rejected (score={score:.3f})")
                if self.on_rejected:
                    self.on_rejected({"score": score})

            return {"verified": verified, "score": round(score, 4), "cached": False, "mode": "full"}

        except Exception as e:
            logger.error(f"[VERIFY] Error: {e}")
            return {"verified": False, "score": 0.0, "cached": False, "mode": "error"}

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, on: bool) -> None:
        # F5 switch: runtime gate without unloading the model. Refuse ON
        # when load() left us in disabled mode (no embedding/classifier) —
        # verify() would crash on the None classifier.
        if on and (self.classifier is None or self.owner_embedding is None):
            logger.warning("[VERIFY] can't enable: model/embedding not loaded")
            return
        self._enabled = bool(on)

    def stats(self) -> dict:
        return {
            "enabled": self._enabled,
            "threshold": self.threshold,
            "last_score": round(self.last_score, 4),
            "cache_seconds": self.cache_seconds,
        }
