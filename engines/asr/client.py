# engines/asr/client.py
"""Legacy streaming ASR client (WS :8765 — Parakeet-Unified).

Unused by the current voice stack, which streams to the managed
``starlight-asr`` service (:8780, Granite CPU engine) via
``live_asr``/``asr_watchdog``. Kept only for the legacy Parakeet backend.
"""
import json
import logging

import websockets

log = logging.getLogger("starlight.asr")


class StreamingASR:
    def __init__(self, config, bus):
        self.url = config.get("asr", {}).get("url", "ws://127.0.0.1:8765/ws")
        self.bus = bus

    async def transcribe(self, audio_chunks) -> str:
        """Stream audio chunks to ASR, get final transcript."""
        async with websockets.connect(self.url) as ws:
            # Send audio chunks
            for chunk in audio_chunks:
                await ws.send(chunk)
            # Receive final transcript
            msg = await ws.recv()
            data = json.loads(msg)
            return data.get("text", "")
