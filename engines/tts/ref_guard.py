"""Reload trigger for a GPT-SoVITS voice engine (used by engines/tts/server.py).

Only a populated-but-zero-length reference clip is corrupt. An empty
prompt_cache (fresh engine, before its first inference) is NOT corrupt: treating
it as corrupt made every request drop and reload the voice in a ~7 s loop, which
is what pushed the TTS process to ~2.97 GB of VRAM.
"""
from __future__ import annotations

from typing import Any

MIN_REF_SAMPLES = 1600  # 100 ms at 16 kHz; shorter than this is not a reference clip

def ref_sample_count(audio: Any) -> int:
    """Number of samples in a reference clip.

    torchaudio.load returns a (channels, samples) tensor, so
    len(audio) is the channel count (1 for mono) -- not the
    duration. Reading the last axis measures the real length,
    so a healthy (1, N) clip is not mistaken for a corrupt one."""
    if audio is None:
        return 0
    shape = getattr(audio, "shape", None)
    if shape is not None and len(shape) > 0:
        try:
            return int(shape[-1])
        except Exception:
            pass
    try:
        return int(len(audio))
    except Exception:
        return 0

def prompt_cache_of(engine: Any) -> Any:
    """Resolve the GPT-SoVITS prompt cache.

    The cache lives on engine._pipeline for the real QiqiTTS
    engine (the wrapper has no prompt_cache of its own, so
    getattr(engine, "prompt_cache") returned None and the diag
    always reported a healthy engine as ref_audio_ok:false).
    Fall back to a direct engine.prompt_cache for mocks and
    older wrappers that keep the cache on the engine itself."""
    pipeline = getattr(engine, "_pipeline", None)
    cache = getattr(pipeline, "prompt_cache", None)
    if isinstance(cache, dict):
        return cache
    return getattr(engine, "prompt_cache", None)

def ref_audio_corrupt(engine: Any) -> bool:
    try:
        cache = prompt_cache_of(engine)
        specs = cache.get("refer_spec") if isinstance(cache, dict) else None
        if not specs:
            return False
        return any(audio is not None and ref_sample_count(audio) < MIN_REF_SAMPLES
                   for _spec, audio in specs)
    except Exception:
        return False
