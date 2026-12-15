"""WAV decoding/resampling for the file API — one documented resampler.

Accepts WAV only (PCM16/PCM24/float32, any rate, mono or stereo). Stereo is
averaged to mono; everything is returned as float32 mono @ 16 kHz.
"""
import io

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

TARGET_SR = 16000


class AudioError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def decode_wav(data: bytes):
    """-> (float32 mono ndarray @16 kHz, duration_s). Raises AudioError."""
    if not data:
        raise AudioError("invalid_audio", "empty upload")
    try:
        info = sf.info(io.BytesIO(data))
    except Exception as e:
        raise AudioError("unsupported_format", f"not a readable audio file: {e}")
    if info.format != "WAV":
        raise AudioError("unsupported_format", f"only WAV is supported, got {info.format}")
    try:
        audio, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    except Exception as e:
        raise AudioError("invalid_audio", f"cannot decode WAV: {e}")
    if audio.size == 0 or sr <= 0:
        raise AudioError("invalid_audio", "no audio frames")
    if audio.shape[1] > 1:
        audio = audio.mean(axis=1, keepdims=True)
    if sr != TARGET_SR:
        audio = resample_poly(audio, TARGET_SR, sr, axis=0)
    mono = np.ascontiguousarray(audio[:, 0], dtype=np.float32)
    return mono, mono.size / TARGET_SR


def is_effectively_silent(mono, min_rms=1e-4):
    if mono.size == 0:
        return True
    rms = float(np.sqrt(np.mean(np.square(mono, dtype=np.float64))))
    return rms < min_rms
