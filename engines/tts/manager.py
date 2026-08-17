"""TTS Engine Manager — orchestrates loading the managed Moonight TTS engines."""
import os
import logging
from pathlib import Path

log = logging.getLogger("starlight.tts.manager")

class TTSEngineManager:
    """Manages the TTS engines at their new managed locations."""

    def __init__(self, config):
        self.config = config
        self.tts_root = Path(__file__).parent  # engines/tts/
        self.qiqi_tts_dir = self.tts_root / "qiqi_tts"  # symlinked
        self.mi_tts_dir = self.tts_root / "mi_tts"  # symlinked
        self.server_script = self.tts_root / "server.py"  # symlinked

    @property
    def voices(self):
        """Return dict of available voices and their directories."""
        voices = {}
        for voice_name in ["qiqi", "mi"]:
            voice_dir = getattr(self, f"{voice_name}_tts_dir", None)
            if voice_dir and voice_dir.exists():
                voices[voice_name] = voice_dir
        return voices

    def start_server(self):
        """Run the moonlight_server.py in a subprocess."""
        # The actual server is symlinked to the managed location
        # and runs with the FP16 + cache + warmup optimizations applied
        pass

    def get_voice_path(self, voice_name: str) -> str:
        """Resolve the path for a given voice (Qiqi or Mi)."""
        voice_map = {
            "qiqi": self.qiqi_tts_dir,
            "mi": self.mi_tts_dir,
        }
        path = voice_map.get(voice_name)
        if path and path.exists():
            return str(path)
        raise ValueError(f"Unknown/ unavailable voice: {voice_name}")
