"""Event adapter — EventBus events become visual reactions (spec §19).

Polls /events, detects NEW events since last poll, and converts them into
short-lived visual reactions the scene engine draws on top of the current
scene:

    WakeDetected      → expanding ring burst from center
    SpeakerVerified   → double pulse ring (acknowledged)
    ASRCompleted      → horizontal ripple sweep
    LLMCompleted      → converging arcs flash
    TTSStarted        → outward wave rings
    BargeIn/Interrupt → sharp cross flash
    Error*            → glitch jitter flash

Reactions are transient (0.6–1.2s) and layered — the scene keeps running
underneath. Data becomes visual behavior.
"""

import time
import urllib.request
import json


def _get(url, timeout=1):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


# event name → (reaction kind, ttl seconds)
EVENT_REACTIONS = {
    "WakeDetected": ("burst", 1.0),
    "ClapWake": ("burst", 1.0),
    "SpeakerVerified": ("ack", 0.8),
    "SpeakerRejected": ("deny", 0.9),
    "ASRCompleted": ("ripple", 0.7),
    "ASRPartial": (None, 0),           # too frequent — no reaction
    "LLMCompleted": ("converge", 0.9),
    "TTSStarted": ("rings", 1.0),
    "TTSFinished": (None, 0),
    "BargeIn": ("cross", 0.6),
    "Interrupted": ("cross", 0.6),
    "TurnComplete": ("ack", 0.7),
    "VoiceLoopStart": ("burst", 1.0),
    "VoiceLoopComplete": ("ack", 0.8),
}


class Reaction:
    __slots__ = ("kind", "t0", "ttl", "data")

    def __init__(self, kind, ttl, data=None):
        self.kind = kind
        self.t0 = time.time()
        self.ttl = ttl
        self.data = data or {}

    @property
    def age(self):
        return time.time() - self.t0

    @property
    def progress(self):
        """0 → 1 over the reaction lifetime."""
        return min(1.0, self.age / self.ttl)

    @property
    def alive(self):
        return self.age < self.ttl


class EventAdapter:
    """Polls /events and yields new Reaction objects."""

    def __init__(self, base="http://127.0.0.1:8760"):
        self.base = base
        self._last_ts = time.time()   # only react to events after startup

    def poll(self):
        """Return list of new Reactions since last poll."""
        d = _get(f"{self.base}/events")
        if not d:
            return []
        reactions = []
        newest = self._last_ts
        for ev in d.get("events", []):
            ts = ev.get("timestamp", 0)
            if ts <= self._last_ts:
                continue
            newest = max(newest, ts)
            name = ev.get("event", "")
            mapped = EVENT_REACTIONS.get(name)
            if mapped is None:
                # unknown event → generic soft ack if it looks important
                if name.startswith("Error") or "Fail" in name:
                    mapped = ("glitch", 0.8)
                else:
                    continue
            kind, ttl = mapped
            if kind:
                reactions.append(Reaction(kind, ttl, ev.get("data") or {}))
        self._last_ts = max(self._last_ts, newest)
        return reactions
