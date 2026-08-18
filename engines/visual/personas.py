"""Persona modules — plugins, not the architecture.

A persona is: palette + motion style + optional scene overrides.
The scene engine renders the same structure; the persona skins it.
"""


class Persona:
    name = "base"
    # palette
    primary = "#C4B5FD"
    accent = "#34D399"
    wave_color = "#67E8F9"
    dim = "#6B7280"
    # motion style
    wave_freq = 2.0        # cycles across width
    wave_speed = 0.6       # t multiplier
    ring_dash = 0.15       # rotating dash speed
    particle_drift = 0.3   # ambient drift energy floor
    pulse = 0.5            # breathing pulse speed

    def energy_scale(self, energy):
        """How mic energy maps to visual amplitude (0–1 → multiplier)."""
        return 0.4 + energy * 2.2


class Moonlight(Persona):
    """Moonlight — emerald + violet, calm flowing motion."""
    name = "moonlight"
    primary = "#C4B5FD"
    accent = "#34D399"
    wave_color = "#34D399"
    dim = "#6B7280"
    wave_freq = 2.0
    wave_speed = 0.6
    ring_dash = 0.12
    particle_drift = 0.25
    pulse = 0.45


class ZeroTwo(Persona):
    """Zero Two — pink/red, sharper faster motion."""
    name = "zero_two"
    primary = "#F472B6"
    accent = "#FB7185"
    wave_color = "#F472B6"
    dim = "#7F6B74"
    wave_freq = 3.0
    wave_speed = 1.1
    ring_dash = 0.25
    particle_drift = 0.5
    pulse = 0.9


PERSONAS = {
    "moonlight": Moonlight(),
    "zero_two": ZeroTwo(),
}


def get(name):
    return PERSONAS.get(name, PERSONAS["moonlight"])
