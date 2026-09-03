"""EngineClient — the ONLY transport layer between tui4 and the engine.

Contributors: pages never touch HTTP directly. Every engine surface goes
through this class so transport changes stay one-file.

Engine HTTP API lives on 127.0.0.1:8760 (see engines/voice/realtime_voice.py
and jarvis_tui.py usage): /debug/wake, /events, /last_result, /tts/playing,
/mic/record, ...
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8760"
TIMEOUT = 2.0


class EngineClient:
    """Thin async-friendly wrapper; polling (no websockets) keeps deps nil."""

    def __init__(self, base: str = BASE) -> None:
        self.base = base

    # -- sync core (called from worker threads / set_interval) ---------
    def get(self, path: str) -> dict | None:
        try:
            with urllib.request.urlopen(self.base + path, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def post(self, path: str, payload: dict | None = None) -> dict | None:
        data = json.dumps(payload or {}).encode()
        req = urllib.request.Request(
            self.base + path, data=data,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    # -- engine surfaces ----------------------------------------------
    def wake_debug(self) -> dict | None:
        return self.get("/debug/wake")

    def last_result(self) -> dict | None:
        return self.get("/last_result")

    def tts_playing(self) -> bool:
        d = self.get("/tts/playing")
        return bool(d and d.get("playing"))

    def events(self) -> list:
        d = self.get("/events")
        return (d or {}).get("events", [])

    def mic_record(self, seconds: float) -> dict | None:
        return self.post("/mic/record", {"seconds": seconds})

    def speak(self, text: str) -> dict | None:
        return self.post("/tts/say", {"text": text})


ENGINE = EngineClient()
