"""Render quality governor — AUTO degrades gracefully under load.

When frame time rises, AUTO steps down through budgets in this order
(never destroys the primary visual/identity first):
    1. reduce ambient particles
    2. reduce decorative effects (glow/orbitals)
    3. reduce wave/filament count
    4. reduce render resolution (field sample step)
    5. reduce blur/glow passes

Manual qualities (LOW..ULTRA) pin a fixed budget. The governor exposes a
Budget object the renderers read every frame.
"""
import time

from .state import Quality


class Budget:
    """Concrete render budget a renderer consumes."""

    def __init__(self, particles, effects, waves, resolution, glow):
        self.particles = particles    # ambient particle count
        self.effects = effects        # 0..1 decorative effect intensity
        self.waves = waves            # filament/wave count
        self.resolution = resolution  # field sample step (1=full, 2=half)
        self.glow = glow              # 0..1 glow/blur intensity

    def scaled(self, factor):
        """Return a budget scaled by factor (for AUTO degradation)."""
        f = max(0.15, min(1.0, factor))
        return Budget(
            particles=max(4, int(self.particles * f)),
            effects=self.effects * f,
            waves=max(3, int(self.waves * f)),
            resolution=self.resolution if f > 0.5 else 2,
            glow=self.glow * f,
        )


# Fixed budgets per manual quality.
FIXED = {
    Quality.LOW:    Budget(particles=12, effects=0.2, waves=6,  resolution=2, glow=0.1),
    Quality.MEDIUM: Budget(particles=28, effects=0.5, waves=10, resolution=1, glow=0.4),
    Quality.HIGH:   Budget(particles=48, effects=0.8, waves=14, resolution=1, glow=0.7),
    Quality.ULTRA:  Budget(particles=72, effects=1.0, waves=18, resolution=1, glow=1.0),
}

# AUTO starts at HIGH and degrades toward LOW.
AUTO_BASE = FIXED[Quality.HIGH]

# Frame-time thresholds (ms). Above the ceiling we degrade; below the
# floor we recover one step. Hysteresis avoids oscillation.
DEGRADE_MS = 24.0     # ~<42fps sustained -> step down
RECOVER_MS = 14.0     # ~ >70fps sustained -> step up
STEP = 0.12           # budget factor change per step
MIN_FACTOR = 0.25
MAX_FACTOR = 1.0


class QualityGovernor:
    def __init__(self, quality=Quality.AUTO):
        self.quality = quality
        self.factor = MAX_FACTOR
        self._ema_ms = 0.0
        self._last_step = 0.0

    def set_quality(self, quality):
        self.quality = quality
        if quality != Quality.AUTO:
            self.factor = MAX_FACTOR

    def observe_frame(self, frame_ms):
        """Feed a measured frame time; adjusts AUTO factor with hysteresis."""
        # exponential moving average smooths spikes
        self._ema_ms = self._ema_ms * 0.85 + frame_ms * 0.15
        if self.quality != Quality.AUTO:
            return
        now = time.time()
        if now - self._last_step < 0.5:      # don't step more than 2x/sec
            return
        if self._ema_ms > DEGRADE_MS and self.factor > MIN_FACTOR:
            self.factor = max(MIN_FACTOR, self.factor - STEP)
            self._last_step = now
        elif self._ema_ms < RECOVER_MS and self.factor < MAX_FACTOR:
            self.factor = min(MAX_FACTOR, self.factor + STEP)
            self._last_step = now

    def budget(self):
        if self.quality == Quality.AUTO:
            return AUTO_BASE.scaled(self.factor)
        return FIXED.get(self.quality, AUTO_BASE)

    def label(self):
        """Human label for the header/debug, e.g. 'AUTO(0.76)'."""
        if self.quality == Quality.AUTO:
            return f"AUTO({self.factor:.2f})"
        return self.quality.value
