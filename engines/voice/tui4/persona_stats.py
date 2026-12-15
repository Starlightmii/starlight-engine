"""Measured persona traits — her own words, counted.

The persona switcher's three bars are the kit's (warmth / tease /
verbosity), but the numbers are OURS: they are measured from
``~/.hermes/moonlight-voice/conversations.jsonl``, the same per-turn log
the engine appends (``{ts, persona, user, assistant, meta{spoken}}``).
Nothing here is staged — the kit's fixture values (0.72 / 0.86 / 0.35)
are demo data and never appear in a tile.

What each bar is:

  verbosity  mean words per reply / 20 (clamped to 0..1)
  warmth     share of HER replies carrying a care/affection marker
  tease      share of HER replies carrying a playful marker

The marker sets are defined below and counted on her replies, not on the
user's cues — ``engines/voice/persona_select.py`` is a different
classifier for the steering path. "darling" appears in BOTH sets: it is
her pet name and her tease. Measured on the real log (2026-10-22):

                   warmth   tease   words   turns
  moonlight        0.131    0.016    9.1     2846
  zero_two         0.447    0.442    6.4      631

so the bars separate the two personas by design, not by assumption.

THE TAILER MUST NOT RUN ON THE UI THREAD. The log is ~748 KB / 3.5k
records today and grows forever; ``snapshot()`` is called from a Textual
worker and keeps a byte offset, so re-opening costs only the new bytes.
A rotated/shrunken file resets the accumulator instead of double-counting.
"""
from __future__ import annotations

import json
import os
import re
import threading

LOG_PATH = os.environ.get(
    "STARLIGHT_CONVO_LOG",
    os.path.expanduser("~/.hermes/moonlight-voice/conversations.jsonl"))

#: Words that read as care when SHE writes them.
WARMTH = ("darling", "love", "care", "cared", "caring", "sweetheart",
          "my love", "here for you", "listening", "safe", "warm",
          "always", "miss you", "proud", "hug", "stay", "gentle", "kind")

#: Words that read as play when SHE writes them ("darling" is both —
#: it is her pet name and the thing she wraps a tease in).
TEASE = ("haha", "hehe", "lol", "tease", "teasing", "cheeky", "silly",
         "cute", "naughty", "playful", "wink", "fool", "hush", "shh",
         "blush", "dare", "darling")

_WARM_RE = tuple(re.compile(r"\b" + re.escape(w) + r"\b", re.I)
                 for w in WARMTH)
_TEASE_RE = tuple(re.compile(r"\b" + re.escape(w) + r"\b", re.I)
                  for w in TEASE)

#: 20 words per reply is a full verbosity bar (documented, so the number
#: means something: 0.46 == ~9 words, 0.32 == ~6).
VERBOSITY_FULL = 20.0


def _blank(key: str) -> dict:
    return {"key": key, "turns": 0, "words": 0, "warm": 0, "tease": 0,
            "spoken": 0, "last_ts": 0.0, "last_reply": ""}


def _fold(entry: dict, rec: dict) -> None:
    """Add one parsed conversation record to its persona's counters."""
    key = str(rec.get("persona") or "").strip().lower()
    if not key:
        return
    entry["turns"] += 1
    text = str(rec.get("assistant") or "").strip()
    if text:
        entry["words"] += len(text.split())
        # ONE count per reply, not per marker: a reply with "haha" AND
        # "cute" is one playful reply, not two.
        entry["warm"] += 1 if any(rx.search(text) for rx in _WARM_RE) else 0
        entry["tease"] += 1 if any(rx.search(text) for rx in _TEASE_RE) else 0
    if (rec.get("meta") or {}).get("spoken"):
        entry["spoken"] += 1
    try:
        ts = float(rec.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    if ts >= entry["last_ts"]:
        entry["last_ts"] = ts
        if text:
            entry["last_reply"] = text


def _derive(entry: dict) -> dict:
    n = entry["turns"]
    out = dict(entry)
    out["avg_words"] = (entry["words"] / n) if n else 0.0
    out["warmth"] = (entry["warm"] / n) if n else 0.0
    out["tease_share"] = (entry["tease"] / n) if n else 0.0
    out["spoken_share"] = (entry["spoken"] / n) if n else 0.0
    out["verbosity"] = min(1.0, out["avg_words"] / VERBOSITY_FULL)
    return out


def measure(records, keys=("moonlight", "zero_two"), now=None) -> dict:
    """Pure measurement over parsed records (tests feed a fixture here)."""
    acc = {k: _blank(k) for k in keys}
    for rec in records:
        key = str(rec.get("persona") or "").strip().lower()
        acc.setdefault(key, _blank(key))
        _fold(acc[key], rec)
    return {"personas": {k: _derive(v) for k, v in acc.items()},
            "turns": sum(v["turns"] for v in acc.values()),
            "source": "log"}


def traits(entry: dict) -> list[tuple[str, float]]:
    """The kit's three bars, in the kit's order."""
    return [("warmth", entry.get("warmth", 0.0)),
            ("tease", entry.get("tease_share", 0.0)),
            ("verbosity", entry.get("verbosity", 0.0))]


class _Tailer:
    """Incremental JSONL reader — offset + partial line, never a re-read."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._offset = 0
        self._partial = b""
        self._acc: dict[str, dict] = {}
        self._skipped = 0
        # RLock: refresh() returns snapshot() while holding it.
        self._lock = threading.RLock()

    def _reset(self) -> None:
        self._offset = 0
        self._partial = b""
        self._acc = {}

    def refresh(self) -> dict:
        with self._lock:
            try:
                size = os.path.getsize(self.path)
            except OSError:
                return self.snapshot()
            if size < self._offset:      # truncated or rotated
                self._reset()
            try:
                with open(self.path, "rb") as f:
                    f.seek(self._offset)
                    chunk = f.read()
            except OSError:
                return self.snapshot()
            if not chunk and not self._partial:
                return self.snapshot()
            data = self._partial + chunk
            *lines, tail = data.split(b"\n")
            self._partial = tail if tail else b""
            # Advance past EVERY byte read: the held partial is kept in
            # _partial, so re-reading it here would parse the same record
            # twice when the line completes.
            self._offset += len(chunk)
            for raw in lines:
                if not raw.strip():
                    continue
                try:
                    rec = json.loads(raw.decode("utf-8", "replace"))
                except (ValueError, UnicodeDecodeError):
                    self._skipped += 1
                    continue
                if not isinstance(rec, dict):
                    self._skipped += 1
                    continue
                key = str(rec.get("persona") or "").strip().lower()
                if not key:
                    continue
                self._acc.setdefault(key, _blank(key))
                _fold(self._acc[key], rec)
            return self.snapshot()

    def snapshot(self) -> dict:
        with self._lock:
            if not self._acc:
                return {"personas": {}, "turns": 0, "source": "log",
                        "path": self.path, "skipped": self._skipped}
            acc = {k: _derive(v) for k, v in self._acc.items()}
            return {"personas": acc,
                    "turns": sum(v["turns"] for v in self._acc.values()),
                    "source": "log", "path": self.path,
                    "skipped": self._skipped}


_TAIL = _Tailer(LOG_PATH)


# ── frozen fixture ────────────────────────────────────────────────────
# TUI4_FROZEN=1 (goldens, screen tests) never touches the live log: the
# SAME measure() path runs over a six/four-turn fixture, so the wiring is
# exercised with known numbers. These are fixture facts, not the kit's
# demo values and not the user's data.
_FROZEN = [
    ("moonlight", "I'm here. Take care of yourself.", True),
    ("moonlight", "The night array is quiet.", True),
    ("moonlight", "Good night, love.", False),
    ("moonlight", "Everything is steady.", True),
    ("moonlight", "I saved your notes.", False),
    ("moonlight", "Sleep well.", True),
    ("zero_two", "Hello~! Took you long enough, darling.", True),
    ("zero_two", "Haha, you're cute.", True),
    ("zero_two", "Say it again, darling.", False),
    ("zero_two", "Don't be silly, haha.", True),
]


def _frozen_snapshot(now: float | None = None) -> dict:
    import time
    now = time.time() if now is None else now
    recs = [{"ts": now - (len(_FROZEN) - i) * 60, "persona": key,
             "assistant": text, "meta": {"spoken": spoken}}
            for i, (key, text, spoken) in enumerate(_FROZEN)]
    out = measure(recs)
    out["source"] = "frozen fixture"
    return out


def snapshot() -> dict:
    """The current per-persona measurement (worker thread, never the UI)."""
    if os.environ.get("TUI4_FROZEN") == "1":
        return _frozen_snapshot()
    return _TAIL.refresh()
