#!/usr/bin/env python3
"""GPU Juggler: Coordinates ASR and TTS sharing a single 6GB GPU.

ASR (Nemotron ~1.5GB) and TTS (GPT-SoVITS ~2.2GB/voice) cannot coexist.
This juggler switches between them via HTTP admin endpoints.

TTS base stays in VRAM (~3.5GB). ASR adds ~1.5GB. Voices add ~2.2GB each.
Strategy: unload ASR before loading TTS voice, unload voice before reloading ASR.
"""

import logging
import json
import urllib.request

logger = logging.getLogger("moonlight.juggler")

ASR_BASE = "http://127.0.0.1:8765"
TTS_BASE = "http://127.0.0.1:9880"


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return json.loads(resp.read())
    except Exception as e:
        logger.warning(f"[JUGGLER] GET {url} failed: {e}")
        return None


def _post(url, payload):
    try:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())
    except Exception as e:
        logger.warning(f"[JUGGLER] POST {url} failed: {e}")
        return None


def asr_sleep():
    """Move ASR model to CPU to free VRAM."""
    r = _get(f"{ASR_BASE}/admin/unload")
    logger.info(f"[JUGGLER] ASR→CPU: {r}")
    return r


def asr_wake():
    """Move ASR model back to GPU."""
    r = _get(f"{ASR_BASE}/admin/load")
    logger.info(f"[JUGGLER] ASR→GPU: {r}")
    return r


def asr_state():
    """Get ASR server state."""
    return _get(f"{ASR_BASE}/admin/state")


def tts_preload(voice: str):
    r = _post(f"{TTS_BASE}/preload", {"voice": voice})
    logger.info(f"[JUGGLER] TTS preload {voice}: {r}")
    return r


def tts_unload(voice: str):
    r = _post(f"{TTS_BASE}/unload", {"voice": voice})
    logger.info(f"[JUGGLER] TTS unload {voice}: {r}")
    return r


def tts_synthesize(text: str, voice: str) -> bytes:
    """Send text to TTS, get WAV bytes back."""
    data = json.dumps({"text": text, "voice": voice}).encode()
    req = urllib.request.Request(f"{TTS_BASE}/synthesize", data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def tts_say(text: str, voice: str):
    """Send text to TTS /say — plays directly to speakers."""
    return _post(f"{TTS_BASE}/say", {"text": text, "voice": voice})


def tts_stop():
    """Stop TTS playback (barge-in)."""
    return _post(f"{TTS_BASE}/stop", {})
