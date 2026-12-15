import io
import wave

import numpy as np
import pytest

from asr_service import audio as A


def _wav_bytes(samples_int16, rate=16000, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples_int16.astype(np.int16).tobytes())
    return buf.getvalue()


def _tone(seconds, rate, freq=440.0, channels=1):
    t = np.arange(int(seconds * rate)) / rate
    sig = (0.5 * np.sin(2 * np.pi * freq * t) * 32767).astype(np.int16)
    if channels == 2:
        sig = np.repeat(sig[:, None], 2, axis=1).reshape(-1)
    return sig


def test_decode_mono_16k():
    data = _wav_bytes(_tone(0.5, 16000))
    mono, dur = A.decode_wav(data)
    assert mono.dtype == np.float32
    assert abs(dur - 0.5) < 0.01
    assert mono.shape == (8000,)


def test_decode_stereo_48k_downmixes_and_resamples():
    data = _wav_bytes(_tone(0.5, 48000, channels=2), rate=48000, channels=2)
    mono, dur = A.decode_wav(data)
    assert abs(dur - 0.5) < 0.01
    assert abs(mono.size - 8000) <= 160


def test_empty_upload_rejected():
    with pytest.raises(A.AudioError) as e:
        A.decode_wav(b"")
    assert e.value.code == "invalid_audio"


def test_non_wav_rejected():
    with pytest.raises(A.AudioError) as e:
        A.decode_wav(b"\x00\x01probablynotaudio" * 100)
    assert e.value.code == "unsupported_format"


def test_silence_detection():
    assert A.is_effectively_silent(np.zeros(16000, dtype=np.float32))
    assert not A.is_effectively_silent((np.sin(np.arange(16000) / 10) * 0.1).astype(np.float32))
