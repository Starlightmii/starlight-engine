#!/usr/bin/env python3
"""Backchannel manager + emotion engine (spec §12, §13).

Decides when to play a short pre-recorded acknowledgement (haan/hmm/theekhai/
samjha/hansi) and maps an emotion label to a speaking style for TTS.

Input (stdin JSON or args): {"transcript": "...", "emotion": "neutral", "context": "..."}
Output JSON: {"play_clip": "haan"|null, "emotion": "neutral", "tts_hint": "..."}

Rules (spec §12):
  - only at natural pauses, sparse (never more than ~1 per 10s of talk)
  - never interrupt the user's content
  - no backchannels for the assistant's own replies

Emotion labels (spec §13): calm, neutral, cheerful, amused, focused, empathetic,
excited, apologetic, surprised, laughing, whisper-like, urgent.
"""

import json
import re
import sys

BACKCHANNEL_DIR = "/home/starlight/.hermes/moonlight-tts/backchannels"

# Context → clip mapping (spec §12 examples)
CLIP_RULES = [
    # user shares frustration → calm empathetic tone, no clip needed
    (r"\b(?:frustrat|annoy|angry|upset|sad|tired|exhausted|stuck)\b", "hmm"),
    (r"\b(?:good idea|great idea|nice|awesome|amazing|love it|perfect)\b", "hansi"),
    (r"\b(?:understood|got it|gotcha|okay|ok)\b", "samjha"),
    (r"\b(?:plan|planning|schedule|steps|roadmap|approach)\b", "hmm"),
    (r"\b(?:okay|theek|fine|alright)\b", "haan"),
]

# Emotion → TTS hint (style guidance appended to synth requests)
EMOTION_HINTS = {
    "calm": "calm, steady pace",
    "neutral": "neutral, natural",
    "cheerful": "cheerful, bright",
    "amused": "light, amused",
    "focused": "focused, concise",
    "empathetic": "warm, empathetic, gentle",
    "excited": "excited, energetic",
    "apologetic": "apologetic, soft",
    "surprised": "surprised",
    "laughing": "laughing lightly between words",
    "whisper-like": "whisper-like, quiet",
    "urgent": "urgent, faster, direct",
}

COOLDOWN_S = 10.0
_last_clip_at = 0.0


def decide(data: dict) -> dict:
    global _last_clip_at
    import time
    transcript = (data.get("transcript") or "").strip()
    emotion = (data.get("emotion") or "neutral").lower()
    if emotion not in EMOTION_HINTS:
        emotion = "neutral"

    play_clip = None
    if transcript:
        now = time.monotonic()
        if now - _last_clip_at >= COOLDOWN_S:
            for pattern, clip in CLIP_RULES:
                if re.search(pattern, transcript, re.I):
                    play_clip = clip
                    _last_clip_at = now
                    break

    return {
        "play_clip": play_clip,
        "emotion": emotion,
        "tts_hint": EMOTION_HINTS.get(emotion, "neutral, natural"),
        "clip_path": f"{BACKCHANNEL_DIR}/{play_clip}.wav" if play_clip else None,
    }


if __name__ == '__main__':
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    if not raw and len(sys.argv) > 1:
        raw = sys.argv[1]
    try:
        data = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        data = {"transcript": raw}
    print(json.dumps(decide(data)))
