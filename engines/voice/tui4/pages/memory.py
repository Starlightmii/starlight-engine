"""F7 Memory — kit rebuild (2026-10-19).

Kit composition (`New Updates/goal-07-memory.png`):

    mem-tiles    VAULT · CONCEPTS · IN PROMPT · ARCHIVE
    mem-main     mem-left  — recall field + History table + Activity spark
                 constellation-card — star map + region legend + hub KV

Data contract (unchanged by the rebuild):

    GET :8760/memory            msgs in the prompt · archive entries on disk
    GET :8760/timeline          the turns the history table lists
    GET :8771/memory/graph      vault pages + regions (the star map)
    GET :8771/memory/recent     what she keeps
    GET :8771/memory/search?q=  recall

Nothing mutates: the orchestrator registers exactly three /memory/* routes
and none of them write, so F7 never posts. Bus down (unit starlight-engine
is disabled by default) degrades to a NAMED dead state, never a fake empty
sky.

Units: GET :8760/memory counts _SHARED_HISTORY[persona], which is a list
of {role, content} MESSAGES — the engine's key name "turns_per_persona"
is wrong at the source (engines/voice/main.py). F7 labels what it can
verify: msgs.
"""
from __future__ import annotations

import contextlib
import os
import time
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import DataTable, Input, Sparkline

from .. import bus, history_data as HIST, theme
from ..engine import EngineOffline
from ..kitwidgets import (KV, Constellation, RegionLegend, StateBlock,
                          StatTile, call_ui, card, pal)
from ..store import STORE
from .history import HistoryPanel

_FROZEN = os.environ.get("TUI4_FROZEN") == "1"

OK = theme.STATUS_GLYPH["ok"]
WARN = theme.STATUS_GLYPH["warn"]
FAIL = theme.STATUS_GLYPH["err"]

# Vault region → kit palette key. The vault's real regions (measured from
# /memory/graph: Skills, Memories, Projects, Logs, Concepts, Entities,
# Wiki, Beings) with the kit's own colour meaning.
_REGION_KEY = {
    "Skills": "muted", "Memories": "lav", "Projects": "cyan",
    "Logs": "amber", "Concepts": "mint", "Entities": "pink",
    "Wiki": "cyan", "Beings": "pink",
}
_REGION_CYCLE = ("muted", "lav", "cyan", "amber", "mint", "pink")

# tile label → widget id (ids may not contain spaces)
_TILE_ID = {"vault": "tile-vault", "concepts": "tile-concepts",
            "in prompt": "tile-in-prompt", "archive": "tile-archive"}

_ICON = {"WakeDetected": "◎", "VoiceLoopStart": "▶", "CommandReady": "⏺",
         "SpeakerVerified": "✓", "VoiceLoopComplete": "●",
         "SpeechDetected": "⌇", "SilenceDetected": "·",
         "ConfigChanged": "⚙", "SysmonAlert": "!"}


# ── small parsers (pure, testable without an app) ───────────────────
def _field(d: dict, *names: str):
    """First present key out of `names` — the engine renamed fields."""
    for n in names:
        if n in d and d[n] is not None:
            return d[n]
    return None


def _f(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _i(v: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(v)))


def _n(v, dflt: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return dflt


def conf(v) -> str:
    """Confidence as two decimals — the raw float is noise in a table."""
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return "—"


def _ts(v) -> str:
    """HH:MM:SS from an epoch second (or pass a HH:MM:SS string through)."""
    if isinstance(v, str) and ":" in v:
        return v
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(v)))
    except (TypeError, ValueError):
        return "—"


def _age(v) -> str:
    """'3 h ago' / '20 m ago' / '—' from an epoch second."""
    try:
        d = time.time() - float(v)
    except (TypeError, ValueError):
        return "—"
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)} m ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    return f"{int(d // 86400)} d ago"


def parse_results(raw) -> list[dict]:
    """The search route answers with a plain-text catalogue, one hit per
    line: '→ Title (kind) — path'. Parse it into rows; a dict answer is
    taken as-is."""
    out: list[dict] = []
    if isinstance(raw, dict):
        raw = raw.get("results") or []
    if isinstance(raw, str):
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            head, _, path = line.partition("—")
            head = head.strip(" →").strip()
            kind = "page"
            if "(" in head and head.endswith(")"):
                head, _, tag = head.rpartition("(")
                kind = tag.rstrip(")").strip() or kind
                head = head.strip()
            out.append({"title": head, "kind": kind, "tag": kind,
                        "path": path.strip()})
        return out
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                out.append({"title": str(item.get("title") or ""),
                            "kind": str(item.get("kind") or "page"),
                            "path": str(item.get("path") or "")})
    return out


def summary_of(kind: str, data: dict) -> str:
    """First meaningful payload field for a raw row: real values
    (transcript/response/word/chars) outrank generic ones, latency is the
    fallback."""
    for k in ("text", "transcript", "response", "word", "chars", "persona",
              "error", "misses", "confidence", "score", "device",
              "latency"):
        if k in data:
            v = data[k]
            if isinstance(v, (int, float)):
                return f"{k} {v:.2f}" if k == "confidence" else f"{k} {v}"
            return str(v)
    return ""


def collapse_bursts(events: list[dict]) -> list[tuple[dict, int, float]]:
    """Fold repeated same-kind events into (event, count, first_ts).

    A 40× ConfigChanged flood is one story, not forty lines."""
    out: list[tuple[dict, int, float]] = []
    for e in events:
        kind = str(_field(e, "kind", "type", "event") or "?")
        ts = _f(_field(e, "ts", "time", "timestamp"))
        if out and str(_field(out[-1][0], "kind", "type", "event") or "?") == kind:
            old, n, first = out[-1]
            out[-1] = (old, n + 1, first)
            continue
        out.append((e, 1, ts))
    return out


def group_turns(items: list[dict]) -> list[dict]:
    """Collapse the flat ring into turns.

    Rule: a turn opens at VoiceLoopStart (persona) and closes at the next
    VoiceLoopComplete; events between them nest inside it. A complete with
    no matching start still yields a turn (never drop evidence). Newest
    first.
    """
    evs = sorted(items, key=lambda e: _f(_field(e, "ts", "time",
                                                "timestamp")))
    turns: list[dict] = []
    open_t: dict | None = None
    for e in evs:
        kind = str(_field(e, "kind", "type", "event") or "?")
        data = e.get("data") or {}
        tv = _f(_field(e, "ts", "time", "timestamp"))
        if kind == "VoiceLoopStart":
            open_t = {"ts": tv, "persona": str(data.get("persona") or "?"),
                      "you": "", "her": "", "lat": None, "ok": False,
                      "events": [e]}
            turns.append(open_t)
            continue
        if open_t is not None:
            open_t["events"].append(e)
        if kind == "VoiceLoopComplete":
            t = open_t or {"ts": tv, "persona": "?", "you": "", "her": "",
                           "lat": None, "ok": False, "events": [e]}
            t["you"] = str(data.get("transcript") or "")
            t["her"] = str(data.get("response") or "")
            t["lat"] = _f(data.get("latency"), -1)
            t["ok"] = bool(data.get("response"))
            if open_t is None:
                turns.append(t)
            open_t = None
            continue
    return list(reversed(turns))


# ── kit data projections (pure) ────────────────────────────────────
def mem_tiles(mem: dict, pages: list[dict], kept: int = 0
              ) -> list[tuple[str, str, str, str, str | None]]:
    """The four kit tiles as (label, value, unit, sub, tone).

    VAULT   vault pages + how many regions they spread over
    CONCEPTS concept pages + how many entries the vault keeps
    IN PROMPT messages that live in the prompt right now (+ per persona)
    ARCHIVE entries on disk

    Every number is measured; an offline engine yields "—", never a 0
    that would read as an empty vault.
    """
    if not mem:
        return [("vault", "—", "", "engine :8760 offline", None),
                ("concepts", "—", "", "no store", None),
                ("in prompt", "—", "msgs", "engine :8760 offline", None),
                ("archive", "—", "entries", "engine :8760 offline", None)]
    regions: dict[str, int] = {}
    for n in pages or []:
        r = str(n.get("region") or "Wiki")
        regions[r] = regions.get(r, 0) + 1
    concepts = sum(c for r, c in regions.items() if r == "Concepts")
    banks = mem.get("turns_per_persona") or {}
    # the kit's order (zero_two · moonlight) — a count-sorted split would
    # reshuffle the line whenever the two trade places
    order = [n for n in ("zero_two", "moonlight") if n in banks]
    order += [n for n in banks if n not in order]
    split = " · ".join(f"{name} {int(_n(banks[name]))}"
                       for name in order) if banks else ""
    total = _field(mem, "total_msgs")
    if total is None:
        total = sum(_n(v) for v in banks.values())
    return [
        ("vault", str(len(pages or [])), "pages",
         f"{len(regions)} regions" if regions else "bus :8771 down", None),
        ("concepts", str(concepts), "", f"{kept} kept" if kept else "", None),
        ("in prompt", str(int(_n(total))), "msgs", split, "lav"),
        ("archive", str(int(_n(_field(mem, "log_entries")))), "entries",
         "on disk", None),
    ]


def history_rows(turns: list[dict]) -> list[tuple[str, str, str, float | None]]:
    """Kit history table cells: (time, heard, reply, e2e_ms).

    The e2e cell is None when the turn never got a reply — the kit marks
    those with an amber dash instead of a fake 0.00 s.
    """
    out: list[tuple[str, str, str, float | None]] = []
    for t in turns:
        lat = t.get("lat")
        lat = float(lat) * 1000.0 if isinstance(lat, (int, float)) and lat >= 0 \
            else None
        out.append((_ts(t.get("ts")), str(t.get("you") or ""),
                    str(t.get("her") or ""), lat))
    return out


def activity_counts(items: list[dict], buckets: int = 30,
                    span_s: float = 3600.0) -> list[int]:
    """Events per bucket over the last `span_s` seconds (kit Activity)."""
    now = time.time()
    t0 = now - span_s
    step = span_s / max(1, buckets)
    counts = [0] * buckets
    for e in items or []:
        tv = _field(e, "ts", "time", "timestamp")
        try:
            tv = float(tv)
        except (TypeError, ValueError):
            continue
        if tv < t0:
            continue
        counts[_i((tv - t0) / step, 0, buckets - 1)] += 1
    return counts


def local_hits(query):
    """Search the same owner sources as the voice agent, even without the vault."""
    from ...brain import memory, self_control
    hits = []
    for line in self_control.recall(query, 1800).splitlines():
        label, _, value = line.partition(": ")
        hits.append({"title":label, "path":value})
    if memory.is_recent_query(query):
        previous, persona = memory.previous_utterance(HIST.CONV_LOG, request=True)
        if previous:
            hits.append({"title":persona or "Last prompt", "path":memory.safe(previous,480)})
    else:
        for line in memory.conversation_hits(query,HIST.CONV_LOG,6):
            title, _, value = line.partition(": ")
            hits.append({"title":title, "path":value.partition(" | Earlier assistant reply")[0]})
    return hits


def vault_regions(nodes: list[dict]) -> list[tuple[str, str, int]]:
    """(name, palette key, count) per vault region — the star map + legend.

    Garbage fields degrade: a node without a region counts as "Wiki", a
    non-numeric count never crashes the map.
    """
    regions: dict[str, int] = {}
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        r = str(n.get("region") or "Wiki")
        regions[r] = regions.get(r, 0) + 1
    out: list[tuple[str, str, int]] = []
    # the kit's order is FIXED (the clusters' angles follow it) — sorting
    # by count reshuffled the star map on every refresh
    order = ["Skills", "Memories", "Projects", "Logs", "Concepts",
             "Entities", "Wiki", "Beings"]
    names = [n for n in order if n in regions]
    names += [n for n in regions if n not in names]
    for i, name in enumerate(names):
        count = regions[name]
        key = _REGION_KEY.get(name, _REGION_CYCLE[i % len(_REGION_CYCLE)])
        out.append((name, key, count))
    return out


def hub_of(nodes: list[dict], index: int) -> dict:
    """The hub the ↑↓ keys walk through: the most linked pages first."""
    ranked = sorted(
        [n for n in (nodes or []) if isinstance(n, dict)],
        key=lambda n: -(_n(n.get("indeg")) + _n(n.get("links"))))
    if not ranked:
        return {}
    return ranked[_i(index, 0, len(ranked) - 1)]


# ── F7 ──────────────────────────────────────────────────────────────
class MemTabs(Widget):
    """The F7 sub-tabs: the kit's memory page or the r3-04 history."""

    DEFAULT_CSS = "MemTabs { height: 1; padding: 0 0 0 1; }"

    def __init__(self, on_pick=None, **kw) -> None:
        super().__init__(**kw)
        self._on_pick = on_pick
        self.view = "memory"

    def set_view(self, view: str) -> None:
        self.view = "history" if view == "history" else "memory"
        self.refresh()

    def render(self) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True)
        for i, key in enumerate(("memory", "history")):
            if i:
                t.append("    ")
            on = key == self.view
            t.append("▍" if on else " ", style=p["lav"] if on else p["faint"])
            t.append(key, style=f"bold {p['lav']}" if on else p["muted"])
        return t

    def on_click(self, event) -> None:
        if self._on_pick:
            self._on_pick("history" if event.x >= 11 else "memory")


class MemoryPage(Container):
    """F7 — memory: tiles, the turn history, the activity spark and the
    vault constellation, plus the r3-04 history sub-view. Keys: `/`
    recall · `e` raw bus · `r` refresh · `h` history · ↑↓ walk the hubs
    · esc back."""

    can_focus = True
    BINDINGS = [
        Binding("escape", "mem_esc", "Back"),
        Binding("r", "mem_key('r')", "Refresh"),
        Binding("e", "mem_key('e')", "Raw bus"),
        Binding("slash", "mem_recall", "Recall"),
        Binding("h", "mem_key('h')", "History"),
        Binding("enter", "mem_key('enter')", "Open"),
        Binding("y", "mem_key('y')", "Copy"),
        Binding("x", "mem_key('x')", "Export"),
        Binding("ctrl+f", "mem_key('search')", "Search"),
        Binding("up", "mem_key('up')", "Hub"),
        Binding("down", "mem_key('down')", "Hub"),
    ]

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._q = ""
        self._hits: list[dict] = []
        self._recall_active = False
        self._recall_status = ""
        self._recall_serial = 0
        self._pages: list[dict] = []
        self._items: list[dict] = []
        self._mem: dict = {}
        self._kept = 0
        self._bus: bool | None = None
        self._raw = False
        self._hub = 0
        self._view = "memory"

    # ── layout ──────────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        with Horizontal(id="mem-tiles"):
            for label in ("vault", "concepts", "in prompt", "archive"):
                yield StatTile(label, "—", "", sub="", id=_TILE_ID[label])
        yield MemTabs(self.switch_view, id="mem-subtabs")
        with Horizontal(id="mem-main"):
            with Vertical(id="mem-left"):
                yield Input(placeholder="⌕  recall — search what she "
                                         "remembers", id="recall")
                with card("History", "enter recall · e raw bus",
                          id="history-card"):
                    yield DataTable(id="history", cursor_type="row")
                with card("Activity", "last 60 min · 0 events",
                          id="activity-card"):
                    yield Sparkline([], id="act-spark",
                                    summary_function=max)
            with card("Constellation", "bus :8771 —", id="constellation-card"):
                yield Constellation([], id="mem-constellation")
                yield RegionLegend([], id="mem-legend")
                yield KV([], key_width=6, id="mem-kv")
                yield StateBlock(id="mem-state")
        yield HistoryPanel(id="history-panel")

    def on_mount(self) -> None:
        table = self.query_one("#history", DataTable)
        table.add_columns("time", "heard", "reply")
        # load ONCE at mount too: the page is mounted when the app boots,
        # so the frame carries the vault's own numbers from the start
        # (before, the page stayed EMPTY until its on_show refresh
        # landed — the constellation, the tiles and the history all read
        # "—" for as long as the fetch took).
        self.query_one("#history-panel").display = False
        if _FROZEN:
            from ..app import FROZEN_NOW
            self.query_one("#history-panel", HistoryPanel).absorb(
                HIST.demo_sessions(FROZEN_NOW))
        self.refresh_now()

    def on_show(self) -> None:
        # a LATE on_show must not steal the focus from the page the user
        # moved to (the Show event is queued — the switch may have
        # happened again before it is processed).
        if not self.display:
            return
        # the page keeps the focus (e raw bus · r refresh · ↑↓ hub): the
        # recall field is reached with "/" or a click
        try:
            self.focus()
        except Exception:
            pass

        self._sync_hints()
        self.refresh_now()
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()
        self._timer = self.set_interval(5.0, self.refresh_now)

    def on_hide(self) -> None:
        timer = getattr(self, "_timer", None)
        if timer is not None:
            timer.stop()

    # ── data ────────────────────────────────────────────────────────
    # its OWN worker group: the default group is shared with the other
    # pages' exclusive workers (the settings reload), and "exclusive"
    # then cancelled this refresh mid-flight (the page stayed empty).
    @work(thread=True, exclusive=True, group="memory")
    def refresh_now(self) -> None:
        mem = STORE.ensure("memory") or {}
        tl = STORE.get("timeline") or {}
        items = tl.get("timeline") or tl.get("events") or []
        graph: dict = {}
        recent: dict = {}
        try:
            graph = bus.graph()
        except EngineOffline:
            graph = {}
        try:
            recent = bus.recent(limit=50) or {}
        except EngineOffline:
            recent = {}
        if _FROZEN:
            from ..app import FROZEN_NOW
            hist = HIST.demo_sessions(FROZEN_NOW)
        else:
            hist = HIST.load()
        call_ui(self.app, self._absorb, mem, items, graph, recent, hist)

    def _absorb(self, mem: dict, items: list, graph: dict,
                recent: dict, hist: dict | None = None) -> None:
        self._mem = mem or {}
        self._items = items or []
        nodes = (graph or {}).get("nodes") or []
        self._pages = [n for n in nodes if isinstance(n, dict)]
        self._bus = bool(graph)
        self._kept = len((recent or {}).get("entries") or [])
        if hist is not None:
            with contextlib.suppress(Exception):
                self.query_one("#history-panel", HistoryPanel).absorb(hist)
        self._paint()

    # ── paint ───────────────────────────────────────────────────────
    def refresh_theme(self) -> None:
        """Re-commit the history rows on the current theme.

        The History table's cells bake their colours, so a theme change
        repaints the widget but not the cells — the table kept the night
        palette on the dawn theme (invisible on a white card).
        """
        with contextlib.suppress(Exception):
            self._paint()

    def _paint(self) -> None:
        p = pal(self.app)
        try:
            tiles = mem_tiles(self._mem, self._pages, self._kept)
        except Exception:
            return
        for label, value, unit, sub, tone in tiles:
            try:
                self.query_one(f"#{_TILE_ID[label]}", StatTile).set(
                    value, unit, sub, tone)
            except Exception:
                pass
        self._paint_recall()
        self._paint_history(p)
        self._paint_activity()
        self._paint_constellation(p)

    def _paint_recall(self) -> None:
        """The recall field is a real Input — the kit's own control."""
        try:
            field = self.query_one("#recall", Input)
        except Exception:
            return
        if not field.has_focus and field.value != self._q:
            field.value = self._q

    def _paint_history(self, p: dict) -> None:
        try:
            table = self.query_one("#history", DataTable)
        except Exception:
            return
        table.clear(columns=True)
        width = max(26, table.size.width or 60)
        text_width = max(8, (width - 17)//2)
        table.add_column("time", width=8)
        table.add_column("source" if self._recall_active else "heard", width=text_width)
        table.add_column("match" if self._recall_active else "reply", width=max(8,width-17-text_width))
        if self._recall_active:
            rows = [("—", h.get("title", ""), h.get("path", ""), None)
                    for h in self._hits[:40]]
            if not rows:
                rows = [("—", self._recall_status or "No matching pages", "", None)]
        elif self._raw:
            rows = []
            for e, n, ts in collapse_bursts(list(self._items)):
                kind = str(_field(e, "kind", "type", "event") or "?")
                txt = summary_of(kind, e.get("data") or {})
                cnt = f" ×{n}" if n > 1 else ""
                rows.append((_ts(ts), f"{kind}{cnt}", txt, None))
        else:
            rows = history_rows(group_turns(self._items))
        for at, heard, reply, lat in rows:
            table.add_row(
                Text(at, style=p["faint"]),
                Text(heard or "—", style=p["text"]),
                Text(reply or "—",
                     style=p["muted"] if reply else p["amber"]),
            )
        subtitle = (self._recall_status or "recall hits" if self._recall_active else
                    "raw bus" if self._raw else "enter recall · e raw bus")
        try:
            self.query_one("#history-card").border_subtitle = subtitle
        except Exception:
            pass

    def _paint_activity(self) -> None:
        counts = activity_counts(self._items)
        total = sum(counts)
        try:
            spark = self.query_one("#act-spark", Sparkline)
            spark.data = counts
            from ..activity_view import view
            av=view() or {}
            state=av.get("assistant") or {}
            label=f"last 60 min · {total} events"
            if state and not av.get("stale"):
                label+=f" · {state.get('notes','—')} notes · {state.get('temporary','—')} working"
            self.query_one("#activity-card").border_subtitle=label
        except Exception:
            pass

    def _paint_constellation(self, p: dict) -> None:
        regions = vault_regions(self._pages)
        hubs = len([n for n in self._pages
                    if _n(n.get("indeg")) or _n(n.get("links"))])
        try:
            self.query_one("#mem-constellation", Constellation).regions = \
                regions
            self.query_one("#mem-constellation", Constellation).refresh()
            self.query_one("#mem-legend", RegionLegend).set_regions(regions)
            self.query_one("#mem-legend", RegionLegend).refresh()
        except Exception:
            pass
        # the kit's rule: no state is a blank box — an empty vault (or a
        # dead bus) gets a named state with the keys that help
        with contextlib.suppress(Exception):
            st = self.query_one("#mem-state", StateBlock)
            empty = not self._pages
            st.display = empty
            if empty:
                st.glyph = "✧" if self._bus is not False else "✕"
                st.key = "lav" if self._bus is not False else "rose"
                st.title = "No vault pages yet" if self._bus is not False else "Vault offline"
                st.body = ("Search local notes and conversation history with /. "
                           "Press H to browse earlier sessions.")
                st.hints = [("/", "test recall"), ("F2", "chat")]
        hub = hub_of(self._pages, self._hub)
        hub_txt = ("—"
                   if not hub else
                   f"{hub.get('title') or hub.get('id') or '—'} · "
                   f"{hub.get('region') or 'Wiki'}")
        links = ("—"
                 if not hub else
                 f"{_n(hub.get('links'))} out · cited by "
                 f"{_n(hub.get('indeg'))} · edited {_age(hub.get('mtime'))}")
        try:
            self.query_one("#mem-kv", KV).set_rows([("hub", hub_txt),
                                                    ("links", links)])
            card = self.query_one("#constellation-card")
            card.border_subtitle = (
                f"{len(self._pages)} pages · {hubs} hubs · ↑↓ hub"
                if self._bus else "bus :8771 down — the map is dark, not empty")
        except Exception:
            pass

    # ── views ───────────────────────────────────────────────────────
    def switch_view(self, view: str) -> None:
        self._view = "history" if view == "history" else "memory"
        with contextlib.suppress(Exception):
            self.query_one("#mem-main").display = self._view == "memory"
            self.query_one("#history-panel").display = (
                self._view == "history")
            self.query_one("#mem-subtabs", MemTabs).set_view(self._view)
        self._sync_hints()
        with contextlib.suppress(Exception):
            self.focus()

    def _sync_hints(self) -> None:
        name = ("memory-history" if self._view == "history" else "memory")
        with contextlib.suppress(Exception):
            self.app.query_one("#context-bar").show_page(name)

    def _history(self) -> HistoryPanel:
        return self.query_one("#history-panel", HistoryPanel)

    # ── keys ────────────────────────────────────────────────────────
    def action_mem_esc(self) -> None:
        if self._view == "history":
            self.switch_view("memory")
            return
        self.app.action_page("dash")

    def action_mem_recall(self) -> None:
        """`/` focuses the recall field (the kit's field is always there)."""
        try:
            self.query_one("#recall", Input).focus()
        except Exception:
            pass

    @staticmethod
    def parse_recall(payload: dict) -> list[dict]:
        results = payload.get("results") or ""
        if isinstance(results, list):
            return [r for r in results if isinstance(r, dict) and r.get("title")]
        hits = []
        for line in str(results).splitlines():
            line = line.strip()
            if line.startswith("→") and " — " in line:
                title, path = line[1:].strip().rsplit(" — ", 1)
                hits.append({"title": title.strip(), "path": path.strip()})
        return hits

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "recall":
            return
        event.stop()
        self._q = event.value.strip()
        self._recall_serial += 1
        serial = self._recall_serial
        self._hits = []
        self._recall_active = bool(self._q)
        self._recall_status = "Searching memory…" if self._q else ""
        self._paint()
        self.focus()
        if self._q:
            self._recall_bg(self._q, serial)

    @work(thread=True, exclusive=True, group="memory-recall")
    def _recall_bg(self, query: str, serial: int) -> None:
        hits = [] if _FROZEN else local_hits(query)
        try:
            hits.extend(self.parse_recall(bus.search(query)))
            status = f"{len(hits)} recall hits" if hits else "No matching memories"
        except Exception:
            status = f"{len(hits)} local hits · vault offline" if hits else "No local matches · vault offline"
        call_ui(self.app, self._recall_done, serial, hits, status)

    def _recall_done(self, serial: int, hits: list, status: str) -> None:
        if serial != self._recall_serial:
            return
        self._hits, self._recall_status = hits, status
        self._paint()

    def action_mem_key(self, ch: str) -> None:
        if ch == "r":
            self.refresh_now()
            self.query_one("#history-panel", HistoryPanel).refresh()
            self.app.flash("memory — refreshed")
        elif ch == "h":
            self.switch_view("history" if self._view == "memory"
                             else "memory")
            return
        elif self._view == "history":
            panel = self._history()
            if ch == "up":
                panel.move(-1)
            elif ch == "down":
                panel.move(1)
            elif ch == "enter":
                panel.open_selected()
            elif ch == "y":
                panel.copy_selected()
            elif ch == "x":
                panel.export_selected()
            elif ch == "search":
                panel.search()
            elif ch == "e":
                self.app.flash("raw bus is in the memory view")
            return
        if ch == "e":
            self._raw = not self._raw
            self._recall_active = False
            self._recall_serial += 1
            self._hits = []
            self._paint()
        elif ch == "up":
            self._hub = max(0, self._hub - 1)
            self._paint_constellation(pal(self.app))
        elif ch == "down":
            self._hub += 1
            self._paint_constellation(pal(self.app))


