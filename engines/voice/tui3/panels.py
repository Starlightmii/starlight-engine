"""Extended panels for TUI v3: events, log stream w/ search, latency timeline.

These render into regions of the transcript row when layout=debug, or as
focus overlays. Kept separate from app.py to keep each module readable.
"""
import time

from . import theme as T
from . import widgets as W


def event_category(event_name):
    """Classify an event name → category for filtering."""
    n = event_name.lower()
    if any(k in n for k in ("wake", "vad", "silence", "speech", "barge", "capture", "aec")):
        return "audio"
    if any(k in n for k in ("llm", "token", "thinking", "reason")):
        return "llm"
    if any(k in n for k in ("tts", "speak", "voice_load", "synth")):
        return "tts"
    if any(k in n for k in ("restart", "service", "watchdog", "sysmon", "alert", "error", "fail")):
        return "system"
    return "other"


LEVEL_COLOR = {
    "crit": "crit", "warn": "warn", "ok": "ok",
    "info": "primary", "debug": "chrome",
}

CATEGORY_CYCLE = ["all", "audio", "llm", "tts", "system"]


class EventStream:
    """Event list with category filter + text search (v2 §33/§34 parity)."""

    def __init__(self):
        self.category = "all"
        self.search = None
        self.follow = True
        self.paused = False
        self.scroll = 0

    def cycle_category(self):
        i = CATEGORY_CYCLE.index(self.category)
        self.category = CATEGORY_CYCLE[(i + 1) % len(CATEGORY_CYCLE)]

    def filtered(self, events):
        out = []
        for ev in events:
            if self.category != "all" and event_category(ev.get("event", "")) != self.category:
                continue
            if self.search and self.search.lower() not in json_dumps(ev).lower():
                continue
            out.append(ev)
        return out

    def draw(self, stdscr, y, x, w, h, events, focused, a, title_extra=""):
        cat = self.category.upper()
        title = f"EVENTS · {cat}{title_extra}"
        attr = a("primary", 1) if focused else a("chrome")
        W.frame(stdscr, x, y, w, h, title, attr,
                a("primary", 1) if focused else a("muted"))
        iy, ix, ih = y + 1, x + 2, h - 2

        evs = self.filtered(events)
        if not evs:
            W.text(stdscr, iy, ix, f"— no {'matches' if self.search else 'events'} —",
                   a("muted"))
            return

        # show most recent at bottom; follow unless scrolled up
        shown = evs[-(ih):] if self.follow or self.scroll == 0 else evs[-(ih + self.scroll):-self.scroll]
        row = iy
        for ev in shown:
            if row >= y + h - 1:
                break
            ts = datetime_str(ev.get("timestamp", 0))
            name = ev.get("event", "?")
            cat = event_category(name)
            color = {"audio": "primary", "llm": "thinking",
                     "tts": "ok", "system": "warn"}.get(cat, "text")
            data = compact_data(ev.get("data"))
            W.text(stdscr, row, ix, ts, a("muted"))
            W.text(stdscr, row, ix + 8, name[:24], a(color, 1))
            W.text(stdscr, row, ix + 34, data[: max(0, w - 38)], a("text"))
            row += 1


class LatencyTimeline:
    """Rolling latency sparkline with min/avg/max stats."""

    def __init__(self):
        pass

    def draw(self, stdscr, y, x, w, h, poller, perf, a):
        W.frame(stdscr, x, y, w, h, "LATENCY TIMELINE", a("chrome"), a("muted"))
        hist = poller.latency_hist
        vals = [ms for _, ms in hist]
        iy = y + 1
        if not vals:
            W.text(stdscr, iy, x + 2, "— no turns yet —", a("muted"))
            return
        # v3.3: half-block thermal heatmap (research #5) — cool→hot ramp
        W.heatmap_bars(stdscr, x + 2, iy, max(4, w - 4), max(2, h - 4), vals,
                       level_attrs=[a("ok"), a("primary"), a("warn"), a("crit")])
        avg = sum(vals) / len(vals)
        line = f"n={len(vals)}  min {min(vals):.0f}  avg {avg:.0f}  max {max(vals):.0f} ms"
        W.text(stdscr, y + h - 1, x + 2, line[:w - 4], a("muted"))


# ── neural phase tracker (v3.5, research #7) ────────────────────────────
# Phase → (label, color). Renders each recent turn as one row of
# proportional colored blocks so you can SEE where latency lives.
PHASE_STYLE = [
    ("asr_ms", "ASR", "primary"),
    ("llm_ms", "LLM", "thinking"),
    ("tts_ms", "TTS", "ok"),
    ("wake_ms", "WAKE", "accent"),
    ("other", "·", "muted"),
]


class PhaseTracker:
    """Per-turn phase segmentation: listen→transcribe→think→speak as blocks."""

    def draw(self, stdscr, y, x, w, h, perf, a, focused=False):
        attr = a("primary", 1) if focused else a("chrome")
        W.frame(stdscr, x, y, w, h, "NEURAL PHASES", attr,
                a("primary", 1) if focused else a("muted"))
        turns = (perf or {}).get("turns") or []
        if not turns:
            W.text(stdscr, y + 1, x + 2, "— no turns yet —", a("muted"))
            return
        iy = y + 1
        rows = max(1, h - 3)
        for turn in turns[-rows:]:
            if iy >= y + h - 2:
                break
            total = turn.get("total_ms") or 1
            stage = turn.get("stage_ms") or {}
            # build proportional segments across the inner width
            inner = max(8, w - 6)
            accounted = 0
            segs = []
            for key, label, color in PHASE_STYLE[:-1]:
                ms = stage.get(key, 0)
                if ms > 0:
                    segs.append((ms, label, color))
                    accounted += ms
            rest = max(0, total - accounted)
            if rest > 0:
                segs.append((rest, "", "muted"))
            # draw segments as proportional blocks
            cx = x + 2
            for ms, label, color in segs:
                width = max(1, int((ms / total) * inner))
                if cx + width > x + w - 2:
                    width = x + w - 2 - cx
                if width <= 0:
                    break
                W.text(stdscr, iy, cx, "█" * width, a(color))
                cx += width
            # total ms at the right edge
            W.text(stdscr, iy, x + w - 8, f"{total:.0f}ms", a("muted"))
            iy += 1
        # legend footer
        legend = "  ".join(f"{l}" for _, l, _ in PHASE_STYLE[:-1] if l)
        W.text(stdscr, y + h - 1, x + 2, f"phases: {legend}  (width ∝ ms)"[:w - 4],
               a("muted"))


# ── small helpers ───────────────────────────────────────────────────────
def json_dumps(ev):
    import json
    try:
        return json.dumps(ev, default=str)
    except Exception:
        return str(ev)


def datetime_str(ts):
    try:
        return time.strftime("%H:%M:%S", time.localtime(ts))
    except Exception:
        return "--:--:--"


def compact_data(data, maxlen=60):
    if not data:
        return ""
    if isinstance(data, dict):
        parts = []
        for k, v in list(data.items())[:2]:
            s = str(v)
            if len(s) > 28:
                s = s[:26] + "…"
            parts.append(f"{k}={s}")
        return " ".join(parts)
    s = str(data)
    return s[:maxlen]


def normalize(values):
    if not values:
        return []
    lo, hi = min(values), max(values)
    rng = (hi - lo) or 1.0
    return [(v - lo) / rng for v in values]
