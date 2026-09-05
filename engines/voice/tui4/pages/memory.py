"""F7 Memory — what she remembers, live from the engine (B2).

Data: GET /memory → whatever the pipeline persists (stats/counts),
GET /timeline → full event ring buffer rendered newest-first.
Both degrade: offline = ✗ engine offline card, never a crash (§safe()).
"""
from __future__ import annotations

import time

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Static

from .. import theme
from ..engine import ENGINE, safe
from .doctor import FAIL, OK  # glyph pairs (✗ / ◉), §R3.4

MEM_CSS = """
#mem-grid { height: 1fr; }
#mem-card { width: 1fr; border-right: solid $primary-darken-2; padding: 0 1; }
#mem-timeline { width: 2fr; padding: 0 1; }
"""


def _fmt_ts(v) -> str:
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(v)))
    except Exception:
        return "  ·  ·  "


def _field(d: dict, *names: str):
    for n in names:
        v = d.get(n)
        if v not in (None, ""):
            return v
    return None


def memory_card(mem: dict) -> str:
    head = "[b]MEMORY[/b]\n"
    keys = [(k, v) for k, v in mem.items()
            if not isinstance(v, (dict, list))]
    if not keys:
        return head + "  (no flat stats persisted yet)"
    rows = "\n".join(
        f"  [{theme.DIM}]{k:<22}[/{theme.DIM}] "
        f"[{theme.MOONLIGHT}]{v}[/{theme.MOONLIGHT}]"
        for k, v in sorted(keys))
    return head + rows


def timeline_block(items: list[dict]) -> str:
    if not items:
        return f"  [{theme.DIM}](no events yet)[/{theme.DIM}]"
    out = []
    for e in reversed(items[-60:]):  # newest first, last 60
        ts = _fmt_ts(_field(e, "ts", "time", "timestamp"))
        kind = str(_field(e, "kind", "type", "event") or "?")
        text = str(_field(e, "text", "message", "content", "summary")
                   or "")
        if len(text) > 90:
            text = text[:89] + "…"
        out.append(f"[{theme.DIM}]{ts}[/{theme.DIM}] "
                   f"[{theme.ACCENT}]{kind:<12}[/{theme.ACCENT}] {text}")
    return "\n".join(out)


class MemoryPage(Static):
    """F7 — live memory stats + event timeline. 5s refresh, r re-runs."""

    can_focus = True
    DEFAULT_CSS = MEM_CSS

    def __init__(self, **kw) -> None:
        super().__init__("", **kw)

    def compose(self) -> ComposeResult:
        with Horizontal(id="mem-grid"):
            yield VerticalScroll(Static("…", id="mem-card"))
            yield VerticalScroll(Static("…", id="mem-timeline"))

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
        n = len(items)
        head = (f"[b]MEMORY[/b]  {OK} live · {n} events"
                if mem else f"[b]MEMORY[/b]  {FAIL} offline")
        line = (f"[b]TIMELINE[/b] — newest first\n\n"
                + timeline_block(items))
        self.app.call_from_thread(self.query_one("#mem-card", Static).update,
                                  head + "\n" + memory_card(mem))
        self.app.call_from_thread(
            self.query_one("#mem-timeline", Static).update, line)

    def on_key(self, event) -> None:
        if event.key == "r":
            self.refresh_now()
