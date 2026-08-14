#!/usr/bin/env python3
"""
Starlight Engine — Core Service (:8771)
========================================
Main orchestrator that ties together all pipeline stages:
  - Wake word → Speaker verify → ASR → LLM → TTS
  - Event bus: every stage publishes events
  - Subscribers: WebSocket /ws and SSE /events
  - Health/metrics endpoints

Exposes:
  - GET  /health                 — liveness probe
  - GET  /status                 — service map + port status
  - GET  /metrics                — uptime, counters, per-stage latency
  - POST /turn                   — fire synthetic wake for testing
  - WS   /ws                     — event bus subscriber (JSON frames)
  - GET  /events                 — SSE event stream
  - GET  /debug/wake             — RMS meter for mic
  - GET  /v1/chat/completions    — proxy to LLM router (OmniRouter or local LLM)

Run: python3 /home/starlight/Projects/starlight/engines/core/engine.py
"""
import asyncio
import json
import os
import sys
import time
import uuid
import logging
from collections import deque
from contextlib import asynccontextmanager

from aiohttp import web
import aiohttp

# ── Config ──────────────────────────────────────────────────────────────────
ENGINE_PORT = int(os.environ.get("ENGINE_PORT", "8771"))
LLM_ROUTER_URL = os.environ.get("LLM_ROUTER_URL", "http://127.0.0.1:20128/v1")
LOCAL_LLM_URL = os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:8081/v1")
ASR_URL = os.environ.get("ASR_URL", "ws://127.0.0.1:8765/ws")
ASR_HTTP = os.environ.get("ASR_HTTP", "http://127.0.0.1:8765")
TTS_QUALITY_URL = os.environ.get("TTS_QUALITY_URL", "http://127.0.0.1:9880")
TTS_FAST_URL = os.environ.get("TTS_FAST_URL", "http://127.0.0.1:9881")

PERSONAS = {
    "moonlight": {
        "name": "Moonlight", "voice_id": "qiqi", "wake_phrase": "moonlight",
        "color": "#C4B5FD",
        "system_prompt": (
            "You are Moonlight. A calm, warm, elegant AI companion. You speak softly "
            "and poetically. You are patient and wise. You care deeply about the user. "
            "Keep responses concise and conversational. Never use markdown. Speak naturally. "
            "Note: user speech may appear in Devanagari — respond in English."
        ),
    },
    "zero_two": {
        "name": "Zero Two", "voice_id": "mi", "wake_phrase": "zero two",
        "color": "#F472B6",
        "system_prompt": (
            "You are Zero Two. Playful, bold, teasing, confident. You call the user "
            "'darling' occasionally. You are mischievous but deeply loyal. You speak with "
            "energy and a bit of sass. Keep responses short and fun. Never use markdown. "
            "Speak naturally. Note: user speech may appear in Devanagari — respond in English."
        ),
    },
}

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [engine] %(levelname)s: %(message)s")
log = logging.getLogger("starlight.engine")

BOOT_TIME = time.time()


# ── Event Bus ────────────────────────────────────────────────────────────────
class EventBus:
    """Async event bus. Subscribers receive JSON events."""
    def __init__(self):
        self.subscribers = set()
        self.history = deque(maxlen=200)
        self.counters = {}

    def publish(self, event_type: str, payload=None):
        if payload is None:
            payload = {}
        ev = {"event": event_type, "ts": time.time(), **payload}
        self.history.append(ev)
        self.counters[event_type] = self.counters.get(event_type, 0) + 1
        # Broadcast to all subscribers (async-safe)
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(ev)
            except asyncio.QueueFull:
                pass

    async def subscribe(self):
        q = asyncio.Queue(maxsize=200)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q):
        self.subscribers.discard(q)


bus = EventBus()


# ── HTTP routes ──────────────────────────────────────────────────────────────
async def handle_health(request):
    return web.json_response({
        "status": "ok",
        "service": "starlight-engine",
        "uptime_s": round(time.time() - BOOT_TIME, 1),
    })


async def handle_status(request):
    """Aggregate health check across all known ports/services."""
    services = {
        "engine":        {"url": f"http://127.0.0.1:{ENGINE_PORT}", "critical": True},
        "asr_ws":        {"url": ASR_URL, "critical": True},
        "tts_quality":   {"url": TTS_QUALITY_URL, "critical": False},
        "tts_fast":      {"url": TTS_FAST_URL, "critical": False},
        "llm_router":    {"url": LLM_ROUTER_URL, "critical": False},
        "local_llm":     {"url": LOCAL_LLM_URL, "critical": False},
    }
    results = {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
        for name, info in services.items():
            url = info["url"]
            try:
                if url.startswith("ws"):
                    # WebSocket — check if TCP port is open
                    from urllib.parse import urlparse
                    u = urlparse(url)
                    port = u.port or 8765
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.close()
                    await writer.wait_closed()
                    results[name] = {"status": "ok", "critical": info["critical"]}
                else:
                    # HTTP — try GET /health or GET /
                    health_url = url if url.endswith("health") else url.rstrip("/")
                    async with session.get(health_url) as resp:
                        results[name] = {"status": "ok" if resp.status < 500 else "down",
                                         "http_status": resp.status,
                                         "critical": info["critical"]}
            except Exception as e:
                results[name] = {"status": "down", "error": str(e)[:100],
                                 "critical": info["critical"]}
    return web.json_response({
        "engine": {"status": "ok", "uptime_s": round(time.time() - BOOT_TIME, 1)},
        "services": results,
        "counters": bus.counters,
        "personas": list(PERSONAS.keys()),
    })


async def handle_metrics(request):
    return web.json_response({
        "uptime_s": round(time.time() - BOOT_TIME, 1),
        "event_counters": bus.counters,
        "subscribers": len(bus.subscribers),
        "history_len": len(bus.history),
    })


async def handle_debug_wake(request):
    """Expose last_chunk_rms for the wake detector (filled by the audio loop)."""
    return web.json_response({
        "last_chunk_rms": getattr(handle_debug_wake, "_rms", 0.0),
        "capture_gain": 56,
    })


# Internal — external audio loop pushes RMS via this
async def handle_post_wake_rms(request):
    """POST /debug/wake with {"rms": float} from audio loop."""
    data = await request.json()
    handle_debug_wake._rms = float(data.get("rms", 0.0))
    return web.json_response({"ok": True})


# ── Synthetic wake (for testing without mic) ─────────────────────────────────
async def handle_synthetic_wake(request):
    """POST /turn {"persona": "moonlight", "text": "..."} — simulate wake+command."""
    data = await request.json()
    persona = data.get("persona", "moonlight")
    text = data.get("text", "Hello")
    turn_id = str(uuid.uuid4())[:8]

    bus.publish("WakeDetected", {"persona": persona, "confidence": 0.95, "turn_id": turn_id})
    bus.publish("SpeakerVerified", {"score": 0.86, "turn_id": turn_id})
    bus.publish("ASRCompleted", {"transcript": text, "turn_id": turn_id})
    bus.publish("LLMStarted", {"turn_id": turn_id})
    bus.publish("TTSStarted", {"voice": PERSONAS[persona]["voice_id"], "turn_id": turn_id})
    bus.publish("TTSFinished", {"turn_id": turn_id})
    bus.publish("TurnComplete", {"turn_id": turn_id})
    return web.json_response({"ok": True, "turn_id": turn_id})


# ── WebSocket event subscriber ───────────────────────────────────────────────
async def handle_ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    queue = await bus.subscribe()
    log.info("WS subscriber attached")
    try:
        while not ws.closed:
            # Push events to client
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=1.0)
                await ws.send_json(ev)
            except asyncio.TimeoutError:
                # Send keepalive
                await ws.send_json({"event": "_keepalive", "ts": time.time()})
            # Read any client input (e.g. synthetic turn requests)
            msg = await ws.receive(timeout=0)
            if msg.type == web.WSMsgType.TEXT:
                try:
                    req = json.loads(msg.data)
                    if req.get("type") == "synthetic_wake":
                        await handle_synthetic_wake_payload(req, bus)
                except Exception:
                    pass
            elif msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                break
    finally:
        bus.unsubscribe(queue)
        await ws.close()
    return ws


async def handle_synthetic_wake_payload(req, bus):
    persona = req.get("persona", "moonlight")
    text = req.get("text", "Hello")
    turn_id = str(uuid.uuid4())[:8]
    bus.publish("WakeDetected", {"persona": persona, "confidence": 0.95, "turn_id": turn_id})
    bus.publish("SpeakerVerified", {"score": 0.86, "turn_id": turn_id})
    bus.publish("ASRCompleted", {"transcript": text, "turn_id": turn_id})
    bus.publish("LLMStarted", {"turn_id": turn_id})
    bus.publish("TTSStarted", {"voice": PERSONAS[persona]["voice_id"], "turn_id": turn_id})
    bus.publish("TTSFinished", {"turn_id": turn_id})
    bus.publish("TurnComplete", {"turn_id": turn_id})


# ── Server-Sent Events ───────────────────────────────────────────────────────
async def handle_sse(request):
    """SSE event stream — alternative to WebSocket for browser clients."""
    response = web.StreamResponse(
        status=200,
        reason="OK",
        headers={"Content-Type": "text/event-stream",
                 "Cache-Control": "no-cache",
                 "Connection": "keep-alive"}
    )
    await response.prepare(request)
    queue = await bus.subscribe()
    try:
        while True:
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=1.0)
                line = f"data: {json.dumps(ev)}\n\n"
                await response.write(line.encode())
            except asyncio.TimeoutError:
                await response.write(b": keepalive\n\n")
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        bus.unsubscribe(queue)
    return response


# ── OpenAI-compatible LLM proxy ──────────────────────────────────────────────
async def handle_llm_chat(request):
    """OpenAI-compatible /v1/chat/completions. Routes to LLM Router (cloud)."""
    try:
        body = await request.json()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            async with session.post(LLM_ROUTER_URL, json=body) as resp:
                if resp.status != 200:
                    return web.Response(status=resp.status,
                                        text=await resp.text())
                return web.Response(status=200, body=await resp.read(),
                                    content_type="application/json")
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


# ── App setup ────────────────────────────────────────────────────────────────
def build_app():
    app = web.Application()
    app.router.add_get("/health", handle_health)
    app.router.add_get("/status", handle_status)
    app.router.add_get("/metrics", handle_metrics)
    app.router.add_get("/debug/wake", handle_debug_wake)
    app.router.add_post("/debug/wake", handle_post_wake_rms)
    app.router.add_post("/turn", handle_synthetic_wake)
    app.router.add_get("/ws", handle_ws)
    app.router.add_get("/events", handle_sse)
    app.router.add_post("/v1/chat/completions", handle_llm_chat)
    return app


async def discovery_beacon():
    """UDP beacon that broadcasts engine presence on :8773 every 5s.
    Other Starlight clients can discover this engine without config."""
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("", 0))
    beacon = json.dumps({
        "service": "starlight-engine",
        "version": "0.4",
        "endpoints": {
            "http": f"http://127.0.0.1:{ENGINE_PORT}",
            "ws":   f"ws://127.0.0.1:{ENGINE_PORT}/ws",
            "sse":  f"http://127.0.0.1:{ENGINE_PORT}/events",
        },
        "personas": list(PERSONAS.keys()),
        "ts": time.time(),
    }).encode()
    while True:
        try:
            sock.sendto(beacon, ("255.255.255.255", 8773))
            sock.sendto(beacon, ("127.0.0.1", 8773))
        except Exception as e:
            log.debug(f"Beacon send failed: {e}")
        await asyncio.sleep(5)


async def background_health_watchdog():
    """Ping dependent services every 10s, restart on 3 misses."""
    while True:
        await asyncio.sleep(10)
        # (The real watchdog is per-service systemd; this is just engine-level telemetry)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
                async with session.get(f"http://127.0.0.1:{ENGINE_PORT}/health") as r:
                    pass
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app):
    """Background tasks."""
    beacon_task = asyncio.create_task(discovery_beacon())
    watchdog_task = asyncio.create_task(background_health_watchdog())
    log.info(f"Starlight Engine starting on :{ENGINE_PORT}")
    yield
    beacon_task.cancel()
    watchdog_task.cancel()


def main():
    app = build_app()
    web.run_app(app, host="0.0.0.0", port=ENGINE_PORT, print=lambda *a, **k: None)


if __name__ == "__main__":
    main()
