"""F7's history view — the kit's r3-04 sessions + transcript.

The conversation log supplies the words; the turn trace supplies the
timing. Both are read-only. A session with no traced turns shows ``—``
for p50/p95 and barge-ins, never a made-up number.
"""
from __future__ import annotations

import os
import re
import textwrap
import time

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Label

from .. import history_data as H
from .. import theme
from ..kitwidgets import (StateBlock, _clip, card, fmt_ms, keys_row,
                          latency_key, pal, spread)

_FROZEN = os.environ.get("TUI4_FROZEN") == "1"
SPARK = "▁▂▃▄▅▆▇█"


def spark(vals: list[float]) -> str:
    if not vals:
        return ""
    mx = max(vals) or 1
    return "".join(SPARK[min(7, int(v / mx * 7.999))] for v in vals)


def session_head(s: dict) -> list[tuple[str, str, str]]:
    """(label, value, palette key) — the kit's detail head."""
    return [("turns", str(s["turns"]), "text"),
            ("p50", fmt_ms(s["p50"]), latency_key(s["p50"])),
            ("p95", fmt_ms(s["p95"]), latency_key(s["p95"])),
            ("barge-ins", "—", "muted")]


def copy_session(app, session: dict) -> None:
    app.copy_to_clipboard(H.session_text(session))
    app.flash("session copied")


def export_session(app, session: dict) -> None:
    try:
        path = H.export_session(session)
        app.flash(f"session → {path}")
    except OSError as e:
        app.flash(f"export failed: {e}")


# ── session list ────────────────────────────────────────────────────
class SessionsView(Widget):
    """groups: [(day, [(span, mins, turns, p50, lats, first)])]"""

    DEFAULT_CSS = "SessionsView { height: auto; }"

    def __init__(self, groups=None, sel: int = 0, on_pick=None, **kw) -> None:
        super().__init__(**kw)
        self.groups = groups or []
        self.sel = sel
        self._on_pick = on_pick

    def set(self, groups: list, sel: int) -> None:
        self.groups, self.sel = groups or [], sel
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        w = max(40, self.size.width or 40)
        t = Text(no_wrap=True, overflow="ellipsis")
        idx = 0
        for day, sessions in self.groups:
            t.append(day.upper() + "\n", style=f"bold {p['muted']}")
            for s in sessions:
                on = idx == self.sel
                bg = f" on {theme.blend(p['lav'], p['surface'], 0.14)}" if on else ""
                mark = "▍" if on else " "
                r1 = Text()
                r1.append(mark, style=p["lav"] + bg)
                r1.append(f" {s['span']:<13}",
                          style=(f"bold {p['text']}" if on else p["text"]) + bg)
                r1.append(f"{s['mins']:>3} min", style=p["muted"] + bg)
                r1.append(f"{s['turns']:>4} turns   ", style=p["muted"] + bg)
                r1.append("p50 ", style=p["faint"] + bg)
                r1.append(f"{fmt_ms(s['p50']):<8}",
                          style=p[latency_key(s['p50'])] + bg)
                r1.append(spark(s["lats"])[: max(0, w - r1.cell_len - 1)],
                          style=p["lav"] + bg)
                r1.append(" " * max(0, w - r1.cell_len), style=bg)
                r2 = Text()
                r2.append(mark, style=p["lav"] + bg)
                r2.append(" " + _clip(f"“{s['first']}”", w - 3),
                          style=(p["text"] if on else p["muted"]) + bg)
                r2.append(" " * max(0, w - r2.cell_len), style=bg)
                t.append_text(r1)
                t.append("\n")
                t.append_text(r2)
                t.append("\n\n")
                idx += 1
        t.rstrip()
        return t

    def on_click(self, event) -> None:
        if not self._on_pick:
            return
        idx = 0
        y = 0
        for _day, sessions in self.groups:
            y += 1
            for _s in sessions:
                if y <= event.y <= y + 1:
                    self._on_pick(idx)
                    return
                y += 3
                idx += 1


# ── transcript ──────────────────────────────────────────────────────
class TranscriptView(Widget):
    """rows: (time, who, text) with who in you | her | sys."""

    DEFAULT_CSS = "TranscriptView { height: auto; }"

    def __init__(self, head=None, rows=None, highlight: int | None = None,
                 **kw) -> None:
        super().__init__(**kw)
        self.head = head or []
        self.rows = rows or []
        self.highlight = highlight

    def set(self, head: list, rows: list, highlight: int | None = None) -> None:
        self.head, self.rows, self.highlight = head, rows, highlight
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        w = max(30, self.size.width or 30)
        t = Text(no_wrap=True, overflow="ellipsis")
        head = Text(no_wrap=True, overflow="ellipsis")
        for i, (k, v, key) in enumerate(self.head):
            part = Text("  ·  " if i else "", style=p["faint"])
            part.append(f"{k} ", style=p["faint"])
            part.append(v, style=f"bold {p.get(key, p['text'])}")
            if head.cell_len + part.cell_len > w:
                break
            head.append_text(part)
        t.append_text(head)
        t.append("\n\n")
        for i, (at, who, text) in enumerate(self.rows):
            bg = (f" on {theme.blend(p['lav'], p['surface'], 0.10)}"
                  if i == self.highlight else "")
            if who == "sys":
                t.append(f"{at}  ", style=p["faint"] + bg)
                t.append(f"      {text}\n", style=f"italic {p['faint']}" + bg)
                continue
            key = "cyan" if who == "you" else "pink"
            lines = textwrap.wrap(text, max(10, w - 13)) or [""]
            t.append(f"{at}  ", style=p["faint"] + bg)
            t.append(f"{who:<4}  ", style=f"bold {p[key]}" + bg)
            t.append(lines[0] + "\n", style=p["text"] + bg)
            for ln in lines[1:]:
                t.append(" " * 13 + ln + "\n", style=p["text"] + bg)
        t.rstrip()
        return t


# ── the F7 panel ────────────────────────────────────────────────────
class HistoryPanel(Widget):
    DEFAULT_CSS = "HistoryPanel { height: 1fr; }"

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._data: dict = {"groups": [], "sessions": [], "count": 0,
                            "n_lat": 0, "trace_since": None, "days": H.DAYS}
        self._sel = 0
        self._sel_start: float | None = None
        self._highlight: int | None = None
        self._loaded = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="history-main"):
            with card("Sessions", "last 7 days · — sessions",
                      id="history-list"):
                yield VerticalScroll(SessionsView(id="history-sessions"),
                                     id="history-list-scroll")
                yield Label("latency: reading the trace…", id="history-note")
            with card("—", "y copy · x export .md", id="history-detail"):
                yield VerticalScroll(
                    TranscriptView(id="history-transcript"),
                    id="history-detail-scroll")
        yield StateBlock(id="history-empty", glyph="◌", key="muted",
                         title="Reading sessions…",
                         body="The conversation log and the turn trace.",
                         hints=[("h", "memory")])

    def on_mount(self) -> None:
        self.query_one("#history-main").display = False
        self._paint()

    # ── data ────────────────────────────────────────────────────────
    def absorb(self, data: dict) -> None:
        self._data = data or self._data
        self._loaded = True
        sessions = self._data.get("sessions") or []
        if sessions:
            if self._sel_start is not None:
                self._sel = next(
                    (i for i, s in enumerate(sessions)
                     if s["start"] == self._sel_start), 0)
            self._sel = max(0, min(self._sel, len(sessions) - 1))
            self._sel_start = sessions[self._sel]["start"]
        else:
            self._sel = 0
            self._sel_start = None
        self._paint()
        self._paint_state()

    def _paint(self) -> None:
        sessions = self._data.get("sessions") or []
        main = self.query_one("#history-main")
        main.display = bool(sessions)
        self.query_one("#history-list").border_subtitle = (
            f"last {self._data.get('days', H.DAYS)} days · "
            f"{self._data.get('count', 0)} sessions")
        note = self._note()
        self.query_one("#history-note", Label).update(note)
        self.query_one("#history-sessions", SessionsView).set(
            self._data.get("groups") or [], self._sel)
        s = self.selected()
        detail = self.query_one("#history-detail")
        transcript = self.query_one("#history-transcript", TranscriptView)
        if s is None:
            detail.border_title = "—"
            transcript.set([], [])
        else:
            detail.border_title = s["title"]
            transcript.set(session_head(s), s["rows"], self._highlight)

    def _note(self) -> str:
        n = self._data.get("n_lat") or 0
        since = self._data.get("trace_since")
        if not n:
            return "latency: no traced turns in this window · barge-ins —"
        stamp = ""
        if since:
            try:
                stamp = " · since " + time.strftime("%d %b",
                                                    time.localtime(since))
            except (ValueError, OSError):
                stamp = ""
        return f"p50 = end→audio · n {n}{stamp}"

    def _paint_state(self) -> None:
        st = self.query_one("#history-empty", StateBlock)
        empty = not (self._data.get("sessions") or [])
        st.display = empty
        if not empty:
            return
        if not self._loaded:
            st.glyph, st.key = "◌", "muted"
            st.title = "Reading sessions…"
            st.body = "The conversation log and the turn trace."
        else:
            st.glyph, st.key = "✧", "lav"
            st.title = "No sessions yet"
            st.body = ("Talk to her and the exchanges land here — the "
                       "conversation log is the source.")
        st.hints = [("h", "memory"), ("F2", "chat")]
        st.refresh()

    # ── selection ───────────────────────────────────────────────────
    def selected(self) -> dict | None:
        sessions = self._data.get("sessions") or []
        if not sessions:
            return None
        self._sel = max(0, min(self._sel, len(sessions) - 1))
        return sessions[self._sel]

    def move(self, delta: int) -> None:
        sessions = self._data.get("sessions") or []
        if not sessions:
            return
        self._sel = max(0, min(self._sel + delta, len(sessions) - 1))
        self._sel_start = sessions[self._sel]["start"]
        self._highlight = None
        self._paint()
        self._scroll_list()

    def select(self, index: int, highlight: int | None = None) -> None:
        sessions = self._data.get("sessions") or []
        if not sessions:
            return
        self._sel = max(0, min(index, len(sessions) - 1))
        self._sel_start = sessions[self._sel]["start"]
        self._highlight = highlight
        self._paint()
        self._scroll_list()
        if highlight is not None:
            self._scroll_transcript()

    def _scroll_list(self) -> None:
        try:
            scroll = self.query_one("#history-list-scroll", VerticalScroll)
            line = 0
            idx = 0
            for _day, sessions in self._data.get("groups") or []:
                line += 1
                for _s in sessions:
                    if idx == self._sel:
                        self._ensure_visible(scroll, line, 2)
                        return
                    line += 3
                    idx += 1
        except Exception:
            pass

    def _scroll_transcript(self) -> None:
        s = self.selected()
        if s is None or self._highlight is None:
            return
        try:
            scroll = self.query_one("#history-detail-scroll", VerticalScroll)
            w = self.query_one("#history-transcript").size.width or 60
            line = 2
            for i, (_at, who, text) in enumerate(s["rows"]):
                if i == self._highlight:
                    break
                if who == "sys":
                    line += 1
                else:
                    line += max(1, len(textwrap.wrap(
                        text, max(10, w - 13))))
            self._ensure_visible(scroll, line, 1)
        except Exception:
            pass

    @staticmethod
    def _ensure_visible(scroll: VerticalScroll, line: int, span: int) -> None:
        top = scroll.scroll_offset.y
        h = scroll.size.height
        if h <= 0:
            return
        if line < top:
            scroll.scroll_to(y=max(0, line), animate=False)
        elif line + span > top + h:
            scroll.scroll_to(y=max(0, line + span - h), animate=False)

    # ── actions ─────────────────────────────────────────────────────
    def open_selected(self) -> None:
        s = self.selected()
        if s is None:
            self.app.flash("no session selected")
            return
        self.app.push_screen(SessionScreen(s))

    def copy_selected(self) -> None:
        s = self.selected()
        if s is None:
            self.app.flash("no session selected")
            return
        copy_session(self.app, s)

    def export_selected(self) -> None:
        s = self.selected()
        if s is None:
            self.app.flash("no session selected")
            return
        export_session(self.app, s)

    def search(self) -> None:
        sessions = self._data.get("sessions") or []
        if not sessions:
            self.app.flash("no sessions to search yet")
            return
        self.app.push_screen(HistorySearchScreen(sessions, self._picked))

    def _picked(self, session: int, row: int) -> None:
        self.select(session, highlight=row)


# ── full-screen session ─────────────────────────────────────────────
class SessionScreen(ModalScreen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Close"),
        Binding("y", "copy", "Copy"),
        Binding("x", "export", "Export"),
    ]

    def __init__(self, session: dict) -> None:
        super().__init__()
        self._session = session

    def compose(self) -> ComposeResult:
        with card(self._session["title"],
                  "y copy · x export .md · esc close", id="session-card"):
            yield VerticalScroll(
                TranscriptView(session_head(self._session),
                               self._session["rows"], id="session-transcript"),
                id="session-scroll")

    def action_copy(self) -> None:
        copy_session(self.app, self._session)

    def action_export(self) -> None:
        export_session(self.app, self._session)


# ── search ──────────────────────────────────────────────────────────
class SearchResults(Widget):
    DEFAULT_CSS = "SearchResults { height: auto; }"

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.data: dict = {"results": [], "total": 0, "sessions": 0,
                           "query": ""}
        self.cursor = 0
        self.only_her = False

    def set(self, data: dict, cursor: int, only_her: bool) -> None:
        self.data, self.cursor, self.only_her = data, cursor, only_her
        self.refresh()

    def line_count(self) -> int:
        """Rendered rows, including the blank line before the footer."""
        if not (self.data.get("query") or ""):
            return 4
        if not (self.data.get("total") or 0):
            return 4
        return 3 + 2 * len(self.data.get("results") or [])

    def render(self) -> Text:
        p = pal(self.app)
        w = max(30, self.size.width or 40)
        t = Text(no_wrap=True, overflow="ellipsis")
        q = self.data.get("query") or ""
        if not q:
            t.append("type to search you and her", style=f"bold {p['text']}")
            t.append("\n\n")
            t.append("substring match · case-insensitive · fuzzy off",
                     style=p["faint"])
            t.append("\n")
            return t
        total = self.data.get("total") or 0
        shown = len(self.data.get("results") or [])
        t.append(f"{total} matches", style=f"bold {p['text']}")
        t.append(f" in {self.data.get('sessions', 0)} sessions · newest first",
                 style=p["muted"])
        if total > shown:
            t.append(f" · showing {shown}", style=p["faint"])
        t.append("\n\n")
        if not total:
            t.append(f"nothing matches “{q}”", style=p["muted"])
            t.append("\n")
            return t
        hl = f"bold {p['text']} on {theme.blend(p['lav'], p['surface'], 0.42)}"
        for i, r in enumerate(self.data.get("results") or []):
            on = i == self.cursor
            bg = (f" on {theme.blend(p['lav'], p['surface'], 0.14)}"
                  if on else "")
            key = "cyan" if r["who"] == "you" else "pink"
            body = _clip(r["text"], max(10, w - 19))
            t.append("▍" if on else " ", style=p["lav"] + bg)
            t.append(f"{r['when']:<12}", style=p["muted"] + bg)
            t.append(f"{r['who']:<5}", style=f"bold {p[key]}" + bg)
            pos = 0
            for m in re.finditer(re.escape(q), body, re.I):
                t.append(body[pos:m.start()], style=p["text"] + bg)
                t.append(body[m.start():m.end()], style=hl + bg)
                pos = m.end()
            t.append(body[pos:] + "\n", style=p["text"] + bg)
            t.append(" " * 18 + r["label"] + "\n", style=p["faint"] + bg)
        return t


class HistorySearchScreen(ModalScreen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Close"),
        Binding("up", "move(-1)", "Pick"),
        Binding("down", "move(1)", "Pick"),
        Binding("tab", "toggle_scope", "Only her", priority=True),
    ]

    def __init__(self, sessions: list[dict], on_pick) -> None:
        super().__init__()
        self._sessions = sessions
        self._on_pick = on_pick
        self._query = ""
        self._cursor = 0
        self._only_her = False
        self._data = H.search_results(sessions, "")

    def compose(self) -> ComposeResult:
        with card("Search transcripts", "ctrl+f · esc close",
                  id="search-card"):
            yield Input(placeholder="search everything you and she said…",
                        id="search-input")
            yield VerticalScroll(SearchResults(id="search-results"),
                                 id="search-scroll")
            yield Label("", id="search-keys")

    def on_mount(self) -> None:
        self.query_one("#search-input", Input).focus()
        self._refresh()
        # the first refresh runs before layout; rebuild the footer once
        # its real content width is known (the descriptor is the first
        # thing the variants drop, so it must not be lost to a 0 width)
        self.call_after_refresh(self._refresh)

    def on_resize(self, _event) -> None:
        self._refresh()

    def on_input_changed(self, event: Input.Changed) -> None:
        self._query = event.value
        self._cursor = 0
        self._refresh()

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._pick()

    def _refresh(self) -> None:
        self._data = H.search_results(self._sessions, self._query,
                                      only_her=self._only_her)
        n = len(self._data.get("results") or [])
        self._cursor = max(0, min(self._cursor, n - 1))
        self.query_one("#search-results", SearchResults).set(
            self._data, self._cursor, self._only_her)
        p = pal(self.app)
        scope = "all" if self._only_her else "only her"
        keys = self.query_one("#search-keys", Label)
        card = self.query_one("#search-card")
        w = keys.size.width or max(
            20, (card.size.width or self.size.width or 66) - 4)
        left = Text("matches you and her · fuzzy off", style=p["faint"])
        variants = [
            [("↑↓", "pick"), ("enter", "open in history"), ("tab", scope)],
            [("↑↓", "pick"), ("enter", "open"), ("tab", scope)],
            [("↑↓", "pick"), ("enter", "open"),
             ("tab", "her" if self._only_her else "all")],
            [("↑↓", "pick"), ("enter", "open")],
        ]
        footer = None
        for pairs in variants:
            right = keys_row(p, pairs)
            # keep the descriptor when it fits; otherwise give the row to
            # the keys — a compact frame must still name every live key
            for lead in (left, Text("")):
                row = spread(lead, right, w)
                if row.cell_len <= w:
                    footer = row
                    break
            if footer is not None:
                break
        keys.update(footer if footer is not None else
                    spread(Text(""), keys_row(p, variants[-1]), w))
        self._fit()
        self._scroll()
        self.call_after_refresh(self._scroll)

    def _fit(self) -> None:
        """Hug the input + results + footer; cap long result sets.

        The kit's search card is `height: auto` over a non-scrolling
        result list. Live search can return 200 rows, so the card hugs
        the content when it fits and stops at 76% of the screen when it
        does not; the footer stays pinned either way.
        """
        try:
            results = self.query_one("#search-results", SearchResults)
            max_h = max(12, int(self.size.height * 0.76))
            needed = 9 + results.line_count()
            self.query_one("#search-card").styles.height = min(needed, max_h)
            self.query_one("#search-scroll", VerticalScroll).show_vertical_scrollbar = (
                needed > max_h)
        except Exception:
            pass

    def _scroll(self) -> None:
        try:
            scroll = self.query_one("#search-scroll", VerticalScroll)
            line = 2 + self._cursor * 2
            h = scroll.size.height
            top = scroll.scroll_offset.y
            if h > 0 and line + 2 > top + h:
                scroll.scroll_to(y=max(0, line + 2 - h), animate=False)
            elif line < top:
                scroll.scroll_to(y=max(0, line - 1), animate=False)
        except Exception:
            pass

    def action_move(self, delta: int) -> None:
        n = len(self._data.get("results") or [])
        if not n:
            return
        self._cursor = max(0, min(self._cursor + delta, n - 1))
        self.query_one("#search-results", SearchResults).set(
            self._data, self._cursor, self._only_her)
        self._scroll()

    def action_toggle_scope(self) -> None:
        self._only_her = not self._only_her
        self._cursor = 0
        self._refresh()

    def _pick(self) -> None:
        results = self._data.get("results") or []
        if not results:
            return
        r = results[self._cursor]
        self.app.pop_screen()
        self._on_pick(r["session"], r["row"])
