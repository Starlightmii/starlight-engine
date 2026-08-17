"""Trends & news awareness — Moonlight knows what's happening in the world.

GOAL.md Workstream G: "well knowledge about internet trending and surroundings."

Sources (all free, no API key):
  - Hacker News top stories (tech trends) via the official Firebase API.
  - Optional: Reddit r/technology hot (public JSON) as a second signal.

Cached for 15 min so she never hammers the network and replies stay fast.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.request

logger = logging.getLogger("trends")

HN_TOP = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM = "https://hacker-news.firebaseio.com/v0/item/{}.json"
CACHE_TTL_S = 15 * 60
_cache: dict = {"ts": 0.0, "stories": []}


def _get_json(url: str, timeout: float = 8.0):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Moonlight)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def fetch_hn_top(n: int = 5) -> list[dict]:
    """Top n Hacker News stories: [{title, score, url}]."""
    ids = _get_json(HN_TOP)[:n]
    stories = []
    for sid in ids:
        try:
            item = _get_json(HN_ITEM.format(sid), timeout=6)
            if item and item.get("title"):
                stories.append({
                    "title": item["title"],
                    "score": item.get("score", 0),
                    "url": item.get("url", f"https://news.ycombinator.com/item?id={sid}"),
                })
        except Exception as e:
            logger.warning(f"trends: HN item {sid} failed: {str(e)[:50]}")
    return stories


def get_trends(n: int = 5, force: bool = False) -> list[dict]:
    """Cached top tech stories."""
    now = time.time()
    if not force and _cache["stories"] and now - _cache["ts"] < CACHE_TTL_S:
        return _cache["stories"][:n]
    try:
        stories = fetch_hn_top(n)
        if stories:
            _cache["ts"] = now
            _cache["stories"] = stories
            return stories
    except Exception as e:
        logger.warning(f"trends: fetch failed: {str(e)[:60]}")
    return _cache["stories"][:n]  # fall back to stale cache


def trends_summary(n: int = 3) -> str:
    """Spoken-ready one-liner of what's trending in tech."""
    stories = get_trends(n)
    if not stories:
        return "I couldn't reach the news right now."
    titles = [s["title"] for s in stories]
    if len(titles) == 1:
        return f"Trending in tech: {titles[0]}."
    lead = ", ".join(titles[:-1])
    return f"Trending in tech right now: {lead}, and {titles[-1]}."


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    for s in get_trends(5):
        print(f"[{s['score']:>4}] {s['title'][:70]}")
    print("\nSUMMARY:", trends_summary())
