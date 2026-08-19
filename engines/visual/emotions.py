"""Emotion engine — emotion becomes global visual state (spec §16).

An emotion doesn't just change a face; it reshapes the WHOLE environment:

    happy    → waves faster, particles lighter, accent brighter
    calm     → slow breathing, sparse drift, soft motion
    focused  → tighter geometry, steady scanner, reduced noise
    excited  → high-frequency waves, dense particles, strong pulses
    sad      → waves slower, particles sparse, brightness reduced
    alert    → sharp contrast, fast transitions, jitter

Emotions blend smoothly (lerp over ~1s) so mood changes feel alive,
not switched. Auto-derived from pipeline state, or pinned manually.
"""

import time

# parameter multipliers applied on top of the persona's base motion style
#   speed   — wave/rotation speed multiplier
#   amp     — wave amplitude multiplier
#   drift   — particle drift energy multiplier
#   density — particle draw density multiplier
#   sharp   — geometry sharpness (dash/jitter amount)
#   glow    — brightness/thickness multiplier
EMOTIONS = {
    "calm":    dict(speed=0.8, amp=0.8, drift=0.7, density=0.8, sharp=0.3, glow=0.9),
    "happy":   dict(speed=1.3, amp=1.2, drift=1.2, density=1.1, sharp=0.4, glow=1.2),
    "excited": dict(speed=1.8, amp=1.6, drift=1.8, density=1.5, sharp=0.6, glow=1.5),
    "focused": dict(speed=1.0, amp=0.7, drift=0.5, density=0.6, sharp=0.8, glow=1.0),
    "sad":     dict(speed=0.5, amp=0.6, drift=0.4, density=0.5, sharp=0.2, glow=0.6),
    "alert":   dict(speed=2.2, amp=1.4, drift=1.4, density=1.2, sharp=1.6, glow=1.3),
}

ORDER = ("calm", "happy", "excited", "focused", "sad", "alert")

# pipeline stage → auto emotion
STAGE_EMOTION = {
    "IDLE": "calm",
    "LISTENING": "focused",
    "THINKING": "focused",
    "SPEAKING": "happy",
    "ERROR": "alert",
    "WORLD": "calm",
    "TOOL": "focused",
}

# persona mood (persona_moods.py, 8 moods) → visual emotion (wave 5).
# Her ACTUAL mood overrides the stage-derived emotion — when she's flirty
# or angry, the whole environment shows it, not just her words.
MOOD_EMOTION = {
    "calm": "calm",
    "happy": "happy",
    "funny": "excited",
    "romantic": "calm",      # tender → slow, soft, intimate
    "flirty": "excited",     # playful energy
    "angry": "alert",        # sharp, fast, high contrast
    "rude": "alert",
    "sad": "sad",
}


class EmotionState:
    """Current emotion with smooth blending between parameter sets."""

    def __init__(self, initial="calm"):
        self.auto = True              # follow pipeline state
        self.pinned = initial         # manual override when auto=False
        self.current = initial
        self._from = dict(EMOTIONS[initial])
        self._to = dict(EMOTIONS[initial])
        self._t0 = time.time()
        self.blend_dur = 1.0

    def set(self, name, auto=None):
        if name not in EMOTIONS:
            return
        if auto is not None:
            self.auto = auto
        if not self.auto:
            self.pinned = name
        target = self.pinned if not self.auto else name
        if target != self.current:
            self._from = self.params()      # snapshot current blended params
            self._to = dict(EMOTIONS[target])
            self._t0 = time.time()
            self.current = target

    def follow(self, stage, mood=None):
        """Auto-derive emotion from pipeline stage + persona mood.

        Priority: pinned manual > persona mood (non-calm) > stage default.
        ERROR stage always wins over mood (failures must be visible).
        """
        if self.auto:
            if stage == "ERROR":
                self.set("alert")
            elif mood and mood != "calm" and mood in MOOD_EMOTION:
                self.set(MOOD_EMOTION[mood])
            else:
                self.set(STAGE_EMOTION.get(stage, "calm"))

    def params(self):
        """Blended parameter dict for the current moment."""
        k = min(1.0, (time.time() - self._t0) / self.blend_dur)
        # smoothstep for organic feel
        k = k * k * (3 - 2 * k)
        return {key: self._from[key] + (self._to[key] - self._from[key]) * k
                for key in self._from}
