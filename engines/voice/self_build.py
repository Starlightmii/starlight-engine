"""Self-build — the engine designs its own growth (GOAL.md Workstream L).

"Engine can build itself → never die."

Safe, human-gated self-improvement:
  1. Reads unmet intents from evolution.growth_report() (recurring requests
     no tool could handle).
  2. For each, DRAFTS a tool proposal — name, trigger phrases, what it should
     do, and a sketch of the implementation approach.
  3. Appends new proposals to Wiki/self_build_proposals.md in the vault
     (deduped), so her growth plan persists and compounds.
  4. NEVER auto-deploys generated code. Proposals are for Starlight (or the
     supervised build loop) to review and implement. This keeps self-build
     real but safe.

Stdlib only.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

VAULT = Path("/home/starlight/Documents/Starlight Memories")
PROPOSALS = VAULT / "Wiki" / "self_build_proposals.md"

# Map common unmet-intent keywords to a sensible tool design. This is the
# "seed knowledge" for self-build — she knows HOW to build these categories.
_DESIGN_HINTS = {
    "music": ("music tool", "play/search/queue songs via Spotify MPRIS",
              ["play", "song", "music", "queue"]),
    "file": ("file tool", "find/copy/move/summarize local files",
             ["find the file", "copy", "move", "where is"]),
    "web": ("web tool", "search the web / fetch + summarize a page",
            ["search for", "look up online", "what's on the web"]),
    "timer": ("timer/alarm tool", "set a countdown or reminder",
              ["set a timer", "remind me", "alarm", "in N minutes"]),
    "note": ("note tool", "save a quick note to the vault",
             ["remember that", "note to self", "write down"]),
    "calendar": ("calendar tool", "read/add events via gws CLI",
                 ["schedule", "meeting", "calendar", "event"]),
    "email": ("email tool", "check/send mail via himalaya",
              ["check my email", "send an email", "inbox"]),
    "news": ("news tool", "fetch headlines for a topic",
             ["news about", "headlines", "what's happening"]),
    "translate": ("translate tool", "translate text between languages",
                  ["translate", "how do you say"]),
    "wifi": ("network tool", "scan wifi / show connection details",
             ["wifi", "network", "connected to"]),
    "bluetooth": ("bluetooth tool", "list/pair bluetooth devices",
                  ["bluetooth", "pair", "devices"]),
    "screenshot": ("screenshot tool", "capture the screen / a window",
                   ["screenshot", "capture the screen", "take a picture of"]),
}


# Words too generic / noisy to ever be a real tool intent. Laughter, filler,
# benchmark artifacts, and single generic words must NOT become proposals.
_NOISE = {
    # laughter / filler
    "hahaha", "haha", "lol", "lmao", "hehe", "hehehe", "funny", "hilarious",
    "haha", "rofl", "xd", "lul",
    # generic single words
    "one", "two", "three", "the", "and", "you", "are", "that", "this", "it",
    "so", "too", "very", "really", "just", "now", "here", "there", "okay",
    "ok", "yes", "no", "yeah", "yep", "nope", "please", "thanks", "thank",
    "good", "bad", "nice", "cool", "great", "awesome", "wow", "omg",
    # persona / self words
    "moonlight", "zero", "starlight", "darling", "love", "cute",
    # benchmark/test artifacts
    "word", "say", "hi", "hello", "hey", "test",
    # question words / function words — never a tool intent on their own
    "which", "what", "when", "where", "who", "whom", "whose", "why", "how",
    "can", "could", "will", "would", "should", "do", "does", "did", "is",
    "was", "were", "been", "have", "has", "had", "with", "from", "into",
    "about", "your", "mine", "ours", "theirs", "some", "any", "all", "each",
}


def _slug(kw: str) -> str:
    return kw.strip().lower().replace(" ", "_")


def _is_noise(kw: str) -> bool:
    """True if this keyword is laughter/filler/too-generic to be a real intent."""
    k = kw.strip().lower()
    if not k or len(k) < 3:
        return True
    if k in _NOISE:
        return True
    # all-same-char laughter ("aaaa", "hhhh")
    if len(set(k)) <= 2 and len(k) >= 3:
        return True
    return False


def load_existing() -> "set[str]":
    """Return slugs of intents already proposed (for dedupe)."""
    if not PROPOSALS.exists():
        return set()
    slugs = set()
    for line in PROPOSALS.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            # "## <slug> — <title>"
            slug = line[3:].split(" — ")[0].strip()
            slugs.add(slug)
    return slugs


def draft_proposal(kw: str, count: int) -> "dict | None":
    """Draft a tool proposal for one unmet intent keyword."""
    kw_l = kw.lower()
    hint = None
    for key, design in _DESIGN_HINTS.items():
        if key in kw_l or kw_l in key:
            hint = design
            break
    title, what, triggers = hint or (
        f"{kw_l} tool",
        f"handle requests about '{kw_l}' (currently unhandled)",
        [kw_l],
    )
    return {
        "slug": _slug(kw),
        "intent": kw,
        "seen": count,
        "title": title,
        "what": what,
        "triggers": triggers,
        "drafted": time.strftime("%Y-%m-%d %H:%M"),
    }


def propose(max_new: int = 5) -> "list[dict]":
    """Draft proposals for the top unmet intents; append new ones to the vault."""
    try:
        import evolution
        g = evolution.growth_report()
    except Exception:
        return []
    unmet = g.get("unmet_intents") or g.get("top_misses") or []
    if not unmet:
        return []

    existing = load_existing()
    fresh = []
    for kw, count in unmet:
        if _is_noise(kw):
            continue
        slug = _slug(kw)
        if slug in existing:
            continue
        p = draft_proposal(kw, count)
        if p:
            fresh.append(p)
        if len(fresh) >= max_new:
            break

    if fresh:
        lines = []
        if not PROPOSALS.exists():
            lines.append("# Self-Build Proposals\n")
            lines.append("> The engine drafts its own growth here. Each proposal is an\n"
                         "> unmet intent + a tool design. Review, then implement.\n"
                         "> NEVER auto-deployed — human-gated.\n")
        for p in fresh:
            lines.append(f"\n## {p['slug']} — {p['title']}\n")
            lines.append(f"- **Intent:** {p['intent']} (seen {p['seen']}x)\n")
            lines.append(f"- **Should:** {p['what']}\n")
            lines.append(f"- **Triggers:** {', '.join(p['triggers'])}\n")
            lines.append(f"- **Drafted:** {p['drafted']}\n")
            lines.append("- **Status:** proposed\n")
        try:
            with open(PROPOSALS, "a", encoding="utf-8") as f:
                f.writelines(lines)
        except Exception:
            pass
    return fresh


def proposal_report() -> str:
    """Spoken summary of her self-build backlog (voice tool)."""
    try:
        if not PROPOSALS.exists():
            return "I haven't drafted any self-build proposals yet. As I hit requests I can't handle, I'll design tools for them."
        existing = load_existing()
        n = len(existing)
        return (f"I have {n} tool proposal{'s' if n != 1 else ''} drafted for things "
                f"I can't do yet. They're saved in my vault for you to review — "
                f"say 'show proposals' and I'll list them.")
    except Exception as e:
        return f"I couldn't read my proposals: {e}"


def list_proposals() -> str:
    """List current proposals (voice tool 'show proposals')."""
    try:
        if not PROPOSALS.exists():
            return "No proposals yet."
        out = []
        for line in PROPOSALS.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                out.append(line[3:].strip())
        if not out:
            return "No proposals yet."
        return "Here's what I want to build:\n" + "\n".join(f"- {o}" for o in out[-10:])
    except Exception as e:
        return f"I couldn't list my proposals: {e}"


if __name__ == "__main__":
    fresh = propose()
    print(f"Drafted {len(fresh)} new proposals:")
    for p in fresh:
        print(f"  - {p['slug']}: {p['what']}")
    print("\nREPORT:", proposal_report())
    print("\n", list_proposals())
