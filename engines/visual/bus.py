"""EventBus → visual-state adapter.

Polls the voice loop (:8760) and reduces raw pipeline state into a compact
VisualState the scene engine consumes. The scene engine never touches HTTP.
"""

import json
import time
import urllib.request


def _get(url, timeout=1):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


class VisualState:
    """Everything a scene needs, reduced to scalars + enums."""

    __slots__ = ("mode", "stage", "energy", "speaking", "listening",
                 "thinking", "rms", "wake_score", "vram_pct", "gpu_util",
                 "health", "persona", "ts")

    def __init__(self):
        self.mode = "both"
        self.stage = "IDLE"      # IDLE LISTENING THINKING SPEAKING ERROR
        self.energy = 0.0        # 0–1 mic energy
        self.speaking = False
        self.listening = False
        self.thinking = False
        self.rms = 0.0
        self.wake_score = 0.0
        self.vram_pct = 0.0
        self.gpu_util = 0.0
        self.health = "NOMINAL"
        self.persona = "moonlight"
        self.ts = time.time()


class BusAdapter:
    """Polls the runtime and emits VisualState."""

    def __init__(self, base="http://127.0.0.1:8760"):
        self.base = base
        self._post_wake_prev = False

    def poll(self):
        s = VisualState()
        stats = _get(f"{self.base}/stats")
        if stats:
            cap = stats.get("capture", {})
            s.rms = cap.get("rms", 0.0) or 0.0
            s.energy = min(1.0, s.rms * 8.0)
            la = stats.get("live_asr", {})
            barge = stats.get("barge_in", {})
            vad = stats.get("vad", {})
            s.listening = bool(la.get("active"))
            s.speaking = bool(barge.get("is_playing"))
            post_wake = bool(stats.get("post_wake"))
            scores = stats.get("wake", {}).get("last_scores", {})
            s.wake_score = max(scores.values()) if scores else 0.0
            s.persona = stats.get("last_wake_persona") or "moonlight"
            # stage reduction
            if s.speaking:
                s.stage = "SPEAKING"
            elif s.listening or (post_wake and vad.get("is_speaking")):
                s.stage = "LISTENING"
            elif post_wake:
                s.stage = "THINKING"
            else:
                s.stage = "IDLE"
            self._post_wake_prev = post_wake
        # mode
        try:
            with open("/tmp/starlight_voice_mode") as f:
                s.mode = f.read().strip() or "both"
        except Exception:
            pass
        s.ts = time.time()
        return s
