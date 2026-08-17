#!/usr/bin/env python3
"""
Kokoro Fast TTS Wrapper — :9881 (lightweight HTTP, 0 VRAM)
=========================================================
Fast TTS endpoint for the Starlight pipeline. Designed to serve Kokoro-82M
ONNX models when available; falls back to quality mode if not.

Endpoints:
  POST /synth   {"text": "...", "voice": "af_sky|af_heart"}  → raw PCM (24kHz mono)
  GET  /health  → JSON status
  GET  /voices  → list of available voices

Voice mapping per pipeline doc:
  moonlight/qiqi → af_sky (soft female)
  zero_two/mi    → af_heart (warmer female)

Run: python3 /home/starlight/Projects/starlight/engines/tts/kokoro_fast.py
"""
import asyncio
import json
import os
import time
import logging
from aiohttp import web
import aiohttp

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [kokoro] %(levelname)s: %(message)s")
log = logging.getLogger("starlight.kokoro")

PORT = 9881
VOICES = {
    "af_sky":   {"name": "Soft female",   "persona": "moonlight", "color": "#C4B5FD", "quality_voice": "qiqi"},
    "af_heart": {"name": "Warmer female", "persona": "zero_two",  "color": "#F472B6", "quality_voice": "mi"},
}

BOOT_TIME = time.time()
KOKORO_AVAILABLE = False
TTS_QUALITY_FALLBACK = os.environ.get("TTS_QUALITY_URL", "http://127.0.0.1:9880")


def try_load_kokoro():
    """Try to load Kokoro ONNX model. Returns True on success."""
    global KOKORO_AVAILABLE
    try:
        # Search for Kokoro model in common locations
        candidates = [
            "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/lib/python3.11/site-packages/kokoro_onnx/models",
            "/home/starlight/.hermes/kokoro-env/models",
            "/run/media/starlight/Data Storage/Models/kokoro",
            os.path.expanduser("~/.local/share/kokoro"),
        ]
        model_path = None
        for d in candidates:
            if os.path.exists(d):
                files = os.listdir(d)
                onnx = [f for f in files if f.endswith(".onnx") and "kokoro" in f.lower()]
                if onnx:
                    model_path = os.path.join(d, onnx[0])
                    break
        if model_path is None:
            log.warning("Kokoro model not found — will use quality fallback")
            return False
        from kokoro_onnx import Kokoro
        global _kokoro
        _kokoro = Kokoro(model_path)
        KOKORO_AVAILABLE = True
        log.info(f"Kokoro loaded from {model_path}")
        return True
    except Exception as e:
        log.warning(f"Kokoro load failed: {e} — using quality fallback")
        return False


_kokoro = None


async def handle_health(request):
    return web.json_response({
        "status": "ok",
        "service": "kokoro-fast-tts",
        "kokoro_available": KOKORO_AVAILABLE,
        "voices": list(VOICES.keys()),
        "uptime_s": round(time.time() - BOOT_TIME, 1),
        "port": PORT,
    })


async def handle_voices(request):
    return web.json_response(VOICES)


async def handle_synth(request):
    """POST /synth {text, voice, speed?} → raw PCM bytes (24kHz mono int16)."""
    try:
        data = await request.json()
        text = data.get("text", "").strip()
        voice = data.get("voice", "af_sky")
        speed = float(data.get("speed", 1.0))

        if not text:
            return web.json_response({"error": "empty text"}, status=400)
        if voice not in VOICES:
            return web.json_response({"error": f"unknown voice: {voice}",
                                      "available": list(VOICES.keys())},
                                     status=400)

        t0 = time.monotonic()
        if KOKORO_AVAILABLE and _kokoro is not None:
            # Local Kokoro ONNX (CPU, ~700-1300ms per sentence)
            samples, sample_rate = _kokoro.create(text, voice=voice, speed=speed)
            import numpy as np
            pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("int16").tobytes()
            elapsed = time.monotonic() - t0
            log.info(f"Kokoro '{voice}' synth {len(text)} chars in {elapsed*1000:.0f}ms")
            return web.Response(body=pcm, content_type="audio/pcm")
        else:
            # Fallback to moonlight-tts :9880 (quality mode)
            quality_voice = VOICES[voice].get("quality_voice", voice)
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                payload = {"text": text, "voice": quality_voice,
                           "format": "wav", "speed": speed}
                async with session.post(f"{TTS_QUALITY_FALLBACK}/synthesize", json=payload) as resp:
                    if resp.status != 200:
                        err = await resp.text()
                        return web.json_response(
                            {"error": "tts fallback failed", "detail": err[:200]},
                            status=resp.status)
                    audio = await resp.read()
                    elapsed = time.monotonic() - t0
                    log.info(f"Fallback '{voice}' synth {len(text)} chars in {elapsed*1000:.0f}ms")
                    return web.Response(body=audio, content_type="audio/wav")
    except Exception as e:
        log.exception("synth failed")
        return web.json_response({"error": str(e)}, status=500)


def build_app():
    app = web.Application()
    app.router.add_get("/health", handle_health)
    app.router.add_get("/voices", handle_voices)
    app.router.add_post("/synth", handle_synth)
    return app


def main():
    # Try loading Kokoro at startup; non-fatal if missing
    try_load_kokoro()
    app = build_app()
    web.run_app(app, host="0.0.0.0", port=PORT, print=lambda *a, **k: None)


if __name__ == "__main__":
    main()
