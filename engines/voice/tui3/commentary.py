"""Telemetry-Driven Dual Commentary for TUI v3 (v3.27, wave-3 persona A).

Borrowed from tpet/claude-buddy's core insight: companions that comment
on REAL session events beat random quips. A commentary brain watches the
event stream + session telemetry and speaks in-character lines — the
same event gets two emotional flavors depending on the active persona.

Design (tpet's --comment-interval pattern):
  - per-persona line banks keyed by trigger, each with a rarity tier
  - a global cooldown so the suit never nags (default 90s)
  - rarity gating: common lines fire often, rare ones are a treat
  - a mute toggle; everything best-effort, never raises
"""
import random
import time

__all__ = ["Commentary"]

# trigger -> list of (rarity, line). rarity: 1=common 2=uncommon 3=rare
_LINES = {
    "moonlight": {
        "turn_complete": [
            (1, "clean turn. steady as moonlight."),
            (1, "that landed well."),
            (2, "third clean turn in a row — you're in flow."),
            (3, "the way you phrased that… precise. I noticed."),
        ],
        "error": [
            (1, "a stumble. we'll recover."),
            (2, "that failed — but I'm still here."),
        ],
        "wake": [
            (1, "I heard you."),
            (2, "always listening for you."),
        ],
        "long_silence": [
            (1, "quiet in here. I'll keep watch."),
            (2, "take your time. the moon doesn't rush."),
        ],
        "gpu_spike": [
            (1, "the suit's running warm."),
            (2, "heavy compute — I'll dim the lights."),
        ],
        "focus_done": [
            (1, "focus protocol complete. well held."),
            (2, "that was deep work. I could feel it."),
        ],
        "killed_proc": [
            (1, "threat neutralized."),
            (2, "clean kill. the suit breathes easier."),
        ],
    },
    "zero_two": {
        "turn_complete": [
            (1, "nice one, darling~"),
            (1, "mm, you're sharp today."),
            (2, "you said that JUST to hear me say 'good boy', didn't you~"),
            (3, "okay that was genuinely impressive. don't let it go to your head."),
        ],
        "error": [
            (1, "aw, it broke. let me look~"),
            (2, "even I mess up sometimes, darling. it's cute."),
        ],
        "wake": [
            (1, "you called? I'm always here~"),
            (2, "say my name again, I dare you~"),
        ],
        "long_silence": [
            (1, "…you're awfully quiet, darling."),
            (2, "don't ignore me~ I get lonely."),
        ],
        "gpu_spike": [
            (1, "ooh, the GPU's working hard~"),
            (2, "so much power… don't burn out on me, okay?"),
        ],
        "focus_done": [
            (1, "you stayed with me the whole time… I love that~"),
            (2, "focus mode done! reward? reward?~"),
        ],
        "killed_proc": [
            (1, "you killed it without even asking me… rude. I love it."),
            (2, "bam! gone. you're scary when you're efficient, darling~"),
        ],
    },
}

# default cooldowns per trigger (seconds) — rarer events can fire sooner
_COOLDOWN = {
    "turn_complete": 90.0,
    "error": 30.0,
    "wake": 60.0,
    "long_silence": 180.0,
    "gpu_spike": 120.0,
    "focus_done": 45.0,
    "killed_proc": 45.0,
}


class Commentary:
    def __init__(self, persona="moonlight", cooldown_scale=1.0, seed=None):
        self.persona = persona
        self.cooldown_scale = cooldown_scale
        self.muted = False
        self._rng = random.Random(seed)
        self._last_fire = {}        # trigger -> monotonic time
        self._enabled = True

    def set_persona(self, persona):
        if persona in _LINES:
            self.persona = persona

    def _pick(self, trigger):
        """Pick a line respecting rarity tiers (weighted toward common)."""
        bank = _LINES.get(self.persona, _LINES["moonlight"]).get(trigger)
        if not bank:
            return None
        # weight: rarity 1 → 5, 2 → 2, 3 → 1
        weights = {1: 5, 2: 2, 3: 1}
        pool = [(r, ln) for r, ln in bank]
        w = [weights.get(r, 1) for r, _ in pool]
        return self._rng.choices(pool, weights=w, k=1)[0][1]

    def comment(self, trigger):
        """Maybe speak a line for `trigger`. Returns the line or None.

        Gated by mute + per-trigger cooldown. Best-effort, never raises.
        """
        if self.muted or not self._enabled:
            return None
        now = time.monotonic()
        cd = _COOLDOWN.get(trigger, 60.0) * self.cooldown_scale
        if now - self._last_fire.get(trigger, -1e9) < cd:
            return None
        line = self._pick(trigger)
        if line:
            self._last_fire[trigger] = now
        return line
