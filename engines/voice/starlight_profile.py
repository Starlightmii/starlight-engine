"""Starlight Profile Learner — she learns her creator from his own words.

GOAL.md Workstream E: learn from his conversations, chats, life, goals, daily
work; predict what he wants.

Mines the Moonlight conversation log (conversations.jsonl) for self-disclosed
facts (name, home, likes, goals, projects), merges with curated knowledge
(favorite songs, timezone, hardware), and persists a profile JSON into the
Starlight Memories vault so it survives and compounds.

profile_prompt() returns a compact block injected into the LLM system prompt
so every reply is grounded in who Starlight really is.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import Counter
from datetime import datetime

logger = logging.getLogger("profile")

CONVO_LOG = os.path.expanduser("~/.hermes/moonlight-voice/conversations.jsonl")
FAVORITES = os.path.expanduser("~/.hermes/starlight_favorites.txt")
VAULT = os.path.expanduser("~/Documents/Starlight Memories")
PROFILE_PATH = os.path.join(VAULT, "Wiki", "starlight_profile.json")

# ── fact-extraction patterns (from his own utterances) ──
FACT_PATTERNS = [
    ("name",     re.compile(r"\bmy name is ([A-Za-z ]{2,25})\b", re.I)),
    ("home",     re.compile(r"\bi (?:live|am living|stay) in ([A-Za-z ]{2,30})\b", re.I)),
    ("likes",    re.compile(r"\bi (?:like|love|enjoy) ([A-Za-z0-9 ,&'-]{2,40})\b", re.I)),
    ("dislikes", re.compile(r"\bi (?:hate|dislike|don'?t like) ([A-Za-z0-9 ,&'-]{2,40})\b", re.I)),
    ("goal",     re.compile(r"\b(?:my goal|i want to|my dream) (?:is|to) ([A-Za-z0-9 ,&'-]{3,60})\b", re.I)),
    ("work",     re.compile(r"\bi (?:am working on|work on|built|made) ([A-Za-z0-9 ,&'-]{2,50})\b", re.I)),
    ("feeling",  re.compile(r"\bi (?:am|feel|feeling) (happy|sad|tired|excited|angry|stressed|lonely|bored|great|good|bad)\b", re.I)),
]

# Curated base knowledge (verified facts about Starlight)
BASE_PROFILE = {
    "name": "Starlight (Pankaj)",
    "role": "creator of Moonlight & Zero Two — the Starlight Engine",
    "home": "Jaipur, Rajasthan, India",
    "language": "English (bilingual Hindi/English ASR)",
    "hardware": "Lenovo LOQ, RTX 3050 6GB, Arch Linux + Hyprland",
    "loves": ["music", "building AI", "voice assistants", "Iron Man / JARVIS-level tech"],
    "communication": "ultra-concise, direct, act-first; hates slow replies",
    "music_taste": "The Weeknd, A.R. Rahman, B Praak, Anuv Jain, ROSÉ, dhruv, The Neighbourhood",
}


def _load_conversations(limit: int = 2000) -> list[dict]:
    turns = []
    if not os.path.exists(CONVO_LOG):
        return turns
    try:
        with open(CONVO_LOG, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    turns.append(json.loads(line))
                except Exception:
                    continue
    except Exception as e:
        logger.warning(f"profile: convo read failed: {e}")
    return turns[-limit:]


def _load_favorite_songs() -> list[str]:
    songs = []
    if not os.path.exists(FAVORITES):
        return songs
    try:
        with open(FAVORITES, "r", encoding="utf-8") as f:
            for line in f:
                m = re.match(r"^\d+\.\s+(.+?)\s*(?:\(\d+:\d+\))?\s*$", line.strip())
                if m:
                    songs.append(m.group(1))
    except Exception:
        pass
    return songs[:20]


def mine_profile() -> dict:
    """Extract facts from conversations + merge base knowledge."""
    turns = _load_conversations()
    facts: dict[str, Counter] = {k: Counter() for k, _, in FACT_PATTERNS}
    hour_counter: Counter = Counter()
    topic_counter: Counter = Counter()

    topic_kw = {
        "music": ["song", "music", "play", "spotify"],
        "system": ["cpu", "gpu", "ram", "battery", "wifi", "bluetooth", "service"],
        "time": ["time", "date", "clock"],
        "weather": ["weather", "temperature", "rain"],
        "ai/build": ["model", "agent", "hermes", "voice", "tts", "asr", "engine"],
        "files": ["file", "folder", "copy", "move", "delete"],
        "web": ["search", "youtube", "google", "website"],
        "love/persona": ["love", "zero two", "moonlight", "darling", "cute"],
    }

    for t in turns:
        user = (t.get("user") or "").strip()
        if not user:
            continue
        # facts from self-disclosure
        for key, pat in FACT_PATTERNS:
            for m in pat.finditer(user):
                val = m.group(1).strip().rstrip(".,!")
                if 2 <= len(val) <= 60:
                    facts[key][val] += 1
        # hour-of-day habits
        try:
            ts = float(t.get("ts", 0))
            if ts > 1_500_000_000:
                hour_counter[datetime.fromtimestamp(ts).hour] += 1
        except Exception:
            pass
        # topic habits
        low = user.lower()
        for topic, kws in topic_kw.items():
            if any(k in low for k in kws):
                topic_counter[topic] += 1

    profile = dict(BASE_PROFILE)
    # top mined facts (keep top 3 per category)
    mined = {}
    for key, counter in facts.items():
        top = [v for v, _ in counter.most_common(3)]
        if top:
            mined[key] = top
    profile["mined_facts"] = mined
    profile["favorite_songs"] = _load_favorite_songs()
    profile["active_hours"] = sorted(hour_counter, key=hour_counter.get, reverse=True)[:5]
    profile["top_topics"] = [t for t, _ in topic_counter.most_common(5)]
    profile["turns_analyzed"] = len(turns)
    profile["updated_ts"] = time.time()
    return profile


def save_profile(profile: dict) -> str:
    """Persist into the Starlight Memories vault (her long-term mind)."""
    try:
        os.makedirs(os.path.dirname(PROFILE_PATH), exist_ok=True)
        with open(PROFILE_PATH, "w", encoding="utf-8") as f:
            json.dump(profile, f, indent=2, ensure_ascii=False)
        return PROFILE_PATH
    except Exception as e:
        logger.warning(f"profile: save failed: {e}")
        return ""


def load_profile() -> dict:
    """Load saved profile, or mine a fresh one if missing/stale (>6h)."""
    try:
        if os.path.exists(PROFILE_PATH):
            with open(PROFILE_PATH, "r", encoding="utf-8") as f:
                p = json.load(f)
            if time.time() - p.get("updated_ts", 0) < 6 * 3600:
                return p
    except Exception:
        pass
    p = mine_profile()
    save_profile(p)
    return p


def profile_prompt() -> str:
    """Compact block for the LLM system prompt — who Starlight is."""
    p = load_profile()
    lines = [
        "ABOUT STARLIGHT (your creator — know him deeply):",
        f"- {p.get('name','Starlight')}, {p.get('role','your creator')}. Home: {p.get('home','Jaipur')}.",
        f"- Style: {p.get('communication','concise, direct')}.",
        f"- Loves: {', '.join(p.get('loves',[]))}.",
        f"- Music taste: {p.get('music_taste','')}.",
    ]
    topics = p.get("top_topics")
    if topics:
        lines.append(f"- He mostly talks about: {', '.join(topics)}.")
    hours = p.get("active_hours")
    if hours:
        lines.append(f"- Usually active around hours: {', '.join(str(h) for h in hours)} (24h).")
    mined = p.get("mined_facts", {})
    if mined.get("goal"):
        lines.append(f"- His goals (in his words): {'; '.join(mined['goal'][:2])}.")
    if mined.get("work"):
        lines.append(f"- Working on (in his words): {'; '.join(mined['work'][:2])}.")
    songs = p.get("favorite_songs", [])
    if songs:
        lines.append(f"- Favorite songs include: {'; '.join(songs[:4])}.")
    lines.append("Use this to understand him, anticipate his needs, and reply smartly — but never recite it unprompted.")
    return "\n".join(lines)


if __name__ == "__main__":
    prof = mine_profile()
    path = save_profile(prof)
    print(f"saved -> {path}")
    print(json.dumps({k: v for k, v in prof.items() if k != "favorite_songs"}, indent=2)[:800])
    print("\n--- prompt block ---")
    print(profile_prompt())
