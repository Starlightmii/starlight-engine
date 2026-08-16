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
import subprocess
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
        self.on_publish = None  # HOLO-DECK: avatar_state derivation hook (callable)

    def publish(self, event_type: str, payload=None):
        if payload is None:
            payload = {}
        ev = {"event": event_type, "ts": time.time(), **payload}
        self.history.append(ev)
        self.counters[event_type] = self.counters.get(event_type, 0) + 1
        # HOLO-DECK: drive avatar_state from EVERY published event
        if self.on_publish is not None:
            try:
                self.on_publish(ev)
            except Exception:
                pass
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
# wired after _avatar_apply_event is defined (see below holo additions)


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
            # Read any client input (e.g. synthetic turn requests).
            # HOLO-DECK FIX: aiohttp treats timeout=0 as "no timeout" (falsy),
            # which blocked the loop forever after the first event. Use a tiny
            # non-blocking poll instead — event delivery path unchanged.
            try:
                msg = await ws.receive(timeout=0.001)
            except asyncio.TimeoutError:
                continue
            if msg.type == web.WSMsgType.TEXT:
                try:
                    req = json.loads(msg.data)
                    if req.get("type") == "synthetic_wake":
                        await handle_synthetic_wake_payload(req, bus)
                    elif req.get("type") == "stop_tts":
                        # HOLO-DECK: UI stop button — same path as barge-in
                        try:
                            async with aiohttp.ClientSession(
                                timeout=aiohttp.ClientTimeout(total=2)) as s:
                                await s.post(f"{TTS_QUALITY_URL}/stop")
                            bus.publish("UserInterrupted", {"src": "ui_stop"})
                        except Exception:
                            pass
                    elif req.get("type") == "force_persona":
                        # HOLO-DECK: persona swap without a full turn
                        p = req.get("persona", "moonlight")
                        if p in PERSONAS:
                            bus.publish("WakeDetected", {"persona": p,
                                          "confidence": 1.0, "src": "ui_force"})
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


# ── HOLO-DECK ADDITIONS (additive only — §2.3) ──────────────────────────────
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MASTER_YAML = os.path.join(REPO_ROOT, "config", "master.yaml")

# avatar_state derivation state (driven by bus events, read at 10Hz)
_avatar = {
    "persona": "moonlight",
    "mode": "idle",          # idle | listening | thinking | talking
    "emotion": {"energy": 0.3, "warmth": 0.6, "humor": 0.2,
                "confidence": 0.5, "curiosity": 0.4, "seriousness": 0.3},
    "mouth": 0.0,
    "blink": False,
}
_avatar_mode_ts = time.time()
_last_audio_level = 0.0
_audio_capture_thread_started = False


def _avatar_apply_event(ev):
    """Update avatar_state from a bus event (called inline on publish)."""
    global _avatar_mode_ts
    name = ev.get("event", "")
    data = {k: v for k, v in ev.items() if k not in ("event", "ts")}
    a = _avatar
    if name == "WakeDetected":
        a["persona"] = data.get("persona", a["persona"])
        a["mode"] = "listening"; _avatar_mode_ts = time.time()
        a["emotion"]["energy"] = 0.7; a["emotion"]["curiosity"] = 0.7
    elif name == "SpeechDetected":
        a["mode"] = "listening"; _avatar_mode_ts = time.time()
    elif name in ("CommandReady", "ASRPartial", "ASRCompleted"):
        a["mode"] = "listening"; _avatar_mode_ts = time.time()
    elif name in ("LLMStarted", "LLMToken"):
        a["mode"] = "thinking"; _avatar_mode_ts = time.time()
        a["emotion"]["seriousness"] = 0.6
    elif name in ("TTSStarted", "TTSSentencePlayed"):
        a["mode"] = "talking"; _avatar_mode_ts = time.time()
        a["emotion"]["warmth"] = 0.8
    elif name in ("TTSFinished", "TurnComplete", "LLMFinished"):
        a["mode"] = "idle"; _avatar_mode_ts = time.time()
        a["emotion"]["energy"] = 0.3
    elif name == "UserInterrupted":
        a["mode"] = "listening"; _avatar_mode_ts = time.time()
        a["emotion"]["energy"] = 0.9
    elif name == "SpeakerVerified":
        a["emotion"]["confidence"] = min(1.0, float(data.get("score", 0.5)) + 0.3)
    elif name == "SpeakerRejected":
        a["emotion"]["confidence"] = 0.2; a["emotion"]["seriousness"] = 0.8


# Wire avatar derivation into the bus so synthetic turns + bridge + any future
# publisher all drive avatar_state consistently.
bus.on_publish = _avatar_apply_event


async def audio_level_emitter():
    """(a) Emit audio_level {level:0-1} at ~20Hz while TTS plays.
    Reuses playback RMS: captures the PipeWire monitor device in a thread."""
    global _last_audio_level
    import numpy as np

    def _capture_loop():
        global _last_audio_level
        try:
            import sounddevice as sd
        except Exception as e:
            log.warning(f"audio_level_emitter: sounddevice unavailable: {e}")
            return
        sr = 44100
        chunk = int(sr * 0.05)  # 50ms → 20Hz
        dev = None
        try:
            devs = sd.query_devices()
            for i, d in enumerate(devs):
                if d["max_input_channels"] > 0 and "pipewire" in d["name"].lower():
                    dev = i
                    break
        except Exception:
            pass
        log.info(f"audio_level_emitter: monitor device={dev}")
        while True:
            try:
                rec = sd.rec(chunk, samplerate=sr, channels=1, device=dev, dtype="float32")
                sd.wait()
                rms = float(np.sqrt(np.mean(np.square(rec))))
                # scale: RMS 0.3 ≈ full voice → clamp to 1.0
                _last_audio_level = max(0.0, min(1.0, rms / 0.3))
            except Exception:
                time.sleep(1.0)

    import threading
    # supervisor may restart this coroutine — never spawn a second capture thread
    global _audio_capture_thread_started
    if not _audio_capture_thread_started:
        _audio_capture_thread_started = True
        threading.Thread(target=_capture_loop, daemon=True, name="audio-level").start()
    playing = False
    check_every = 0  # re-check playing state at 4Hz, publish at 20Hz
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=0.5)) as s:
        while True:
            check_every -= 1
            if check_every <= 0:
                check_every = 5  # 5 * 50ms = 250ms
                try:
                    async with s.get("http://127.0.0.1:8760/tts/playing") as r:
                        playing = bool((await r.json()).get("tts_playing"))
                except Exception:
                    playing = False
            if playing:
                bus.publish("audio_level", {"level": round(_last_audio_level, 3)})
            await asyncio.sleep(0.05)


async def avatar_state_emitter():
    """(b) Emit avatar_state at ~10Hz."""
    import random
    blink_until = 0.0
    next_blink = time.time() + random.uniform(2, 5)
    while True:
        now = time.time()
        # auto-decay to idle if no events for 8s
        if now - _avatar_mode_ts > 8 and _avatar["mode"] != "idle":
            _avatar["mode"] = "idle"
        # blink scheduling
        if now >= next_blink:
            blink_until = now + 0.15
            next_blink = now + random.uniform(2.5, 6)
        _avatar["blink"] = now < blink_until
        # mouth follows audio_level while talking, else 0
        _avatar["mouth"] = round(_last_audio_level, 2) if _avatar["mode"] == "talking" else 0.0
        bus.publish("avatar_state", {**_avatar, "emotion": dict(_avatar["emotion"])})
        await asyncio.sleep(0.1)


async def voice_loop_bridge():
    """Bridge REAL voice-loop events (:8760 /events) into the :8771 bus so the
    UI sees the live pipeline. Polls 2Hz, forwards only new events. Additive."""
    seen_ts = time.time()
    while True:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as s:
                async with s.get("http://127.0.0.1:8760/events") as r:
                    data = await r.json()
            for ev in data.get("events", []):
                ts = ev.get("timestamp", 0)
                if ts <= seen_ts:
                    continue
                seen_ts = max(seen_ts, ts)
                name = ev.get("event", "")
                payload = dict(ev.get("data", {}))
                payload["src"] = "voice_loop"
                bus.publish(name, payload)
                _avatar_apply_event({"event": name, **payload})
        except Exception:
            pass
        await asyncio.sleep(0.5)


async def handle_get_toggles(request):
    """(c) GET /toggles — current master.yaml toggles."""
    try:
        import yaml
        with open(MASTER_YAML) as f:
            cfg = yaml.safe_load(f) or {}
        return web.json_response({"toggles": cfg.get("toggles", {}),
                                  "providers": cfg.get("providers", {})})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


async def handle_post_toggles(request):
    """(c) POST /toggles {key, value} — hot toggle in master.yaml.
    Plain keys write toggles.*; dotted 'providers.llm' switches LLM mode."""
    try:
        data = await request.json()
        key, value = data.get("key"), data.get("value")
        if not key:
            return web.json_response({"error": "key required"}, status=400)
        import yaml
        with open(MASTER_YAML) as f:
            cfg = yaml.safe_load(f) or {}
        if key.startswith("providers."):
            sub = key.split(".", 1)[1]
            if sub not in ("llm",):
                return web.json_response({"error": f"providers.{sub} not writable"}, status=400)
            cfg.setdefault("providers", {})[sub] = value
        else:
            cfg.setdefault("toggles", {})[key] = value
        with open(MASTER_YAML, "w") as f:
            yaml.safe_dump(cfg, f, default_flow_style=False, sort_keys=False)
        bus.publish("ToggleChanged", {"key": key, "value": value})
        return web.json_response({"ok": True, "key": key, "value": value})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


async def handle_resources(request):
    """/resources — GPU util/VRAM/temp + per-engine VRAM (1Hz poll target)."""
    out = {"gpu": {"util": None, "temp": None, "vram_used_mb": None,
                   "vram_total_mb": None, "vram_budget_mb": 5500},
           "engines": {}, "ts": time.time()}
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2)
        if p.returncode == 0:
            util, temp, mu, mt = [x.strip() for x in p.stdout.strip().split(",")]
            out["gpu"] = {"util": int(util), "temp": int(temp),
                          "vram_used_mb": int(mu), "vram_total_mb": int(mt),
                          "vram_budget_mb": 5500}
    except Exception:
        pass
    # per-engine VRAM from their own /health endpoints
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1.5)) as s:
        for name, url in (("tts", "http://127.0.0.1:9880/health"),
                          ("asr", "http://127.0.0.1:8766/health")):
            try:
                async with s.get(url) as r:
                    d = await r.json()
                    out["engines"][name] = {"vram_mb": d.get("vram_mb"),
                                            "status": d.get("status", "ok")}
            except Exception:
                out["engines"][name] = {"vram_mb": None, "status": "down"}
    out["engines"]["llm"] = {"vram_mb": None, "status": "unknown"}
    out["engines"]["rvc"] = {"vram_mb": None, "status": "off"}
    return web.json_response(out)


async def handle_timeline(request):
    """/timeline — proxy to voice loop's real timeline (2s poll target)."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as s:
            async with s.get("http://127.0.0.1:8760/timeline") as r:
                data = await r.json()
        events = data.get("timeline", [])
        # compute per-turn latency stats from VoiceLoopComplete events
        latencies = [e["data"].get("latency", 0) * 1000
                     for e in events
                     if e.get("event") == "VoiceLoopComplete" and e.get("data", {}).get("latency")]
        latencies = sorted(l for l in latencies if l > 0)
        stats = {}
        if latencies:
            stats = {"last_ms": round(latencies[-1]),
                     "p95_ms": round(latencies[int(len(latencies) * 0.95) - 1] if len(latencies) > 1 else latencies[-1]),
                     "count": len(latencies)}
        return web.json_response({"timeline": events[-50:], "latency": stats,
                                  "count": len(events)})
    except Exception as e:
        return web.json_response({"timeline": [], "latency": {}, "error": str(e)})


async def handle_capabilities(request):
    """/capabilities — static engine capability manifest (30s poll target)."""
    return web.json_response({
        "service": "starlight-engine", "version": "0.4",
        "personas": {k: {"name": v["name"], "wake_phrase": v["wake_phrase"],
                         "color": v["color"], "voice_id": v["voice_id"]}
                     for k, v in PERSONAS.items()},
        "endpoints": {"ws": f"ws://127.0.0.1:{ENGINE_PORT}/ws",
                      "sse": f"http://127.0.0.1:{ENGINE_PORT}/events",
                      "health": "/health", "resources": "/resources",
                      "debug_wake": "/debug/wake", "timeline": "/timeline",
                      "toggles": "/toggles", "memory_search": "/memory/search"},
        "events": ["WakeDetected", "SpeechDetected", "CommandReady", "ASRPartial",
                   "ASRCompleted", "SpeakerVerified", "SpeakerRejected", "LLMStarted",
                   "LLMToken", "LLMFinished", "AckPlaying", "TTSStarted",
                   "TTSSentencePlayed", "TTSFinished", "UserInterrupted",
                   "ResourceModeChanged", "EngineLoaded", "ASRTimeout",
                   "audio_level", "avatar_state", "ToggleChanged", "TurnComplete"],
        "ports": {"engine": ENGINE_PORT, "voice_loop": 8760, "asr": 8765,
                  "tts_quality": 9880, "tts_fast": 9881, "llm_router": 20128,
                  "local_llm": 8081},
    })


async def handle_memory_search(request):
    """/memory/search?q=... — read-only vault catalog search (on demand)."""
    q = request.query.get("q", "").strip()
    if not q:
        return web.json_response({"error": "q required"}, status=400)
    vault = os.path.expanduser("~/Documents/Starlight Memories")
    tool = os.path.join(vault, "scripts", "wiki_tool.py")
    if not os.path.exists(tool):
        return web.json_response({"error": "vault tool missing"}, status=500)
    try:
        p = await asyncio.get_event_loop().run_in_executor(
            None, lambda: subprocess.run(
                ["python3", tool, "search-catalog", "--query", q],
                capture_output=True, text=True, timeout=30, cwd=vault))
        return web.json_response({"query": q, "results": (p.stdout or p.stderr).strip()[:8000]})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


# ── App setup ────────────────────────────────────────────────────────────────
@web.middleware
async def cors_middleware(request, handler):
    """HOLO-DECK ADDITION (d): CORS for 127.0.0.1 origins ONLY. No token needed
    for localhost; non-localhost origins get nothing (auth behavior unchanged)."""
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as e:
            resp = e
    origin = request.headers.get("Origin", "")
    host = origin.split("//")[-1].split(":")[0] if "//" in origin else ""
    if host in ("127.0.0.1", "localhost"):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Max-Age"] = "3600"
    return resp


@asynccontextmanager
async def holo_lifespan(app):
    """HOLO-DECK additive background emitters (§2.3 a/b) + voice-loop bridge.
    Separate ctx so the original (unregistered) lifespan stays untouched.

    Self-healing: each emitter runs under a supervisor that restarts it on
    crash (the original create_task() let a single exception kill the emitter
    silently — observed: avatar_state/audio_level stopped after ~9h uptime).
    """
    async def _supervised(name, coro_fn):
        while True:
            try:
                await coro_fn()
                log.warning(f"holo emitter {name} exited cleanly — restarting")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error(f"holo emitter {name} crashed ({type(e).__name__}: {e}) — restarting in 2s")
            await asyncio.sleep(2)

    tasks = [
        asyncio.create_task(_supervised("audio_level", audio_level_emitter)),
        asyncio.create_task(_supervised("avatar_state", avatar_state_emitter)),
        asyncio.create_task(_supervised("voice_bridge", voice_loop_bridge)),
    ]
    log.info("HOLO-DECK emitters started (audio_level 20Hz, avatar_state 10Hz, voice bridge 2Hz) [supervised]")
    yield
    for t in tasks:
        t.cancel()


def build_app():
    app = web.Application(middlewares=[cors_middleware])
    app.cleanup_ctx.append(holo_lifespan)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/status", handle_status)
    app.router.add_get("/metrics", handle_metrics)
    app.router.add_get("/debug/wake", handle_debug_wake)
    app.router.add_post("/debug/wake", handle_post_wake_rms)
    app.router.add_post("/turn", handle_synthetic_wake)
    app.router.add_get("/ws", handle_ws)
    app.router.add_get("/events", handle_sse)
    app.router.add_post("/v1/chat/completions", handle_llm_chat)
    # HOLO-DECK additions (c + UI data endpoints)
    app.router.add_get("/toggles", handle_get_toggles)
    app.router.add_post("/toggles", handle_post_toggles)
    app.router.add_get("/resources", handle_resources)
    app.router.add_get("/timeline", handle_timeline)
    app.router.add_get("/capabilities", handle_capabilities)
    app.router.add_get("/memory/search", handle_memory_search)

    async def _options_noop(request):
        return web.Response(status=204)
    app.router.add_options("/toggles", _options_noop)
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
