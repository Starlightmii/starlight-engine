"""Prediction engine — Moonlight anticipates what Starlight wants next.

GOAL.md Workstream E: "well knowledge about starlight, can predict what he
want to do or ask."

Combines three signals:
  1. HABITS  — his mined profile (active hours, top topics, favorite songs).
  2. RECENCY — what he just asked (conversation log tail); sequences repeat.
  3. CONTEXT — time of day, battery, music playing, day of week.

predict() returns a ranked list of likely next intents with a short reason.
suggest() returns ONE spoken-ready suggestion (or None if nothing confident).

Pure Python, no LLM needed — instant.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import Counter
from datetime import datetime

logger = logging.getLogger("predict")

CONVO_LOG = os.path.expanduser("~/.hermes/moonlight-voice/conversations.jsonl")
PROFILE_PATH = os.path.expanduser("~/Documents/Starlight Memories/Wiki/starlight_profile.json")

# Map a topic -> a concrete likely request + spoken suggestion
TOPIC_SUGGESTIONS = {
    "time":       ("time", "Want me to tell you the time?"),
    "weather":    ("weather", "Want the weather for Jaipur?"),
    "music":      ("spotify_play", "Want me to put on some music?"),
    "system":     ("gpu", "Want a quick system health check?"),
    "ai/build":   ("agent", "Working on the engine again? I can help build."),
    "files":      ("files", "Need me to look at your files?"),
    "web":        ("web_search", "Want me to search something for you?"),
    "love/persona": ("mood", "Feeling like some company? I'm right here."),
}

# Simple keyword -> topic for classifying his last utterance
TOPIC_KEYWORDS = {
    "time": ["time", "date", "clock"],
    "weather": ["weather", "temperature", "rain", "hot", "cold"],
    "music": ["song", "music", "play", "spotify", "pause", "next"],
    "system": ["cpu", "gpu", "ram", "battery", "wifi", "bluetooth", "service", "disk", "charger"],
    "ai/build": ["model", "agent", "hermes", "voice", "tts", "asr", "engine", "build", "code"],
    "files": ["file", "folder", "copy", "move", "delete", "rename"],
    "web": ["search", "youtube", "google", "website", "open"],
    "love/persona": ["love", "zero two", "moonlight", "darling", "cute", "miss you"],
}


def _load_profile() -> dict:
    try:
        with open(PROFILE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _recent_turns(n: int = 12) -> list[str]:
    """Last n user utterances (newest last)."""
    if not os.path.exists(CONVO_LOG):
        return []
    turns = []
    try:
        with open(CONVO_LOG, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                    u = (d.get("user") or "").strip()
                    if u:
                        turns.append(u)
                except Exception:
                    continue
    except Exception:
        return []
    return turns[-n:]


def _classify(text: str) -> str | None:
    low = text.lower()
    for topic, kws in TOPIC_KEYWORDS.items():
        if any(k in low for k in kws):
            return topic
    return None


def predict() -> list[dict]:
    """Return ranked predictions: [{topic, intent, suggestion, reason, score}]."""
    profile = _load_profile()
    now = datetime.now()
    hour = now.hour
    recent = _recent_turns()

    scores: Counter = Counter()
    reasons: dict[str, str] = {}

    # Signal 1: recent-sequence — what topics did he just touch?
    recent_topics = [_classify(t) for t in recent[-5:]]
    recent_topics = [t for t in recent_topics if t]
    for i, t in enumerate(reversed(recent_topics)):
        w = 3.0 - i * 0.5  # most recent weighs most
        scores[t] += max(w, 0.5)
        reasons.setdefault(t, "you were just talking about this")

    # Signal 2: habit — his all-time top topics
    for rank, t in enumerate(profile.get("top_topics", [])):
        scores[t] += 2.0 - rank * 0.3
        reasons.setdefault(t, "it's one of your usual topics")

    # Signal 3: time-of-day context
    if hour in profile.get("active_hours", []):
        # He's in his usual active window → building/AI talk likely
        scores["ai/build"] += 1.5
        reasons.setdefault("ai/build", "this is your usual building hour")
    if 6 <= hour < 11:
        scores["weather"] += 1.0
        reasons.setdefault("weather", "morning — weather check is common")
    if 22 <= hour or hour < 5:
        scores["music"] += 1.0
        reasons.setdefault("music", "late night — you often like music now")

    # Build ranked result
    out = []
    for topic, score in scores.most_common(5):
        intent, suggestion = TOPIC_SUGGESTIONS.get(topic, (topic, ""))
        if not suggestion:
            continue
        out.append({
            "topic": topic,
            "intent": intent,
            "suggestion": suggestion,
            "reason": reasons.get(topic, ""),
            "score": round(score, 2),
        })
    return out


def suggest(min_score: float = 2.0) -> str | None:
    """ONE spoken-ready suggestion, or None if not confident enough."""
    preds = predict()
    if not preds:
        return None
    top = preds[0]
    if top["score"] < min_score:
        return None
    return top["suggestion"]


def predict_for_prompt() -> str:
    """Compact block for the LLM prompt so replies can anticipate him."""
    preds = predict()[:3]
    if not preds:
        return ""
    lines = ["He is likely to ask about next (anticipate, don't force):"]
    for p in preds:
        lines.append(f"- {p['topic']} ({p['reason']})")
    return "\n".join(lines)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    for p in predict():
        print(f"[{p['score']:>5}] {p['topic']:<14} -> {p['suggestion']}  ({p['reason']})")
    print("\nsuggest():", suggest())
