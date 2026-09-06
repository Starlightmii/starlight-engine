"""EngineClient — the ONLY transport layer between tui4 and the engine.

Contributors: pages never touch HTTP directly. Every engine surface goes
through this class so transport changes stay one-file.

Live endpoints (engines/voice/main.py DebugHandler :8760):
    GET  /health        → {status, running}            stage: pipeline up
    GET  /stats         → {capture, aec, vad, wake, command_buffer,
                          semantic_vad, live_asr, verifier, barge_in,
                          post_wake, last_wake_persona, worker_speaking}
    GET  /mic           → {current, inputs, levels{rms,peak}}
    GET  /events        → {events[{event,timestamp,data}], count}
    GET  /tts/playing   → {tts_playing}
    POST /chat          → type-to-talk {text, persona, speak, wait}
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8760"
TIMEOUT = 2.0

# P8.5: single source for the sysrow port band (display order). 8081 is
# starlight-llm (Qwen llama.cpp-cuda, offline fallback) — verified against
# the systemd unit description 2026-09-04. The engine probes :8766 (HTTP
# admin) for ASR health and reports it under the "8765" key — never raw-TCP
# the WS port itself (opening-handshake log spam; engines/voice/main.py).
KNOWN_PORTS = (8771, 8765, 9880, 9881, 8081, 20128)


class EngineOffline(Exception):
    """Engine :8760 unreachable — pages must degrade, never crash."""


def _get(path: str) -> dict:
    try:
        with urllib.request.urlopen(f"{BASE}{path}", timeout=TIMEOUT) as r:
            return json.loads(r.read().decode())
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise EngineOffline(str(e)) from e


def _post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"{BASE}{path}", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode())
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise EngineOffline(str(e)) from e


class EngineClient:
    """Typed accessors over the engine's debug HTTP surface."""

    def __init__(self, base: str = BASE) -> None:
        self.base = base

    def health(self) -> dict:
        return _get("/health")

    def stats(self) -> dict:
        return _get("/stats")

    def mic(self) -> dict:
        return _get("/mic")

    def events(self) -> dict:
        return _get(f"/events")

    def tts_playing(self) -> bool:
        return bool(_get("/tts/playing").get("tts_playing"))

    # ── self / introspection surface (B1) ────────────────────────────
    def whoami(self) -> dict:
        return _get("/whoami")

    def memory(self) -> dict:
        return _get("/memory")

    def skills(self) -> dict:
        return _get("/skills")

    def tools(self) -> dict:
        return _get("/tools")

    def agents(self) -> dict:
        return _get("/agents")

    def timeline(self) -> dict:
        return _get("/timeline")

    def heartbeat(self) -> dict:
        return _get("/heartbeat")

    def sysmon(self) -> dict:
        return _get("/sysmon")

    def chat(self, text: str, persona: str = "moonlight",
             speak: bool = True, wait: bool = True) -> dict:
        return _post("/chat", {"text": text, "persona": persona,
                               "speak": speak, "wait": wait})


ENGINE = EngineClient()


def safe(fn, default):
    """Call an engine accessor; offline/errors → `default` (UI degrades)."""
    try:
        return fn()
    except EngineOffline:
        return default
