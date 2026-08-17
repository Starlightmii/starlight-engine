"""Persona auto-select — pick Moonlight vs Zero Two from context/mood.

GOAL.md Workstream: "Persona auto-select from context/mood."

The two characters:
  moonlight — gentle, caring, soft, soothing. Best for comfort, calm, tasks,
              sad/angry moments (she steadies him).
  zero_two  — energetic, playful, confident, flirty, calls him 'darling'.
              Best for happy, funny, flirty, high-energy playful moments.

Design constraints:
  * Each persona maps to a different TTS voice (moonlight->qiqi, zero_two->mi),
    and swapping voices costs VRAM. So we do NOT flap between personas every
    turn — a cooldown gates switches, and explicit wake-word choice always wins.
  * Deterministic + zero-latency (regex/keyword), never an LLM call.

auto_persona(text, current, explicit_lock) -> dict with:
    persona   : the recommended persona
    reason    : short human reason
    confidence: 0.0-1.0
    switch    : bool — whether this differs from `current`
"""
from __future__ import annotations

import re
import time
import logging

logger = logging.getLogger("persona_select")

PERSONAS = ("moonlight", "zero_two")

# Cooldown: don't auto-switch more than once per this many seconds.
SWITCH_COOLDOWN_S = 120.0
_last_switch = {"ts": 0.0, "to": None}

# ── Explicit persona mentions (highest priority) ─────────
_EXPLICIT = {
    "zero_two": [r"\bzero\s*two\b", r"\b002\b", r"\bzero\b"],
    "moonlight": [r"\bmoonlight\b", r"\bmoon\s*light\b"],
}
_EXPLICIT_C = {p: [re.compile(x, re.I) for x in pats] for p, pats in _EXPLICIT.items()}

# ── Tone / keyword signals ───────────────────────────────
# Playful/flirty/energetic cues lean Zero Two.
_ZT_CUES = [
    r"\bflirt", r"\bnaughty\b", r"\bhorny\b", r"\bseduce", r"\bkiss\b",
    r"\bdarling\b", r"\bplayful\b", r"\bhaha+", r"\bhehe+", r"\blol\b",
    r"\bjoke\b", r"\bfunny\b", r"\btease\b", r"\bexcited\b", r"\bwoohoo\b",
    r"\byay\b", r"\bparty\b", r"\bdance\b", r"\bromantic\b", r"\blove me\b",
]
# Comfort/calm/task cues lean Moonlight.
_ML_CUES = [
    r"\bsad\b", r"\bupset\b", r"\bcrying\b", r"\blonely\b", r"\btired\b",
    r"\bexhaust\b", r"\bawful\b", r"\bhurt\b", r"\bmiss you\b", r"\bcomfort\b",
    r"\bcalm\b", r"\bsoothe\b", r"\brelax\b", r"\bhelp me\b", r"\bexplain\b",
    r"\bwhat is\b", r"\bhow do\b", r"\bwhy\b", r"\bfix\b", r"\berror\b",
    r"\bwork\b", r"\bcode\b", r"\bbuild\b", r"\bcheck\b", r"\bstatus\b",
]
_ZT_C = [re.compile(p, re.I) for p in _ZT_CUES]
_ML_C = [re.compile(p, re.I) for p in _ML_CUES]


def _score(cues, text: str) -> int:
    return sum(1 for c in cues if c.search(text))


def auto_persona(text: str, current: str = "moonlight",
                 explicit_lock: bool = False) -> dict:
    """Recommend a persona for this turn.

    explicit_lock=True means Starlight explicitly chose via wake word this
    session — we respect it and never auto-switch.
    """
    text = (text or "").strip()
    low = text.lower()
    if current not in PERSONAS:
        current = "moonlight"

    # 1) Explicit mention always wins.
    for p, pats in _EXPLICIT_C.items():
        if any(x.search(low) for x in pats):
            return {"persona": p, "reason": f"you named {p}",
                    "confidence": 1.0, "switch": p != current}

    # 2) Respect an explicit wake-word lock.
    if explicit_lock:
        return {"persona": current, "reason": "locked by your choice",
                "confidence": 1.0, "switch": False}

    # 3) Tone/keyword scoring.
    zt = _score(_ZT_C, low)
    ml = _score(_ML_C, low)

    # Default stays Moonlight unless Zero Two cues clearly dominate.
    recommended = current
    reason = "steady default"
    confidence = 0.5
    if zt >= 2 and zt > ml:
        recommended = "zero_two"
        reason = "playful/flirty energy"
        confidence = min(1.0, 0.5 + 0.15 * zt)
    elif ml >= 2 and ml > zt:
        recommended = "moonlight"
        reason = "comfort/calm/task"
        confidence = min(1.0, 0.5 + 0.15 * ml)

    switch = recommended != current

    # 4) Anti-flap cooldown: suppress rapid back-and-forth switches.
    if switch:
        now = time.time()
        if now - _last_switch["ts"] < SWITCH_COOLDOWN_S and _last_switch["to"] == current:
            # We just switched TO current recently; don't bounce back yet.
            return {"persona": current, "reason": "cooldown (no flapping)",
                    "confidence": 0.4, "switch": False}

    return {"persona": recommended, "reason": reason,
            "confidence": round(confidence, 2), "switch": switch}


def note_switch(to: str):
    """Record that an auto-switch actually happened (arms the cooldown)."""
    _last_switch["ts"] = time.time()
    _last_switch["to"] = to


if __name__ == "__main__":
    cases = [
        ("hey zero two, be flirty with me", "moonlight"),
        ("moonlight, I'm feeling really sad tonight", "zero_two"),
        ("hahaha that's so funny, lol", "moonlight"),
        ("can you help me fix this code error", "zero_two"),
        ("I'm so tired and exhausted", "moonlight"),
        ("kiss me darling, hehe", "moonlight"),
        ("what is the weather", "moonlight"),
    ]
    for text, cur in cases:
        r = auto_persona(text, cur)
        print(f"[{cur:>9}] '{text[:40]}' -> {r['persona']:>9} "
              f"({r['reason']}, conf {r['confidence']}, switch={r['switch']})")
