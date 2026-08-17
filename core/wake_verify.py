"""Wake word detection + speaker verification."""
import logging
import numpy as np
from pathlib import Path

log = logging.getLogger("starlight.wake_verify")


class WakeWordDetector:
    """Loads moonlight_v1.onnx and zero_two_v1.onnx, detects wake words."""

    def __init__(self, config):
        self.models = {}
        self.threshold = config.get("wake", {}).get("threshold", 0.3)
        self._load_models()

    def _load_models(self):
        """Load ONNX wake word models."""
        model_dir = Path.home() / ".hermes" / "moonlight-engine" / "data" / "wakeword_models"
        for name in ["moonlight_v1", "zero_two_v1"]:
            model_path = model_dir / f"{name}.onnx"
            if model_path.exists():
                log.info(f"Loaded wake model: {name}")
                self.models[name] = str(model_path)
            else:
                log.warning(f"Wake model not found: {model_path}")

    def detect(self, audio_chunk: np.ndarray) -> dict:
        """Check audio chunk against all wake models.
        Returns: {"detected": bool, "persona": str, "confidence": float}
        """
        # Convert float32 → int16 for ONNX (the int16 fix!)
        audio_int16 = (np.clip(audio_chunk, -1.0, 1.0) * 32767).astype(np.int16)

        best_score = 0.0
        best_persona = None
        for name, model_path in self.models.items():
            # Run ONNX inference (placeholder — use onnxruntime)
            score = 0.0  # TODO: actual inference
            if score > best_score:
                best_score = score
                best_persona = name.replace("_v1", "")

        if best_score >= self.threshold:
            return {"detected": True, "persona": best_persona, "confidence": best_score}
        return {"detected": False, "persona": None, "confidence": best_score}


class SpeakerVerifier:
    """ECAPA-TDNN speaker verification."""

    def __init__(self, config):
        self.threshold = config.get("verify", {}).get("threshold", 0.55)
        self.owner_embedding = None
        self._load_embedding()

    def _load_embedding(self):
        """Load owner embedding from data/biometrics/."""
        emb_path = Path.home() / ".hermes" / "moonlight-engine" / "data" / "biometrics" / "starlight_embedding.pt"
        if emb_path.exists():
            # Import torch only if needed
            import torch
            self.owner_embedding = torch.load(emb_path, map_location="cpu")
            log.info("Owner embedding loaded")
        else:
            log.warning(f"Owner embedding not found: {emb_path}")

    def verify(self, audio: np.ndarray) -> dict:
        """Verify speaker. Returns: {"verified": bool, "score": float}"""
        if self.owner_embedding is None:
            return {"verified": True, "score": 1.0}  # Skip if no embedding

        # Run ECAPA-TDNN (placeholder — use speechbrain)
        score = 0.0  # TODO: actual inference
        return {"verified": score >= self.threshold, "score": score}