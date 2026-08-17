"""
Qiqi TTS — Standalone GPT-SoVITS Text-to-Speech Module
=======================================================
A clean wrapper around GPT-SoVITS inference for the Qiqi voice model.
This is a FULLY STANDALONE module. It contains all necessary source
code and models inside itself.

Usage:
    from qiqi_tts import QiqiTTS

    tts = QiqiTTS()
    tts.synthesize("Hello world!", output_path="output.wav")
"""

import os
import sys
import builtins

# ── Environment Configuration ──
# (No handle-breaking monkeypatches here to ensure stability on Windows)

# ── Auto-configure sys.path so it imports from our LOCAL src/ folder ──
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_SRC_DIR = os.path.join(_THIS_DIR, "src")
_SRC_GPT_DIR = os.path.join(_SRC_DIR, "GPT_SoVITS")
_SRC_ERES_DIR = os.path.join(_SRC_GPT_DIR, "eres2net")
_SRC_F5_DIR = os.path.join(_SRC_GPT_DIR, "f5_tts")

# Add the local src directory to path so GPT-SoVITS code works unmodified
for _p in [_SRC_DIR, _SRC_GPT_DIR, _SRC_ERES_DIR, _SRC_F5_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Now import and expose the main class
from .tts_engine import QiqiTTS  # noqa: E402

__all__ = ["QiqiTTS"]
__version__ = "2.0.0-standalone"
