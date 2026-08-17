"""Vault index — learn the vault at startup, recall fast (GOAL.md Workstream A).

"Learn the vault every session (read SEED.md, search Wiki/catalog.jsonl)"
"Efficient memory storage (dedupe, index, fast recall)"

At startup (or first use) this module:
  1. reads SEED.md — the vault's own status overview,
  2. loads Wiki/catalog.jsonl into an in-memory inverted index,
  3. dedupes catalog entries (same path or same title),
  4. exposes fast keyword recall (no subprocess — pure Python, <1ms),
  5. exposes vault_summary() for the voice tool ("what do you know?").

Stdlib only. Thread-safe via a simple lock. The index is rebuilt only when
the catalog file's mtime changes.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

logger = logging.getLogger("moonlight.vault_index")

VAULT = Path(os.path.expanduser("~/Documents/Starlight Memories"))
SEED = VAULT / "SEED.md"
CATALOG = VAULT / "Wiki" / "catalog.jsonl"

_lock = threading.Lock()
_index: dict = {}          # token -> set of entry ids
_entries: list = []        # deduped catalog entries
_seed_digest: str = ""     # short digest of SEED.md for the summary
_mtime: float = 0.0
_loaded: bool = False

_STOP = frozenset("""
a an and are as at be but by for from has have if in into is it its of on or
that the this to was were will with you your i me my we our they them he she
what when where who how why do does did can could should would about there
""".split())


def _tokenize(text: str) -> "list[str]":
    return [t for t in re.findall(r"[a-z0-9]{2,}", text.lower()) if t not in _STOP]


def _load_locked() -> None:
    """(Re)build the index. Caller must hold _lock."""
    global _index, _entries, _seed_digest, _mtime, _loaded

    # 1. SEED.md digest — first non-heading, non-empty lines
    seed_lines = []
    try:
        if SEED.exists():
            for line in SEED.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if s and not s.startswith("#") and not s.startswith(">"):
                    seed_lines.append(s)
                if len(seed_lines) >= 6:
                    break
    except Exception as e:
        logger.warning(f"[VAULT] seed read failed: {e}")
    _seed_digest = " | ".join(seed_lines)

    # 2. Catalog → deduped entries + inverted index
    entries: list = []
    seen_paths: set = set()
    seen_titles: set = set()
    try:
        if CATALOG.exists():
            _mtime = CATALOG.stat().st_mtime
            for raw in CATALOG.read_text(encoding="utf-8").splitlines():
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    e = json.loads(raw)
                except Exception:
                    continue
                path = (e.get("path") or "").strip()
                title = (e.get("title") or "").strip()
                key_p = path.lower()
                key_t = title.lower()
                # dedupe: same path or same title
                if key_p and key_p in seen_paths:
                    continue
                if key_t and key_t in seen_titles:
                    continue
                if key_p:
                    seen_paths.add(key_p)
                if key_t:
                    seen_titles.add(key_t)
                e["_id"] = len(entries)
                entries.append(e)
    except Exception as e:
        logger.warning(f"[VAULT] catalog read failed: {e}")

    index: dict = {}
    for e in entries:
        toks = set(_tokenize(e.get("title", "")))
        toks |= set(_tokenize(" ".join(e.get("topics") or [])))
        toks |= set(_tokenize(e.get("tag", "")))
        toks |= set(_tokenize(Path(e.get("path", "")).stem.replace("-", " ")))
        for t in toks:
            index.setdefault(t, set()).add(e["_id"])

    _entries = entries
    _index = index
    _loaded = True
    logger.info(f"[VAULT] index built: {len(entries)} entries, {len(index)} tokens")


def _ensure_loaded() -> None:
    global _loaded
    with _lock:
        if not _loaded:
            _load_locked()
        elif CATALOG.exists() and CATALOG.stat().st_mtime != _mtime:
            _load_locked()  # catalog changed on disk → rebuild


def recall(query: str, max_results: int = 5) -> "list[dict]":
    """Fast keyword recall over the vault catalog. Returns entry dicts."""
    _ensure_loaded()
    toks = _tokenize(query)
    if not toks:
        return []
    scores: dict = {}
    with _lock:
        for t in toks:
            for eid in _index.get(t, ()):
                scores[eid] = scores.get(eid, 0) + 1
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        return [_entries[eid] for eid, _ in ranked[:max_results]]


def recall_text(query: str, max_results: int = 5) -> str:
    """Human-readable recall results for prompt injection / voice."""
    hits = recall(query, max_results)
    if not hits:
        return ""
    lines = []
    for h in hits:
        tag = h.get("tag", "")
        title = h.get("title", Path(h.get("path", "")).stem)
        lines.append(f"- {title} ({tag}) — {h.get('path', '')}")
    return "\n".join(lines)


def vault_summary() -> str:
    """Short spoken summary of what the vault holds (voice tool)."""
    _ensure_loaded()
    with _lock:
        n = len(_entries)
        tags: dict = {}
        for e in _entries:
            tags[e.get("tag", "other")] = tags.get(e.get("tag", "other"), 0) + 1
    tag_str = ", ".join(f"{v} {k}s" for k, v in sorted(tags.items(), key=lambda kv: -kv[1])[:4])
    base = f"My memory vault holds {n} indexed notes — {tag_str}."
    if _seed_digest:
        base += f" Vault status: {_seed_digest[:160]}."
    return base


def stats() -> dict:
    _ensure_loaded()
    with _lock:
        return {
            "entries": len(_entries),
            "tokens": len(_index),
            "seed_digest": _seed_digest[:200],
            "catalog_mtime": _mtime,
        }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(vault_summary())
    print("\nrecall 'moonlight architecture':")
    print(recall_text("moonlight architecture"))
    print("\nstats:", stats())
