"""Mission Report for TUI v3 (v3.23, wave-3 #5).

On quit (or "Jarvis, debrief"), a game-style results screen: turns this
session, avg/p95 latency, uptime, focus protocols completed — graded
with a letter. Every number already exists in /perf + the focus log;
this module snapshots a baseline at startup and computes deltas.

Persisted to tui3_reports.jsonl so tomorrow's Morning Brief can trend.
Pure stdlib.
"""
import json
import os
import time

__all__ = ["MissionReport"]

REPORT_LOG = "~/.hermes/starlight/tui3_reports.jsonl"


def _p95(values):
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, int(len(s) * 0.95) - 1)
    return s[idx]


def _grade(avg_ms, turns, uptime_s):
    """Letter grade from latency + activity heuristics."""
    if turns == 0:
        return "—"
    score = 100.0
    if avg_ms > 0:
        # penalize slow turns: >1s starts costing, steep above 2s
        if avg_ms > 1000:
            score -= min(50, (avg_ms - 1000) / 40)
    if uptime_s > 0 and turns / max(1, uptime_s / 60) < 0.2:
        score -= 10   # very idle session
    if score >= 90:
        return "S"
    if score >= 80:
        return "A"
    if score >= 65:
        return "B"
    if score >= 50:
        return "C"
    return "D"


class MissionReport:
    def __init__(self, path=None):
        self._path = os.path.expanduser(path or REPORT_LOG)
        self._start = time.monotonic()
        self._base_turns = None       # set from first /perf snapshot
        self._base_turn_count = None

    def baseline(self, perf):
        """Capture the starting point (call once, early)."""
        if self._base_turns is not None:
            return
        turns = perf.get("turns") or []
        self._base_turns = len(turns)
        self._base_turn_count = perf.get("turn_count") or len(turns)

    def build(self, perf, focus_streak=0):
        """Compute the session debrief as a dict of stats + grade."""
        turns_all = perf.get("turns") or []
        base = self._base_turns or 0
        session_turns = turns_all[base:] if base < len(turns_all) else []
        lats = [t.get("total_ms") for t in session_turns if t.get("total_ms")]
        avg = (sum(lats) / len(lats)) if lats else 0.0
        p95 = _p95(lats)
        uptime = time.monotonic() - self._start
        n = len(session_turns)
        grade = _grade(avg, n, uptime)
        return {
            "turns": n,
            "avg_ms": avg,
            "p95_ms": p95,
            "uptime_s": uptime,
            "focus_done": focus_streak,
            "grade": grade,
        }

    def lines(self, stats, persona="moonlight"):
        """Render the debrief card as overlay lines."""
        g = stats["grade"]
        up = stats["uptime_s"]
        up_s = f"{int(up // 3600)}h {int((up % 3600) // 60)}m" if up >= 3600 \
            else f"{int(up // 60)}m {int(up % 60)}s"
        verdict = {
            "S": "flawless operation.",
            "A": "excellent work.",
            "B": "solid session.",
            "C": "room to sharpen.",
            "D": "we'll do better next time.",
            "—": "no turns this session.",
        }.get(g, "")
        lines = [
            "",
            f"        GRADE   {g}",
            "",
            f"   turns this session   {stats['turns']}",
            f"   avg latency          {stats['avg_ms']:.0f} ms" if stats["avg_ms"] else "   avg latency          —",
            f"   p95 latency          {stats['p95_ms']:.0f} ms" if stats["p95_ms"] else "   p95 latency          —",
            f"   uptime               {up_s}",
            f"   focus protocols      {stats['focus_done']}",
            "",
            f"   {verdict}",
        ]
        return lines

    def save(self, stats):
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(self._path, "a") as f:
                f.write(json.dumps({"t": time.time(), **stats}) + "\n")
        except Exception:
            pass

    def last_report(self):
        """Most recent saved report (for the Morning Brief trend line)."""
        try:
            with open(self._path) as f:
                rows = [json.loads(ln) for ln in f if ln.strip()]
            return rows[-1] if rows else None
        except Exception:
            return None
