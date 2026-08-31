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
                 "ram_pct", "swap_pct", "health", "persona", "active", "tool", "mood",
                 "worker", "ts")

    def __init__(self):
        self.mode = "both"
        self.stage = "IDLE"      # IDLE LISTENING THINKING SPEAKING ERROR TOOL
        self.energy = 0.0        # 0–1 mic energy
        self.speaking = False
        self.listening = False
        self.thinking = False
        self.rms = 0.0
        self.wake_score = 0.0
        self.vram_pct = 0.0
        self.gpu_util = 0.0
        self.ram_pct = 0.0
        self.swap_pct = 0.0
        self.health = "NOMINAL"
        self.persona = "moonlight"
        # worker voice currently delegated a line (Pocket TTS staff), None if persona speaking
        self.worker = None
        # subsystem activity flags for the WORLD scene / HUD
        self.active = {"MIC": False, "ASR": False, "LLM": False,
                       "TTS": False, "GPU": False, "NET": False}
        # tool execution state (spec §18) — dict or None
        self.tool = None
        # persona mood (persona_moods.py) — drives visual emotion (wave 5)
        self.mood = "calm"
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
            # worker delegation: if a Pocket worker voice is currently speaking
            # (voice loop publishes it in stats), surface it for the HUD
            s.worker = stats.get("worker_speaking") or None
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
            # subsystem activity flags (WORLD scene + HUD)
            s.active["MIC"] = s.rms > 0.005
            s.active["ASR"] = s.listening
            s.active["LLM"] = post_wake and not s.listening and not s.speaking
            s.active["TTS"] = s.speaking
        # telemetry from /sysmon (slow poll is fine — HUD tolerates 0.5Hz)
        sm = _get(f"{self.base}/sysmon", timeout=1)
        if sm:
            snap = sm.get("snapshot", {})
            gpu = sm.get("gpu", {})
            s.gpu_util = gpu.get("util") or 0
            v_used = gpu.get("vram_used_mb") or 0
            v_tot = gpu.get("vram_total_mb") or 0
            s.vram_pct = (v_used / v_tot * 100.0) if v_tot else 0.0
            s.ram_pct = snap.get("ram_pct") or 0.0
            s.swap_pct = snap.get("swap_pct") or 0.0
            s.active["GPU"] = s.gpu_util > 15
            s.active["NET"] = bool(sm.get("network", {}).get("connected", True))
        # tool execution state (spec §18) — recent running/finished tool
        try:
            with open("/tmp/starlight_tool_state.json") as f:
                ts_state = json.load(f)
            age = time.time() - (ts_state.get("ts") or 0)
            if age < 6.0:  # only show fresh tool activity
                s.tool = ts_state
                if ts_state.get("status") == "running":
                    s.stage = "TOOL"
        except Exception:
            pass
        # persona mood (wave 5) — her actual mood drives visual emotion
        try:
            with open("/tmp/starlight_mood.json") as f:
                moods = json.load(f)
            m = moods.get(s.persona, {})
            mood = m.get("mood", "calm")
            turns = m.get("turns_left", 0)
            set_at = m.get("set_at", 0)
            # same decay rules as persona_moods.get_mood
            if mood != "calm" and turns > 0 and (time.time() - set_at) <= 20 * 60:
                s.mood = mood
        except Exception:
            pass
        # mode
        try:
            with open("/tmp/starlight_voice_mode") as f:
                s.mode = f.read().strip() or "both"
        except Exception:
            pass
        s.ts = time.time()
        return s
