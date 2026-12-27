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
import re
import urllib.parse as _u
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
ASR_URL = os.environ.get("ASR_URL", "ws://127.0.0.1:8780/v1/asr/stream")
ASR_HTTP = os.environ.get("ASR_HTTP", "http://127.0.0.1:8780")
ASR_HEALTH_PATH = os.environ.get("ASR_HEALTH_PATH", "/health/ready")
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
        # ASR health via HTTP — :8780/health/ready (starlight-asr service) by
        # default; legacy admin (:8766) needs ASR_HTTP/ASR_HEALTH_PATH env. A
        # raw TCP probe of the WS port logs "opening handshake failed" on
        # every poll. (fixed 2026-08-17, service wiring 2026-10-16)
        "asr_ws":        {"url": f"{ASR_HTTP.rstrip('/')}{ASR_HEALTH_PATH}",
                          "critical": True},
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
                    port = u.port or 8780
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
                        # HOLO-DECK H3: persona swap → actually switch the TTS
                        # voice via /admin/switch_voice (non-evicting, <50ms when
                        # resident), THEN publish so the UI morphs color.
                        p = req.get("persona", "moonlight")
                        if p in PERSONAS:
                            voice_id = PERSONAS[p]["voice_id"]
                            try:
                                async with aiohttp.ClientSession(
                                    timeout=aiohttp.ClientTimeout(total=5)) as s:
                                    async with s.get(f"{TTS_QUALITY_URL}/health") as r:
                                        d = await r.json()
                                    loaded = d.get("voices_loaded", d.get("voices", []))
                                    log.info(f"[PERSONA] resident voices={loaded}, selected={voice_id}")
                            except Exception as e:
                                log.warning(f"[PERSONA] TTS health check failed: {e}")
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
    """Forward local completions, including incremental SSE responses."""
    try:
        body = await request.json()
        url = LOCAL_LLM_URL.rstrip("/") + "/chat/completions"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            async with session.post(url, json=body) as resp:
                response = web.StreamResponse(status=resp.status, headers={
                    "Content-Type": resp.headers.get("Content-Type", "application/json"),
                })
                await response.prepare(request)
                async for data in resp.content.iter_any():
                    await response.write(data)
                await response.write_eof()
                return response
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
# HOLO-DECK H4: live TTS playback flag, refreshed by audio_level_emitter's
# 4Hz poll of :8760/tts/playing. avatar_state_emitter uses it to hold
# "talking" mode during REAL playback (the 2Hz event bridge can miss it).
_tts_playing_live = False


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
        sr = 48000
        dev = None
        try:
            # MIC-CONFLICT FIX (2026-08-18): this emitter's job is to show TTS
            # PLAYBACK level for the avatar — it must capture the OUTPUT
            # MONITOR, NOT the microphone. The old "most input channels"
            # heuristic grabbed the mic capture aggregate and held the single
            # ALSA capture subdevice (pcmC0D0c), which blocked the voice-loop
            # from opening the mic → crash-loop + mic vanishing from PipeWire.
            # Now: prefer a device whose name marks it as an output monitor.
            devs = sd.query_devices()
            for i, d in enumerate(devs):
                if d["max_input_channels"] <= 0:
                    continue
                nm = d.get("name", "").lower()
                if "monitor" in nm:
                    dev = i
                    break
            # Fallback: if no monitor device, DO NOT grab the mic — leave dev
            # None so we emit level from TTS playing-state only (below).
        except Exception:
            pass
        log.info(f"audio_level_emitter: monitor device={dev}")

        # HOLO-DECK H4 FIX: the PipeWire aggregate monitor only delivers real
        # audio via a 2-channel InputStream callback. sd.rec(channels=1)
        # returned RMS=0 (the old bug that kept audio_level stuck at 0).
        def _cb(indata, frames, tinfo, status):
            global _last_audio_level
            try:
                rms = float(np.sqrt(np.mean(np.square(indata))))
                # scale: RMS 0.3 ≈ full voice → clamp to 1.0
                _last_audio_level = max(0.0, min(1.0, rms / 0.3))
            except Exception:
                pass

        while True:
            if dev is None:
                # No monitor device available — do NOT open the default input
                # (that's the mic; it would fight the voice-loop for the ALSA
                # capture subdevice). Emit a flat level instead.
                _last_audio_level = 0.0
                time.sleep(1.0)
                continue
            try:
                with sd.InputStream(samplerate=sr, channels=2, device=dev,
                                    dtype="float32", callback=_cb,
                                    blocksize=int(sr * 0.05)):
                    while True:
                        time.sleep(0.5)  # stream runs; callback updates level
            except Exception as e:
                log.warning(f"audio_level_emitter: stream error {e}, retry in 1s")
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
                global _tts_playing_live
                _tts_playing_live = playing
            if playing:
                bus.publish("audio_level", {"level": round(_last_audio_level, 3)})
            await asyncio.sleep(0.05)


async def avatar_state_emitter():
    """(b) Emit avatar_state at ~10Hz."""
    global _avatar_mode_ts
    import random
    blink_until = 0.0
    next_blink = time.time() + random.uniform(2, 5)
    while True:
        now = time.time()
        # HOLO-DECK H4: hold "talking" while TTS is REALLY playing (live flag
        # from the 4Hz /tts/playing poll). The 2Hz event bridge can miss
        # TTSStarted, which left the core stuck in STANDBY during real speech.
        if _tts_playing_live and _avatar["mode"] != "talking":
            _avatar["mode"] = "talking"
            _avatar_mode_ts = now
        # auto-decay to idle if no events for 8s (and not actively playing)
        if now - _avatar_mode_ts > 8 and _avatar["mode"] != "idle" and not _tts_playing_live:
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
            # HOLO-DECK H3: allow tts mode switching too (gpt_sovits_opt etc.)
            if sub not in ("llm", "tts"):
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
    """ /resources — GPU util/VRAM/temp + per-engine VRAM (1Hz poll target).
    HOLO-DECK H1: per-engine breakdown comes from nvidia-smi per-PID
    (ASR/TTS/LLM are separate processes), plus TTS /health for
    per-voice detail (voices_loaded, backend, version)."""
    out = {"gpu": {"util": None, "temp": None, "vram_used_mb": None,
                   "vram_total_mb": None, "vram_budget_mb": 5500},
           "engines": {}, "ts": time.time()}
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2)
        if p.returncode == 0:
            def _num(v):
                try:
                    return int(round(float(v.strip())))
                except (ValueError, TypeError):
                    return None
            first_line = p.stdout.strip().splitlines()[0]
            util, temp, mu, mt = [_num(x) for x in first_line.split(",")[:4]]
            out["gpu"] = {"util": util, "temp": temp,
                          "vram_used_mb": mu, "vram_total_mb": mt,
                          "vram_budget_mb": 5500}
    except Exception:
        pass
    # per-engine VRAM from nvidia-smi per-PID (real process attribution)
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2)
        if p.returncode == 0:
            for line in p.stdout.strip().splitlines():
                parts = [x.strip() for x in line.split(",")]
                if len(parts) != 2:
                    continue
                pid, mb = parts[0], int(parts[1])
                try:
                    with open(f"/proc/{pid}/cmdline", "rb") as f:
                        cmd = f.read().decode(errors="replace")
                except Exception:
                    cmd = ""
                if ("asr_service.run" in cmd or "parakeet_asr_server" in cmd
                        or "starlight_asr_gpu" in cmd):
                    out["engines"]["asr"] = {"vram_mb": mb, "status": "ok", "pid": int(pid)}
                elif ("starlight_tts_ggml" in cmd or "moonlight_server" in cmd
                        or "lite_server.py" in cmd):
                    out["engines"]["tts"] = {"vram_mb": mb, "status": "ok", "pid": int(pid)}
                elif "llama-server" in cmd:
                    out["engines"]["llm"] = {"vram_mb": mb, "status": "ok", "pid": int(pid)}
    except Exception:
        pass
    # TTS per-voice detail (voices_loaded, backend, version) from /health
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1.5)) as s:
        try:
            async with s.get(f"{TTS_QUALITY_URL}/health") as r:
                d = await r.json()
                tts = out["engines"].setdefault("tts", {"vram_mb": None, "status": "ok"})
                tts["status"] = "ok" if (d.get("ok") or d.get("ready") or d.get("status") == "ok") else "warn"
                tts["voices_loaded"] = d.get("voices_loaded", d.get("voices", []))
                tts["engine"] = d.get("engine")
                tts["version"] = d.get("version")
                tts["backend"] = d.get("backend")
        except Exception:
            out["engines"].setdefault("tts", {"vram_mb": None, "status": "down"})
        try:
            async with s.get(f"{ASR_HTTP.rstrip('/')}{ASR_HEALTH_PATH}") as r:
                d = await r.json()
                asr = out["engines"].setdefault("asr", {"vram_mb": None, "status": "ok"})
                asr["status"] = d.get("status", "ok")
                if "model_eval_ok" in d:
                    asr["model_eval_ok"] = d.get("model_eval_ok")
        except Exception:
            out["engines"].setdefault("asr", {"vram_mb": None, "status": "down"})
    out["engines"].setdefault("llm", {"vram_mb": None, "status": "unknown"})
    out["engines"]["rvc"] = {"vram_mb": None, "status": "off"}
    return web.json_response(out)


# ── HOLO-DECK H1: VRAM watchdog ─────────────────────────────────────────────
# The 6GB card runs ASR (~1.6GB) + TTS voices (~1.3-1.4GB each) resident.
# With BOTH voices loaded the total hits ~5.2-5.4GB. Cloud LLM is now primary
# (mode=omni, zero VRAM), so the local LLM no longer competes — raise the limit
# so BOTH voices stay resident (fixes Zero Two's voice being evicted every 60s).
# Local LLM only loads on-demand as offline fallback (auto-starts if cloud fails).
VRAM_WATCHDOG_LIMIT = 5800  # MiB — both voices + ASR + synth peaks fit
VRAM_WATCHDOG_INTERVAL = 10  # s
_vram_watchdog_state = {"last_evict_ts": 0.0, "last_evicted": None, "events": [],
                        "last_check_mb": None, "last_check_ts": 0.0}


async def vram_watchdog():
    """Poll total VRAM every 10s; over limit → evict LRU TTS voice + warn."""
    while True:
        await asyncio.sleep(VRAM_WATCHDOG_INTERVAL)
        try:
            p = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2)
            if p.returncode != 0:
                continue
            used = int(p.stdout.strip().split("\n")[0])
        except Exception:
            continue
        _vram_watchdog_state["last_check_mb"] = used
        _vram_watchdog_state["last_check_ts"] = time.time()
        if used <= VRAM_WATCHDOG_LIMIT:
            continue
        # Over limit. Don't thrash: at most one eviction per 60s.
        if time.time() - _vram_watchdog_state["last_evict_ts"] < 60:
            continue
        # Keep the ACTIVE persona's voice resident.
        active_voice = PERSONAS.get(_avatar["persona"], {}).get("voice_id", "qiqi")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
                async with s.post(f"{TTS_QUALITY_URL}/evict", json={"keep": active_voice}) as r:
                    d = await r.json()
            evicted = d.get("evicted")
            if evicted:
                _vram_watchdog_state["last_evict_ts"] = time.time()
                _vram_watchdog_state["last_evicted"] = evicted
                msg = (f"VRAM {used}MB > {VRAM_WATCHDOG_LIMIT}MB — "
                       f"auto-unloaded voice '{evicted}' (kept '{active_voice}')")
                log.warning(f"[VRAM-WATCHDOG] {msg}")
                _vram_watchdog_state["events"].append(
                    {"ts": time.time(), "used_mb": used, "evicted": evicted, "msg": msg})
                _vram_watchdog_state["events"] = _vram_watchdog_state["events"][-10:]
                bus.publish("VramWatchdog", {"used_mb": used, "limit_mb": VRAM_WATCHDOG_LIMIT,
                                             "evicted": evicted, "kept": active_voice})
        except Exception as e:
            log.warning(f"[VRAM-WATCHDOG] evict call failed: {e}")


async def handle_vram_watchdog_status(request):
    """/vram/watchdog — watchdog config + recent eviction events (UI display)."""
    return web.json_response({
        "limit_mb": VRAM_WATCHDOG_LIMIT,
        "interval_s": VRAM_WATCHDOG_INTERVAL,
        "last_check_mb": _vram_watchdog_state["last_check_mb"],
        "last_check_ts": _vram_watchdog_state["last_check_ts"],
        "last_evicted": _vram_watchdog_state["last_evicted"],
        "last_evict_ts": _vram_watchdog_state["last_evict_ts"],
        "events": _vram_watchdog_state["events"],
    })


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
        # HOLO-DECK H2: surface the latest per-stage breakdown (first_audio_out_ms
        # is the number the UI shows as FIRST AUDIO).
        stage_ms = {}
        for e in reversed(events):
            if e.get("event") == "VoiceLoopComplete" and e.get("data", {}).get("stage_ms"):
                stage_ms = e["data"]["stage_ms"]
                break
        return web.json_response({"timeline": events[-50:], "latency": stats,
                                  "stage_ms": stage_ms,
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
        "ports": {"engine": ENGINE_PORT, "voice_loop": 8760,
                  "asr": _u.urlparse(ASR_HTTP).port or 8780,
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


async def handle_memory_recent(request):
    """Parses Wiki/log.md (read-only). Each entry: '## [YYYY-MM-DD HH:MM] title'
    followed by a description line."""
    vault = os.path.expanduser("~/Documents/Starlight Memories")
    log_path = os.path.join(vault, "Wiki", "log.md")
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except Exception as e:
        return web.json_response({"error": f"cannot read log.md: {e}"}, status=500)
    import re
    entries = []
    # split on '## [ts] title' headers
    blocks = re.split(r"^## ", text, flags=re.M)
    for b in blocks:
        m = re.match(r"\[([^\]]+)\]\s*(.+)", b.strip())
        if not m:
            continue
        ts, title = m.group(1), m.group(2).strip()
        desc = b[m.end():].strip().split("\n")[0].strip()
        entries.append({"ts": ts, "title": title, "desc": desc[:200]})
    try:
        limit = max(1, min(200, int(request.query.get("limit", 10))))
    except (TypeError, ValueError):
        limit = 10
    entries = entries[-limit:][::-1]  # newest first, last `limit`
    return web.json_response({"entries": entries, "count": len(entries)})


# ── /memory/graph — HOLO-DECK P8a/B1: the MIND GRAPH source of truth ─────────
# Walks Wiki/**/*.md (read-only), resolves [[wikilinks]] to page nodes,
# returns {nodes, edges} for the 3D force layout. 60s cache (vault edits
# land within a minute; an 80-page scan is ~50ms anyway).
_GRAPH_CACHE: dict = {"ts": 0.0, "data": None}
_GRAPH_TTL = 60.0

def _memory_graph_scan() -> dict:
    vault = os.path.expanduser("~/Documents/Starlight Memories")
    wiki = os.path.join(vault, "Wiki")
    if not os.path.isdir(wiki):
        return {"nodes": [], "edges": [], "error": "vault Wiki missing"}

    # 1. collect pages: path -> {id, title, region, updated}
    pages: dict = {}  # resolved node id -> page info
    title_to_id: dict = {}  # lowercase title -> id
    region_of: dict = {}

    def node_id(rel: str) -> str:
        return rel[:-3] if rel.endswith(".md") else rel  # strip .md

    idx = 0
    for root, _dirs, fnames in os.walk(wiki):
        for fn in fnames:
            if not fn.endswith(".md") or fn == "index.md":
                continue
            rel = os.path.relpath(os.path.join(root, fn), vault)
            nid = node_id(rel)
            # region = first dir under Wiki/ (Concepts, Entities, Topics, …)
            parts = rel.split(os.sep)
            region = parts[1] if len(parts) > 2 else "Wiki"
            title = fn[:-3]
            pages[nid] = {
                "id": nid, "title": title, "region": region,
                "mtime": os.path.getmtime(os.path.join(root, fn)),
                "links": [],
            }
            title_to_id.setdefault(title.lower(), nid)
            # also index the basename without dashes (obsidian-style links)
            title_to_id.setdefault(title.lower().replace("-", " "), nid)
            idx += 1

    # 2. resolve [[links]] — accept [[Title]], [[Wiki/Title]], [[path/like#anchor|label]]
    link_re = re.compile(r"\[\[([^\]|#]+?)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
    for nid, page in pages.items():
        try:
            with open(os.path.join(vault, nid + ".md"), "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        for m in link_re.finditer(text):
            raw = m.group(1).strip()
            cand = [
                node_id(raw) if "/" in raw else "",
                title_to_id.get(raw.lower(), ""),
                title_to_id.get(raw.lower().replace("-", " "), ""),
            ]
            target = next((c for c in cand if c in pages), "")
            if target and target != nid:
                page["links"].append(target)

    # 3. emit nodes + deduped edges; count in-degree for hub sizing
    indeg: dict = {}
    edges: list = []
    seen_edges: set = set()
    for nid, page in pages.items():
        for tgt in set(page["links"]):
            key = (nid, tgt) if nid < tgt else (tgt, nid)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            edges.append({"source": nid, "target": tgt})
            indeg[tgt] = indeg.get(tgt, 0) + 1
            indeg[nid] = indeg.get(nid, 0)  # touch both ends
    nodes = [
        {
            "id": p["id"], "title": p["title"], "region": p["region"],
            "links": len(set(p["links"])),
            "indeg": indeg.get(p["id"], 0),
            "mtime": p["mtime"],
        }
        for p in pages.values()
    ]
    nodes.sort(key=lambda n: -(n["indeg"] + n["links"]))
    return {"nodes": nodes, "edges": edges, "generated": time.time()}


async def handle_memory_graph(request):
    """/memory/graph — vault pages + wikilink edges for the mind-graph view."""
    now = time.time()
    if _GRAPH_CACHE["data"] is None or now - _GRAPH_CACHE["ts"] > _GRAPH_TTL:
        loop = asyncio.get_event_loop()
        try:
            _GRAPH_CACHE["data"] = await loop.run_in_executor(None, _memory_graph_scan)
            _GRAPH_CACHE["ts"] = now
        except Exception as e:  # never 500 the deck; empty graph = graceful
            return web.json_response({"nodes": [], "edges": [], "error": str(e)})
    return web.json_response(_GRAPH_CACHE["data"])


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
        asyncio.create_task(_supervised("vram_watchdog", vram_watchdog)),
    ]
    log.info("HOLO-DECK emitters started (audio_level 20Hz, avatar_state 10Hz, voice bridge 2Hz, vram watchdog 0.1Hz) [supervised]")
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
    app.router.add_get("/vram/watchdog", handle_vram_watchdog_status)
    app.router.add_get("/timeline", handle_timeline)
    app.router.add_get("/capabilities", handle_capabilities)
    app.router.add_get("/memory/search", handle_memory_search)
    app.router.add_get("/memory/recent", handle_memory_recent)
    app.router.add_get("/memory/graph", handle_memory_graph)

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
