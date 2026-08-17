#!/usr/bin/env python3
"""Live-transcribe an audio file with faster-whisper. Usage: transcribe.py <audio> [model]"""
import sys, subprocess, tempfile
from faster_whisper import WhisperModel

src = sys.argv[1]
model_name = sys.argv[2] if len(sys.argv) > 2 else "small"

tmp = tempfile.mktemp(suffix=".wav")
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-ar", "16000", "-ac", "1", tmp], check=True)

model = WhisperModel(model_name, device="cpu", compute_type="int8")
segments, _ = model.transcribe(tmp)
print(" ".join(s.text.strip() for s in segments).strip())