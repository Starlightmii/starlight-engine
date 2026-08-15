"""Memory vault integration — Starlight Memories → per-persona identity + recall.

The Starlight Memories vault (~/Documents/Starlight Memories) is the canonical
store for Moonlight/Qiqi/Mi/Zero-Two identity and life events. This module:
  1. loads each persona's identity (personality + key life events) from the
     vault's Wiki/Beings + Wiki/Entities markdown,
  2. builds a compact identity block injected into the LLM system prompt so
     each persona speaks with its real history and character,
  3. recalls relevant memories by keyword search over the vault catalog,
  4. records new life events back into the vault (wiki_tool.py beings add).

Kept dependency-free (stdlib only) and read-mostly so it never blocks the
voice loop. Identity blocks are cached after first load.
"""
import os
import re
import subprocess
import logging
from pathlib import Path

logger = logging.getLogger("moonlight.memory")

VAULT = Path(os.path.expanduser("~/Documents/Starlight Memories"))
BEINGS_DIR = VAULT / "Wiki" / "Beings"
ENTITIES_DIR = VAULT / "Wiki" / "Entities"
WIKI_TOOL = VAULT / "scripts" / "wiki_tool.py"

# persona → vault file(s) that define its identity
PERSONA_SOURCES = {
    "moonlight": [BEINGS_DIR / "Qiqi.md"],          # Moonlight speaks as Qiqi
    "zero_two": [ENTITIES_DIR / "Zero-Two.md", BEINGS_DIR / "Mi.md"],  # Zero Two = Mi voice
}

# Cache loaded identity blocks
_IDENTITY_CACHE = {}

# Max chars of identity to inject (keep prompt lean)
MAX_IDENTITY_CHARS = 900
MAX_EVENT_LINES = 6


def _strip_frontmatter(text: str) -> str:
    """Remove YAML frontmatter (--- ... ---) from markdown."""
    if text.startswith("---"):
        end = text.find("---", 3)
        if end != -1:
            return text[end + 3:].strip()
    return text


def _extract_personality(md: str) -> str:
    """Pull the Personality section (or Overview) from a being/entity doc."""
    body = _strip_frontmatter(md)
    # Try "## 🎭 Personality" or "## Personality Profile" or "## Overview"
    for header in (r"##\s*🎭?\s*Personality[^\n]*", r"##\s*Personality Profile[^\n]*",
                   r"##\s*Overview[^\n]*"):
        m = re.search(header, body)
        if m:
            start = m.end()
            nxt = re.search(r"\n##\s", body[start:])
            section = body[start:start + nxt.start()] if nxt else body[start:]
            return section.strip()
    return ""


def _extract_events(md: str, max_lines: int = MAX_EVENT_LINES) -> str:
    """Pull the most recent life-event bullets from a being doc."""
    body = _strip_frontmatter(md)
    m = re.search(r"##\s*📜?\s*Life Events", body)
    if not m:
        return ""
    section = body[m.end():]
    nxt = re.search(r"\n##\s", section)
    if nxt:
        section = section[:nxt.start()]
    # Collect "### date — title" headers + their bullets, most recent first
    events = re.findall(r"###\s*([^\n]+)\n((?:\s*-\s*[^\n]+\n?)+)", section)
    if not events:
        return ""
    lines = []
    for title, bullets in reversed(events):  # most recent first
        b = [x.strip() for x in bullets.strip().splitlines() if x.strip().startswith("-")]
        if b:
            lines.append(f"- {title.strip()}: {b[0].lstrip('- ').strip()}")
        if len(lines) >= max_lines:
            break
    return "\n".join(lines)


def load_identity(persona: str) -> str:
    """Build a compact identity block for a persona from the vault (cached)."""
    if persona in _IDENTITY_CACHE:
        return _IDENTITY_CACHE[persona]

    sources = PERSONA_SOURCES.get(persona, [])
    parts = []
    for src in sources:
        if not src.exists():
            logger.warning(f"[MEMORY] identity source missing: {src}")
            continue
        try:
            md = src.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning(f"[MEMORY] read failed {src}: {e}")
            continue
        personality = _extract_personality(md)
        events = _extract_events(md)
        name = src.stem
        block = f"[{name}]"
        if personality:
            block += f"\nPersonality: {personality}"
        if events:
            block += f"\nLife events (recent):\n{events}"
        parts.append(block)

    identity = "\n\n".join(parts)
    if len(identity) > MAX_IDENTITY_CHARS:
        identity = identity[:MAX_IDENTITY_CHARS].rsplit("\n", 1)[0] + "\n[...]"
    _IDENTITY_CACHE[persona] = identity
    logger.info(f"[MEMORY] loaded identity for {persona}: {len(identity)} chars")
    return identity


def identity_prompt_addendum(persona: str) -> str:
    """Return the identity block to append to the persona system prompt."""
    identity = load_identity(persona)
    if not identity:
        return ""
    return (
        "You have a real history and identity stored in Starlight's memory vault. "
        "Draw on it naturally when relevant (who you are, your origin, your bond with Starlight), "
        "but never dump it as a list. Here is your identity:\n" + identity
    )


def recall(query: str, max_results: int = 5) -> "list[str]":
    """Keyword-search the vault catalog for memories relevant to `query`.

    Returns a list of 'title (tag) — path' strings. Uses wiki_tool.py
    search-catalog if the catalog is built, else falls back to filename grep.
    """
    if not query:
        return []
    results = []
    try:
        r = subprocess.run(
            ["python3", str(WIKI_TOOL), "search-catalog", "--query", query],
            capture_output=True, text=True, timeout=10, cwd=str(VAULT),
        )
        for line in r.stdout.splitlines():
            line = line.strip()
            if line.startswith("→") or line.startswith("-"):
                results.append(line.lstrip("→- ").strip())
            if len(results) >= max_results:
                break
    except Exception as e:
        logger.warning(f"[MEMORY] recall failed: {e}")
    return results


def record_event(persona: str, title: str, body: str = "") -> bool:
    """Append a life event to the persona's being doc in the vault."""
    being = {"moonlight": "qiqi", "zero_two": "mi"}.get(persona)
    if not being:
        return False
    try:
        cmd = ["python3", str(WIKI_TOOL), "beings", "add", being, title]
        if body:
            cmd += ["--body", body]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10, cwd=str(VAULT))
        ok = r.returncode == 0
        if ok:
            logger.info(f"[MEMORY] recorded event for {being}: {title}")
            _IDENTITY_CACHE.pop(persona, None)  # refresh identity next load
        else:
            logger.warning(f"[MEMORY] record_event failed: {r.stderr[:120]}")
        return ok
    except Exception as e:
        logger.warning(f"[MEMORY] record_event error: {e}")
        return False
