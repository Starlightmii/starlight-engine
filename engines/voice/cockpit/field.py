"""Visual field — coherent noise + flow field + state-driven motion.

This is the shared "field" stage of the pipeline:
    Scene -> Entity/Persona -> [Visual Field] -> Renderer -> Terminal

The field is built from smooth value-noise (NOT per-frame random jitter),
so WAVE filaments curve and flow coherently. STATE modulates the field:
    IDLE       = slow drift
    LISTENING  = inward response (field pulls toward center)
    THINKING   = reorganizing / slow orbit
    SPEAKING   = audio-reactive pulses (driven by RMS/spectrum)
    ERROR      = brief instability then recovery
    BUILDING   = constructive assembly (particles converge)
"""
import math
import random

from .state import State


# ── smooth value noise (2D/3D) ───────────────────────────────────────────
class ValueNoise:
    """Deterministic smooth value noise via hashed lattice + smoothstep.

    Cheap, dependency-free, and coherent across frames — the same (x,y,t)
    always yields the same value, so animation flows instead of jittering.
    """

    def __init__(self, seed=1337):
        self._perm = list(range(256))
        rng = random.Random(seed)
        rng.shuffle(self._perm)
        self._perm = self._perm + self._perm   # double for overflow
        self._vals = [rng.random() for _ in range(256)]

    def _hash(self, x, y, z=0):
        return self._perm[(self._perm[(self._perm[x & 255] + y) & 255] + z) & 255]

    @staticmethod
    def _fade(t):
        return t * t * (3 - 2 * t)   # smoothstep

    def noise2(self, x, y):
        xi, yi = int(math.floor(x)), int(math.floor(y))
        xf, yf = x - xi, y - yi
        u, v = self._fade(xf), self._fade(yf)
        a = self._vals[self._hash(xi, yi)]
        b = self._vals[self._hash(xi + 1, yi)]
        c = self._vals[self._hash(xi, yi + 1)]
        d = self._vals[self._hash(xi + 1, yi + 1)]
        top = a + (b - a) * u
        bot = c + (d - c) * u
        return top + (bot - top) * v          # 0..1

    def noise3(self, x, y, z):
        """3D noise = blend of two 2D slices along z."""
        zi = int(math.floor(z))
        zf = z - zi
        w = self._fade(zf)
        a = self.noise2(x + zi * 31.7, y + zi * 17.3)
        b = self.noise2(x + (zi + 1) * 31.7, y + (zi + 1) * 17.3)
        return a + (b - a) * w                # 0..1

    def fbm(self, x, y, t=0.0, octaves=3):
        """Fractal Brownian motion — layered coherent noise, 0..1."""
        total, amp, freq, norm = 0.0, 0.5, 1.0, 0.0
        for _ in range(octaves):
            total += amp * self.noise3(x * freq, y * freq, t)
            norm += amp
            amp *= 0.5
            freq *= 2.0
        return total / norm if norm else 0.0


# Global shared noise instance (deterministic across the session).
NOISE = ValueNoise()


# ── state modulation parameters ──────────────────────────────────────────
# Each state maps to (drift_speed, pull, turbulence, pulse_gain).
#   drift_speed : how fast the field flows
#   pull        : radial attraction toward center (+ in, - out)
#   turbulence  : high-frequency disturbance
#   pulse_gain  : how strongly audio energy modulates amplitude
STATE_FIELD = {
    State.IDLE:      {"speed": 0.25, "pull": 0.0,  "turb": 0.10, "pulse": 0.2},
    State.LISTENING: {"speed": 0.45, "pull": 0.6,  "turb": 0.15, "pulse": 0.5},
    State.THINKING:  {"speed": 0.35, "pull": 0.1,  "turb": 0.25, "pulse": 0.3},
    State.SPEAKING:  {"speed": 0.60, "pull": -0.2, "turb": 0.20, "pulse": 1.0},
    State.BUILDING:  {"speed": 0.50, "pull": 0.8,  "turb": 0.12, "pulse": 0.4},
    State.ERROR:     {"speed": 0.90, "pull": 0.0,  "turb": 0.85, "pulse": 0.6},
    State.PAUSED:    {"speed": 0.05, "pull": 0.0,  "turb": 0.02, "pulse": 0.0},
}


class VisualField:
    """Evaluates a coherent scalar/vector field over the viewport.

    The renderer samples this field to place filaments, particles, and
    depth. Everything is a pure function of (x, y, t, state, energy), so
    all four render modes share identical motion semantics.
    """

    def __init__(self):
        self.noise = NOISE
        self.t = 0.0
        self.energy = 0.0        # 0..1 audio energy (RMS or spectrum mean)
        self.spectrum = []       # FFT band heights 0..1 (cava feed, may be [])
        self._smooth_energy = 0.0
        self.freeze = False      # animation OFF — frozen frame for inspection
        self._pulse_t = None     # field time when the last wake pulse fired

    def wake_pulse(self):
        """Fire an expanding ripple from the entity (called on wake)."""
        self._pulse_t = self.t

    def pulse(self):
        """Current wake-pulse state: (radius, alpha) or None when expired.

        The ring expands outward over ~1.2s of field time and fades. All
        renderers can draw it so a wake reads identically in every mode.
        """
        if self._pulse_t is None:
            return None
        age = self.t - self._pulse_t
        if age < 0 or age > 1.2:
            self._pulse_t = None
            return None
        radius = 0.5 + age * 1.4          # normalized radius, grows outward
        alpha = 1.0 - age / 1.2           # fades to 0
        return radius, alpha

    def advance(self, dt, state, energy=0.0, spectrum=None):
        """Advance field time by dt, modulated by the current state."""
        if self.freeze:
            return
        params = STATE_FIELD.get(state, STATE_FIELD[State.IDLE])
        # ERROR decays turbulence over its window (instability -> recovery)
        self.t += dt * (0.5 + params["speed"])
        # blend mic RMS with the FFT spectrum mean so the field also
        # dances to TTS output (cava hears both mic and playback)
        if spectrum:
            energy = max(energy, sum(spectrum) / len(spectrum))
        self.spectrum = spectrum or []
        # smooth the audio energy so pulses don't flicker
        self._smooth_energy += (energy - self._smooth_energy) * min(1.0, dt * 8)
        self.energy = self._smooth_energy

    def band(self, i, n):
        """Interpolated FFT band value for bucket i out of n.

        Lets each wave contour / element dance to its own frequency band.
        Falls back to smoothed energy when no spectrum feed is available.
        """
        if not self.spectrum:
            return self.energy
        if n <= 1:
            return self.spectrum[len(self.spectrum) // 2]
        pos = i / max(1, n - 1) * (len(self.spectrum) - 1)
        lo = int(pos)
        hi = min(lo + 1, len(self.spectrum) - 1)
        frac = pos - lo
        return self.spectrum[lo] * (1 - frac) + self.spectrum[hi] * frac

    def params(self, state):
        return STATE_FIELD.get(state, STATE_FIELD[State.IDLE])

    def scalar(self, x, y, state, scale=1.0):
        """Scalar field value 0..1 at (x,y) — used for brightness/depth."""
        p = self.params(state)
        n = self.noise.fbm(x * scale, y * scale, self.t * 0.4, octaves=3)
        # audio pulse lifts the field
        n += self.energy * p["pulse"] * 0.35
        # turbulence adds high-frequency disturbance
        if p["turb"] > 0:
            n += (self.noise.noise3(x * 4.0, y * 4.0, self.t) - 0.5) * p["turb"]
        return max(0.0, min(1.0, n))

    def flow(self, x, y, state):
        """Flow-field angle (radians) at (x,y) — drives filament curvature."""
        p = self.params(state)
        # base curl from low-frequency noise -> smooth curved paths
        angle = self.noise.fbm(x * 0.8, y * 0.8, self.t * 0.3, octaves=2) * math.pi * 2
        # radial pull toward/away from center
        r = math.hypot(x, y) + 1e-6
        radial = math.atan2(-y, -x)          # points to center
        angle = angle * (1.0 - abs(p["pull"])) + radial * p["pull"]
        return angle

    def depth(self, x, y, state):
        """Pseudo-depth 0..1 (0=far, 1=near) for brightness/parallax."""
        r = math.hypot(x, y)
        base = max(0.0, 1.0 - r * 0.8)
        n = self.noise.noise3(x * 1.5, y * 1.5, self.t * 0.2)
        return max(0.0, min(1.0, base * 0.7 + n * 0.3))

    def radial_scale(self, state):
        """State-driven radial scale for the whole entity.

        LISTENING pulls inward (attentive), SPEAKING pushes outward
        (projecting), BUILDING converges. Applied by every renderer so a
        forced state visibly reshapes the object even in a frozen frame.
        """
        p = self.params(state)
        pull = p.get("pull", 0.0)
        # pull>0 -> contract, pull<0 -> expand; audio energy amplifies.
        # Coefficient tuned so LISTENING vs SPEAKING differ by ~15% diameter
        # — clearly visible even in a frozen frame.
        scale = 1.0 - pull * 0.16 + self.energy * p.get("pulse", 0.0) * 0.10
        return max(0.80, min(1.15, scale))

    def rim_jitter(self, state):
        """High-frequency rim disturbance — ERROR shakes the silhouette."""
        return self.params(state).get("turb", 0.0)
