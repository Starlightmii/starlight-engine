"""Evolution — the engine grows from its environment (GOAL.md Workstream M).

"make engine like this can grow in this env... evolve or grow in nature
according to environment."

The environment is Starlight's real speech. Growth = tool coverage.

Mechanism:
  1. record_miss(text)  — every request no tool could handle is logged.
  2. mine_misses()      — cluster misses by keyword, find recurring intents
                          that DESERVE a new tool (frequency >= threshold).
  3. growth_report()    — coverage stats + top unmet intents ("what to learn
                          next"), persisted so growth compounds across restarts.
  4. mark_learned(intent) — when a new tool ships for an intent, mark it so it
                          stops surfacing.

All state persists to the vault so her growth is never lost.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter

VAULT = "/home/starlight/Documents/Starlight Memories"
EVO_PATH = os.path.join(VAULT, "Wiki", "evolution.json")
MISS_LOG = os.path.join(VAULT, "Wiki", "tool_misses.jsonl")

# Words too generic to define an intent on their own
_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "do", "does", "did", "can",
    "could", "would", "should", "will", "to", "of", "in", "on", "for", "and",
    "or", "me", "my", "i", "you", "it", "this", "that", "what", "how", "why",
    "when", "where", "who", "please", "now", "just", "get", "make", "tell",
    "show", "give", "want", "need", "hey", "moonlight", "zero", "two",
    # benchmark artifacts ("say hi in one word" runs every bench) — never
    # real intents
    "say", "one", "word", "hi", "hello", "test",
    # overheard-speech fragments / fillers
    "which", "right", "point", "well", "mean",
}

MIN_WORD_LEN = 3
LEARN_THRESHOLD = 3  # an intent recurring >= 3 times deserves a tool

# ── Miss classification: tool-worthy vs conversational noise ────────────────
# Laughter, fillers, and tiny fragments are NOT unmet tool intents — they're
# conversational turns the LLM handles. Counting them as misses poisons the
# growth signal (and the coverage stat). Keep the signal honest.

import re as _re

_LAUGH_RE = _re.compile(
    r"\b(ha(ha)+|lol|lmao|rofl|hehe+|xd|lul+|hahaha+)\b|(^|\s)(😂|🤣)",
    _re.IGNORECASE,
)
_FILLER_WORDS = {
    "yeah", "yep", "nope", "okay", "ok", "yes", "no", "wow", "omg", "nice",
    "cool", "great", "awesome", "thanks", "thank", "good", "bad", "cute",
    "really", "very", "so", "too", "hmm", "huh", "oh", "ah", "well",
}


def is_conversational(text: str) -> bool:
    """True if this text is chit-chat/laughter/filler, not a tool-worthy request."""
    t = (text or "").strip()
    if not t:
        return True
    if _LAUGH_RE.search(t):
        return True
    words = [w for w in _re.findall(r"[a-z']+", t.lower()) if len(w) >= 2]
    if not words:
        return True  # no latin words at all (pure fragment/emoji)
    if len(words) <= 2 and all(w in _FILLER_WORDS for w in words):
        return True
    # all-same-char runs ("aaaa", "hhhh")
    stripped = _re.sub(r"[^a-z]", "", t.lower())
    if stripped and len(set(stripped)) <= 2 and len(stripped) >= 4:
        return True
    return False


def record_miss(text: str) -> None:
    """Log a request that no tool handled (the raw material of growth)."""
    text = (text or "").strip()
    if not text or len(text) < 4:
        return
    try:
        os.makedirs(os.path.dirname(MISS_LOG), exist_ok=True)
        with open(MISS_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "t": time.time(),
                "text": text[:200],
                "kind": "chat" if is_conversational(text) else "tool",
            }) + "\n")
    except Exception:
        pass


def _keywords(text: str) -> list[str]:
    words = re.findall(r"[a-z]{%d,}" % MIN_WORD_LEN, text.lower())
    return [w for w in words if w not in _STOP]


def _load_state() -> dict:
    try:
        with open(EVO_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"learned": [], "total_requests": 0, "tool_hits": 0, "misses": 0}


def _save_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(EVO_PATH), exist_ok=True)
        with open(EVO_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=1)
    except Exception:
        pass


def record_hit() -> None:
    """A tool handled the request — coverage grew."""
    s = _load_state()
    s["total_requests"] = s.get("total_requests", 0) + 1
    s["tool_hits"] = s.get("tool_hits", 0) + 1
    _save_state(s)


def record_miss_counted(text: str) -> None:
    record_miss(text)
    s = _load_state()
    s["total_requests"] = s.get("total_requests", 0) + 1
    # Only tool-worthy misses count against coverage — laughter/chit-chat is
    # the LLM's job, not a tool gap.
    if not is_conversational(text):
        s["misses"] = s.get("misses", 0) + 1
    else:
        s["chat_misses"] = s.get("chat_misses", 0) + 1
    _save_state(s)


def mine_misses(limit: int = 200) -> list[tuple[str, int]]:
    """Cluster recent TOOL-WORTHY misses by keyword; return (keyword, count) desc."""
    counts: Counter = Counter()
    try:
        with open(MISS_LOG, encoding="utf-8") as f:
            lines = f.readlines()[-limit * 3:]
    except Exception:
        return []
    seen = 0
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("kind", "tool") != "tool":
            continue  # skip laughter/chit-chat — not growth material
        text = rec.get("text", "")
        for kw in _keywords(text):
            counts[kw] += 1
        seen += 1
        if seen >= limit:
            break
    return counts.most_common()


def growth_report() -> dict:
    """Coverage stats + top unmet intents = what to learn next."""
    s = _load_state()
    learned = set(s.get("learned", []))
    ranked = [(kw, n) for kw, n in mine_misses() if kw not in learned]
    unmet = [(kw, n) for kw, n in ranked if n >= LEARN_THRESHOLD]
    total = s.get("total_requests", 0)
    hits = s.get("tool_hits", 0)
    chat = s.get("chat_misses", 0)
    # Honest coverage: tool-worthy requests only (chit-chat is the LLM's job).
    toolworthy = max(total - chat, 0)
    coverage = round(100 * hits / toolworthy, 1) if toolworthy else 0.0
    return {
        "total_requests": total,
        "tool_hits": hits,
        "misses": s.get("misses", 0),
        "chat_turns": chat,
        "toolworthy_requests": toolworthy,
        "coverage_pct": coverage,
        "learned_count": len(learned),
        "unmet_intents": unmet[:8],
        "top_misses": ranked[:8],
    }


def mark_learned(intent: str) -> None:
    """A new tool now covers this intent — stop surfacing it."""
    s = _load_state()
    learned = set(s.get("learned", []))
    learned.add(intent.lower().strip())
    s["learned"] = sorted(learned)
    _save_state(s)


def growth_summary() -> str:
    """Spoken one-liner about her growth."""
    g = growth_report()
    parts = [
        f"I've handled {g['total_requests']} requests and my tools covered "
        f"{g['coverage_pct']}% of them."
    ]
    if g["unmet_intents"]:
        top = ", ".join(kw for kw, _ in g["unmet_intents"][:3])
        parts.append(f"To grow, I should learn tools for: {top}.")
    else:
        parts.append("No recurring gaps right now — I'm keeping up.")
    return " ".join(parts)


if __name__ == "__main__":
    print(json.dumps(growth_report(), indent=1))
    print("SUMMARY:", growth_summary())
