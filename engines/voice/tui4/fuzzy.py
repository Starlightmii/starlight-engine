"""Fuzzy ranking — the terminal-native-ui recipe, in a dependency-free file.

rank(query, candidates) → ordered indices.
Score tiers (lower wins):
  0  prefix match        (query starts the candidate)
  1  word-boundary match (query starts any word of the candidate)
  2  consecutive run     (query chars appear as one run inside)
  3  scattered subsequence (fallback)
Ties break by compactness (shorter candidate wins), then original order.
`match_positions(query, cand)` returns highlighted char indices for the UI.
"""
from __future__ import annotations


def _ci(s: str) -> str:
    return s.casefold()


def match_positions(query: str, cand: str) -> list[int] | None:
    """Char indices of the best match, or None. Used for highlight."""
    q = _ci(query)
    c = _ci(cand)
    if not q:
        return []
    pos = c.find(q)
    if pos >= 0:  # prefix / substring: one contiguous run
        return list(range(pos, pos + len(q)))
    # scattered subsequence, greedy left-to-right
    out: list[int] = []
    start = 0
    for ch in q:
        i = c.find(ch, start)
        if i < 0:
            return None
        out.append(i)
        start = i + 1
    return out


def _tier(query: str, cand: str) -> int | None:
    q = _ci(query)
    c = _ci(cand)
    if not q:
        return 4
    if c.startswith(q):
        return 0
    if any(w.startswith(q) for w in c.replace("-", " ").replace("_", " ").split()):
        return 1
    if q in c:
        return 2
    return 3 if match_positions(query, cand) is not None else None


def rank(query: str, candidates: list[str]) -> list[int]:
    """Indices of candidates best-match-first. Empty query = original order."""
    if not query.strip():
        return list(range(len(candidates)))
    scored: list[tuple[int, int, int]] = []  # tier, len, idx
    for i, cand in enumerate(candidates):
        t = _tier(query, cand)
        if t is not None:
            scored.append((t, len(cand), i))
    scored.sort()
    return [i for _, _, i in scored]
