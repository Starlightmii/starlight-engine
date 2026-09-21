"""F7 Memory — what she remembers, live from the engine (B2).

Data: GET /memory → what the pipeline persists (turns per persona, log
size), GET /timeline → full event ring rendered newest-first.

Timeline rows carry a type icon, a recency label (just now / Xm / Xh),
and a source badge (voice / api / sys, inferred from the event name);
odd rows get a subtle zebra tint that re-renders at the live pane width
(§1.5 scan aid, §1.6 resize-safe). Both panes degrade: offline = ✗
engine offline card, never a crash (§safe()).
"""
from __future__ import annotations

import time

from rich.cells import cell_len
from rich.markup import escape
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Static

from .. import theme
from ..engine import ENGINE, safe
from ..persona import PERSONAS
from .dash import EVENT_ICON
from .doctor import FAIL, OK  # glyph pairs (✗ / ◉), §R3.4
# offline_line (theme, spec C) reached via theme. namespace — no star import

MEM_CSS = """
#mem-grid { height: 1fr; }
#mem-card { width: 1fr; border-right: solid $primary-darken-2; padding: 0 1; }
#mem-timeline { width: 2fr; padding: 0 1; }
"""

ZEBRA = "#272340"  # one step above theme BG — alt-row tint
WARN = f"[{theme.WAITING}]▲[/{theme.WAITING}]"
ROW_W = 58  # width fallback until the first Resize lands

# memory lists the full ring, not just feed-facing events — extend dash's
# icon map locally, never edit dash's dict (sibling page)
# ROUND-3.1 (Moonlight cell_len probe): single-cell literals only —
# 💤🔁👏🚫🧊 were all 2-cell (Emoji_Presentation=Yes) and staggered the
# icon→kind column on their rows; swaps verified cell_len==1.
_ICON = {**EVENT_ICON,
         "SpeechDetected": "⌇", "ASRTimeout": "◇", "ASRRetry": "↻",
         "ClapWake": "✶", "CommandReady": "⏺", "VoiceLoopStart": "▶",
         "SpeakerRejected": "✗", "SysmonAlert": "!",
         "MicFrozenRestart": "⌇", "SilenceDetected": "·"}

# source badge = where the event entered the system, by name prefix
_VOICE_SRC = ("wake", "speaker", "voiceloop", "silence", "command",
              "asr", "clap", "barge", "user", "mic", "tts", "speech")
_API_SRC = ("chat", "config")


def _source(kind: str) -> tuple[str, str]:
    k = kind.lower()
    if k.startswith(_VOICE_SRC):
        return "voice", theme.MOONLIGHT
    if k.startswith(_API_SRC):
        return "api", theme.ACCENT
    return "sys", theme.DIM


def _fmt_ts(v) -> str:
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(v)))
    except Exception:
        return "--:--:--"  # width-stable: keeps the ts column aligned


def _age(v) -> str:
    """Recency label: just now / Xm / Xh / Xd."""
    try:
        s = max(0.0, time.time() - float(v))
    except (TypeError, ValueError):
        return "—"
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)}m"
    if s < 86400:
        return f"{int(s // 3600)}h"
    return f"{int(s // 86400)}d"


def _field(d: dict, *names: str):
    for n in names:
        v = d.get(n)
        if v not in (None, ""):
            return v
    return None


def activity_graph(items: list[dict], buckets: int = 24,
                   span_s: float = 3600.0) -> str:
    """B8: event activity over the last hour, 2.5-min buckets, block bars.

    Counts every timeline event whose timestamp falls in the window —
    voice, sys, api alike — so the shape shows when she was busy. Empty
    window renders a flat dotted baseline, never a fake bump.
    """
    now = time.time()
    t0 = now - span_s
    step = span_s / buckets
    counts = [0] * buckets
    for e in items:
        tv = _field(e, "ts", "time", "timestamp")
        try:
            tv = float(tv)
        except (TypeError, ValueError):
            continue
        if tv < t0:
            continue
        idx = min(int((tv - t0) / step), buckets - 1)
        counts[idx] += 1
    peak = max(counts) if counts else 0
    cells = []
    for c in counts:
        if peak == 0 or c == 0:
            cells.append(f"[{theme.DIM}]·[/{theme.DIM}]")
        else:
            lvl = min(int(c / peak * 7), 7)
            col = (theme.ACCENT if lvl >= 5 else
                   theme.MOONLIGHT if lvl >= 3 else theme.WAITING)
            cells.append(f"[{col}]{'▁▂▃▄▅▆▇█'[lvl]}[/{col}]")
    label = (f"last {int(span_s // 60)} min · {sum(counts)} events"
             if peak else f"last {int(span_s // 60)} min · quiet")
    return ("  " + "".join(cells) +
            f"\n  [{theme.DIM}]{label}[/{theme.DIM}]")


def memory_card(mem: dict) -> str:
    """Left pane — memory stats, persona-glyphed, source-badged (file/api).

    The MEMORY header is owned by refresh_now; this renders the body only
    (the old version duplicated it on every render).
    """
    if not mem:
        # ROUND-3 (spec C): shared dead-state phrasing; the persona line
        # below stays — it's voice, not furniture.
        return ("  " + theme.offline_line("engine :8760") + "\n"
                f"  [{theme.DIM}]she can't recall what she can't hear"
                f"[/{theme.DIM}]")
    if not mem.get("loaded", False):
        err = escape(str(mem.get("error") or "store not loaded"))
        return (f"  {WARN} memory store not loaded\n"
                f"  [{theme.DIM}]{err}[/{theme.DIM}]")
    rows = []
    for name, n in sorted((mem.get("turns_per_persona") or {}).items()):
        glyph = getattr(PERSONAS.get(name), "glyph", "·")
        rows.append(f"  {glyph} {name:<11}"
                    f"[{theme.MOONLIGHT}]{n}[/{theme.MOONLIGHT}]"
                    f" turns in context")
    log_n = _field(mem, "log_entries")
    if log_n is not None:
        rows.append(f"  📄 log file "
                    f"[{theme.MOONLIGHT}]{log_n}[/{theme.MOONLIGHT}]"
                    f" entries [{theme.DIM}]file[/{theme.DIM}]")
    tot = _field(mem, "total_msgs")
    if tot is not None:
        rows.append(f"  Σ  in context "
                    f"[{theme.MOONLIGHT}]{tot}[/{theme.MOONLIGHT}]"
                    f" msgs [{theme.ACCENT}]api[/{theme.ACCENT}]")
    # future /memory fields surface instead of silently vanishing
    known = ("loaded", "turns_per_persona", "log_entries",
             "total_msgs", "error")
    for k, v in sorted(mem.items()):
        if k not in known and not isinstance(v, (dict, list)):
            rows.append(f"  [{theme.DIM}]{escape(str(k))}[/{theme.DIM}] "
                        f"[{theme.MOONLIGHT}]{escape(str(v))}"
                        f"[/{theme.MOONLIGHT}]")
    return ("\n".join(rows) if rows
            else f"  [{theme.DIM}](no stats yet)[/{theme.DIM}]")


def timeline_block(items: list[dict], width: int = ROW_W) -> str:
    """Newest-first rows: `HH:MM:SS  recency  icon kind  summary  badge`.

    Event text lives in e["data"] (engine shape: {event, timestamp,
    data}) — the old code looked for e["text"], which never exists, so
    rows rendered without any content. Text is escaped: transcripts
    contain '[' and raw markup would raise MarkupError.
    Zebra: odd rows get a [on ZEBRA] tint padded to the pane width so
    the band spans the row; 2-cell margin keeps the badge safe from
    emoji width drift.
    """
    if not items:
        return (f"  [{theme.DIM}]◌ nothing remembered yet[/{theme.DIM}]\n"
                f"  [{theme.MOONLIGHT}]say something — it lands here"
                f"[/{theme.MOONLIGHT}]")
    pad_to = max(0, width - 2)
    # CONFIG-FLOOD COLLAPSE (user report: 25+ ConfigChanged rows drown the
    # ring — mic_muted toggles etc.): consecutive ConfigChanged runs
    # collapse into ONE row "×N" (key summary + count + span end). Other
    # events render 1:1; newest-first ordering preserved.
    evs = list(reversed(items[-60:]))  # newest first, last 60
    rows: list[tuple[dict, int, str]] = []  # (event, run_count, span)
    for e in evs:
        k = str(_field(e, "kind", "type", "event") or "?")
        if (rows and k == "ConfigChanged"
                and str(_field(rows[-1][0], "kind", "type", "event")
                        or "?") == "ConfigChanged"):
            rows[-1][1] += 1
            rows[-1][2] = _field(e, "ts", "time", "timestamp")  # run's oldest ts
            continue
        rows.append([e, 1, None])
    out = []
    for i, (e, n, run_end) in enumerate(rows):
        tv = _field(e, "ts", "time", "timestamp")
        kind = escape(str(_field(e, "kind", "type", "event")
                          or "?"))[:17]
        data = e.get("data") or {}
        text = escape(next(
            (f"{k}={str(data[k])[:24]}"
             for k in ("persona", "text", "error", "misses",
                       "confidence", "device") if k in data), ""))
        if n > 1:
            # collapse summary: "mic_muted=True… ×14 → 09:52:38" — the
            # ×N run's oldest timestamp (span end), newest-first order.
            first_key = next(iter(data), "config")
            end = _fmt_ts(run_end) if run_end else ""
            text = escape(f"{first_key}=… ×{n} → {end}".rstrip())
        src, col = _source(kind)
        cols = [(_fmt_ts(tv), theme.DIM),               # HH:MM:SS
                (_age(tv).rjust(8), theme.DIM),         # just now / 5m / 3h
                (_ICON.get(kind, "·"), None),           # type icon
                (kind.ljust(17), theme.ACCENT),
                (text, None)]
        styled = " ".join(f"[{c}]{p}[/{c}]" if c else p for p, c in cols)
        badge = f"[{col}]{src}[/{col}]"
        vis = cell_len(" ".join(p for p, _ in cols)) + 1 + cell_len(src)
        line = f"{styled}{' ' * max(0, pad_to - vis)} {badge}"
        out.append(f"[on {ZEBRA}]{line}[/on {ZEBRA}]" if i % 2 else line)
    return "\n".join(out)


class TimelinePane(Static):
    """Zebra timeline — renders cached items, re-renders at the live
    width on Resize (resize re-pads rows; no engine re-fetch)."""

    _items: list[dict] = []
    _head: str = "[b]TIMELINE[/b]\n\n"
    _w: int = ROW_W
    _live: bool = True

    def render_full(self, head: str, items: list[dict],
                    live: bool = True) -> None:
        self._head, self._items, self._live = head, items, live
        self._draw()

    def _draw(self) -> None:
        if self._live:
            body = timeline_block(self._items, self._w)
        else:  # engine down ≠ empty store: show the real state, not the
            body = (        # empty-state placeholder that would mask it
                f"  {FAIL} engine offline — timeline unavailable\n"
                f"  [{theme.DIM}]start the voice loop :8760 to see events"
                f"[/{theme.DIM}]")
        self.update(self._head + body)

    def on_resize(self, event) -> None:
        self._w = event.size.width
        self._draw()


class MemoryPage(Static):
    """F7 — live memory stats + event timeline. 5s refresh, r re-runs."""

    can_focus = True
    DEFAULT_CSS = MEM_CSS

    def __init__(self, **kw) -> None:
        super().__init__("", **kw)

    def compose(self) -> ComposeResult:
        with Horizontal(id="mem-grid"):
            yield VerticalScroll(Static("…", id="mem-card"))
            yield VerticalScroll(TimelinePane("…", id="mem-timeline"))

    def on_show(self) -> None:
        t = getattr(self, "_timer", None)
        if t is not None:
            t.stop()  # on_show re-fires per page entry — never stack polls
        self.refresh_now()
        self._timer = self.set_interval(5.0, self.refresh_now)

    @work(thread=True, exclusive=True)
    def refresh_now(self) -> None:
        mem = safe(ENGINE.memory, {}) or {}
        tl = safe(ENGINE.timeline, {}) or {}
        items = tl.get("timeline") or tl.get("events") or []
        # state is a real reading: live / store-down / engine-down (§R3.4)
        state = (f"{OK} live" if mem.get("loaded")
                 else f"{WARN} no store" if mem else f"{FAIL} offline")
        head = f"[b]MEMORY[/b]  {state}" + (
            f" · {len(items)} events" if mem else "")
        if mem:
            tl_head = "[b]TIMELINE[/b] — newest first · r refresh\n\n"
        else:  # offline: never pass items to the pane — empty-state would
            tl_head = ""  # mask the real state (engine down, not empty)
            items = []   # zebra over a dead feed is a lie
        card = head + "\n" + memory_card(mem)
        if mem:  # offline: no graph — "quiet" over a dead feed is a lie
            card += "\n\n[b]ACTIVITY[/b]\n" + activity_graph(items)
        self.app.call_from_thread(self.query_one("#mem-card", Static).update,
                                  card)
        # pane owns header + zebra body, re-pads itself on resize
        self.app.call_from_thread(
            self.query_one("#mem-timeline", TimelinePane).render_full,
            tl_head, items, bool(mem))

    def on_key(self, event) -> None:
        if event.key == "r":
            self.refresh_now()
