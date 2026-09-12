"""Persona theme engine — MOONLIGHT / ZERO TWO (AGI rebuild §1).

One PersonaDef per persona: base hues + accent + ring + copy voice.
swap() interpolates the 6 live colors over FADE_MS (150ms crossfade),
persists the choice, and notifies the engine config when online.

Persona is owned HERE — app.py, dash.py, chat.py all read
PERSONA.colors() / PERSONA.name. No widget keeps its own palette copy.
"""
from __future__ import annotations

import json
import os
import time

FADE_MS = 150
PERSIST = "/tmp/starlight_persona"


def _hx(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def _mix(a: str, b: str, t: float) -> str:
    ar, ag, ab = int(a[1:3], 16), int(a[3:5], 16), int(a[5:7], 16)
    br, bg, bb = int(b[1:3], 16), int(b[3:5], 16), int(b[5:7], 16)
    return _hx((round(ar + (br - ar) * t), round(ag + (bg - ag) * t),
                round(ab + (bb - ab) * t)))


class Persona:
    __slots__ = ("key", "label", "glyph", "caption", "accent", "ring",
                 "glow", "soft", "dim")

    def __init__(self, key, label, glyph, caption, accent, ring, glow,
                 soft, dim):
        self.key, self.label, self.glyph = key, label, glyph
        self.caption = caption            # copy voice of the core caption
        self.accent, self.ring = accent, ring
        self.glow, self.soft, self.dim = glow, soft, dim

    def blended(self, other: "Persona", t: float) -> "Persona":
        """Midpoint persona for the 150ms crossfade (t: 0=self 1=other)."""
        m = lambda x, y: _mix(x, y, t)  # noqa: E731
        p = Persona(self.key, self.label, self.glyph, self.caption,
                    m(self.accent, other.accent),
                    m(self.ring, other.ring),
                    m(self.glow, other.glow),
                    m(self.soft, other.soft),
                    m(self.dim, other.dim))
        p.label = self.label if t < 0.5 else other.label
        p.glyph = self.glyph if t < 0.5 else other.glyph
        p.caption = self.caption if t < 0.5 else other.caption
        p.key = self.key if t < 0.5 else other.key
        return p


MOONLIGHT = Persona(
    "moonlight", "MOONLIGHT", "🌙",
    "moonlight listening over the night array",
    accent="#C4B5FD", ring="#A78BFA", glow="#8B5CF6",
    soft="#EDE9FE", dim="#6B7280")

ZERO_TWO = Persona(
    "zero_two", "ZERO TWO", "♛",
    "zero two on the horn — darling, say the word",
    accent="#F472B6", ring="#EC4899", glow="#DB2777",
    soft="#FCE7F3", dim="#9D5C74")

PERSONAS = {"moonlight": MOONLIGHT, "zero_two": ZERO_TWO}

# §caption-variety: 2–4 lines per persona, rotated every CAPTION_MS so the
# dash core line breathes. Index 0 == the base caption (frozen goldens,
# first paint, and the offline line all use index 0 deterministically).
CAPTION_MS = 30_000
CAPTIONS: dict[str, list[str]] = {
    "moonlight": [
        "moonlight listening over the night array",
        "drifting between the stars, still hearing you",
        "quiet array, warm signal — keep talking",
        "night sky steady · every word lands",
    ],
    "zero_two": [
        "zero two on the horn — darling, say the word",
        "darling, the horns are warm and the sky is ours",
        "no monster tonight — just me, listening",
        "say it again. i like how you sound",
    ],
}


def caption_for(key: str, now: float | None = None) -> str:
    """Rotating caption line for a persona key. `now` injectable for tests;
    frozen mode (TUI4_FROZEN=1) and now=None always return line 0."""
    lines = CAPTIONS.get(key) or [PERSONAS[key].caption]
    if now is None or os.environ.get("TUI4_FROZEN") == "1":
        return lines[0]
    return lines[int(now // (CAPTION_MS / 1000)) % len(lines)]


class PersonaEngine:
    """Current persona + crossfade + persistence + engine notify."""

    def __init__(self):
        self.current: Persona = MOONLIGHT
        self._fade_from: Persona | None = None
        self._fade_t0 = 0.0
        self._subs: list = []

    def colors(self) -> Persona:
        if self._fade_from is not None:
            t = min(1.0, (time.monotonic() - self._fade_t0)
                    / (FADE_MS / 1000))
            if t >= 1.0:
                self._fade_from = None
                return self.current
            return self._fade_from.blended(self.current, t)
        return self.current

    def fading(self) -> bool:
        return self._fade_from is not None

    def subscribe(self, fn) -> None:
        self._subs.append(fn)

    def _emit(self) -> None:
        for fn in list(self._subs):
            try:
                fn(self.current)
            except Exception:
                pass

    def set(self, key: str, notify_engine: bool = True) -> bool:
        """Swap persona (150ms crossfade), persist, engine /config."""
        key = (key or "").strip().lower()
        if key in ("/z", "/zero", "/zerotwo", "zero", "zero_two"):
            key = "zero_two"
        elif key in ("/m", "/moonlight", "moonlight"):
            key = "moonlight"
        if key not in PERSONAS or key == self.current.key:
            return False
        self._fade_from = self.current
        self._fade_t0 = time.monotonic()
        self.current = PERSONAS[key]
        try:
            with open(PERSIST, "w") as f:
                json.dump({"persona": key, "ts": time.time()}, f)
        except OSError:
            pass
        if notify_engine:
            self._push_engine(key)
        self._emit()
        return True

    def toggle(self) -> str:
        other = "zero_two" if self.current.key == "moonlight" else "moonlight"
        self.set(other)
        return other

    @staticmethod
    def _push_engine(key: str) -> None:
        import urllib.request
        try:
            req = urllib.request.Request(
                "http://127.0.0.1:8760/config",
                data=json.dumps({"persona": key}).encode(),
                headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=2)
        except Exception:
            pass  # offline — persona still swaps locally

    def load_saved(self) -> None:
        try:
            with open(PERSIST) as f:
                key = json.load(f).get("persona")
            if key in PERSONAS:
                self.current = PERSONAS[key]
        except Exception:
            pass


PERSONA = PersonaEngine()
