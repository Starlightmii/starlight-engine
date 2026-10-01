"""F7 Memory — what she remembers. (Re-scoped: the event bus moved out.)

F6/F7 lineage: this page used to render GET /timeline, which is pipeline
telemetry — the same wall the doctor already owns. A panel named MEMORY
must show memory, so the right column is now the memory surface:

    constellation   GET :8771/memory/graph   vault pages, clustered
    recall search   GET :8771/memory/search?q=   → animates the hit
    archive         GET :8771/memory/recent   what she keeps
    history         GET :8760/timeline grouped into TURNS, not raw events

The raw event wall is a debug overlay behind `e` (client-side relocation;
the engine was not touched). pin/forget are NOT wired: the orchestrator
registers exactly three /memory/* routes (search, recent, graph) and
nothing mutates — so there is no endpoint to call, and F7 never writes
config. Bus down (unit starlight-engine is disabled by default) degrades
to a named dead state, never a fake empty sky.

Units: GET :8760/memory counts _SHARED_HISTORY[persona], which is a list
of {role, content} MESSAGES — the engine's key name "turns_per_persona"
is wrong at the source (engines/voice/main.py). F7 labels what it can
verify: msgs.
"""
from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING, cast

from rich.cells import cell_len
from rich.markup import escape
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.timer import Timer
from textual.widgets import Static

from .. import bus, theme
from ..engine import ENGINE, EngineOffline, safe
from ..persona import PERSONAS
from .dash import EVENT_ICON

if TYPE_CHECKING:                      # app owns action_page/flash
    from ..app import StarlightApp

MEM_CSS = """
#mem-grid { height: 1fr; }
#mem-card { width: 1fr; border-right: solid $primary-darken-2; padding: 0 1; }
#mem-stage { width: 2fr; padding: 0 1; }
#mem-sky { height: 11; }
#mem-detail { height: 7; }
#mem-history { height: 1fr; }
"""

OK, WARN, FAIL = (theme.STATUS_GLYPH["ok"], theme.STATUS_GLYPH["warn"],
                  theme.STATUS_GLYPH["err"])
ZEBRA = "#272340"
ROW_W = 58
RECALL_FPS = 15.0          # one bounded redraw per frame, scalar-only
_FROZEN = os.environ.get("TUI4_FROZEN") == "1"

_ICON = {**EVENT_ICON,
         "SpeechDetected": "⌇", "ASRTimeout": "◇", "ASRRetry": "↻",
         "ClapWake": "✶", "CommandReady": "⏺", "VoiceLoopStart": "▶",
         "SpeakerRejected": "✗", "SysmonAlert": "!",
         "MicFrozenRestart": "⌇", "SilenceDetected": "·",
         "ASRSwapRestart": "↻", "ASRRecovered": "◇"}

# region → colour. The vault's real regions, measured from
# /memory/graph (Skills 541, Memories 378, Projects 28, Logs 14,
# Concepts 11, Wiki 8, Entities 3, Beings 3 at build time).
_REGION_COL = {"Skills": theme.DIM, "Memories": theme.MOONLIGHT,
               "Projects": theme.ACCENT, "Logs": theme.SOLAR,
               "Concepts": theme.QUANTA, "Entities": theme.ZERO_TWO,
               "Wiki": theme.HEALTHY, "Beings": theme.ASTRA_ROSE}
_STAR = "▙▘▖▗▚·✦✧∴"      # dimness order (all single-cell, §ROUND-3.1)


# ── small parsers (pure, testable without an app) ───────────────────
def _field(d: dict, *names: str):
    for n in names:
        v = d.get(n)
        if v not in (None, ""):
            return v
    return None


def _f(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _i(v: float, lo: int, hi: int) -> int:
    """Clamp to [lo,hi]. int() guarded so a garbage vault field (string
    indeg, None link count) degrades instead of killing the paint."""
    return max(lo, min(hi, _n(v, lo)))


def _n(v, dflt: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return dflt


def conf(v) -> str:
    """Confidence to 2dp — the ring printed 16 decimals of float noise."""
    return f"{_f(v):.2f}"


def parse_results(raw) -> list[dict]:
    """GET /memory/search returns {"results": "<lines>"} — one string.
    Each line: '→ Title (tag) — Wiki/Path/file.md'. Parse it here; the
    engine exposes no structured recall, and we invent none."""
    if isinstance(raw, dict):
        raw = raw.get("results") or ""
    out: list[dict] = []
    for ln in str(raw).splitlines():
        ln = ln.strip().lstrip("→").strip()
        if not ln:
            continue
        title, _, path = ln.rpartition("—")
        title, tag = (title.rsplit("(", 1) + [""])[:2] if "(" in title \
            else (title, "")
        out.append({"title": title.strip(), "tag": tag.rstrip(") ").strip(),
                    "path": path.strip()})
    return out


def _age(v) -> str:
    try:
        s = max(0.0, time.time() - float(v))
    except (TypeError, ValueError):
        return "—"
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{_n(s // 60)}m"
    if s < 86400:
        return f"{_n(s // 3600)}h"
    return f"{_n(s // 86400)}d"


def _ts(v) -> str:
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(v)))
    except (TypeError, ValueError, OSError):
        return "--:--:--"


def collapse_bursts(events: list[dict]) -> list[tuple[dict, int, float]]:
    """Runs of the SAME event name collapse to (newest, count, oldest ts).

    Generalises the old ConfigChanged-only rule: four WakeDetected in a
    row are one fact ("she woke four times"), not four rows. Order stays
    newest-first.
    """
    rows: list[list] = []
    for e in events:
        k = str(_field(e, "kind", "type", "event") or "?")
        if rows and str(_field(rows[-1][0], "kind", "type", "event")
                        or "?") == k:
            rows[-1][1] += 1
            rows[-1][2] = _field(e, "ts", "time", "timestamp")
            continue
        rows.append([e, 1, None])
    return [(r[0], r[1], r[2]) for r in rows]


def summary_of(kind: str, data: dict) -> str:
    """One-line annotation for an event; numbers rounded at the source."""
    if kind == "SpeechDetected":
        return f"conf {conf(data.get('confidence'))}"
    if kind == "WakeDetected":
        return f"persona={data.get('persona', '?')} conf {conf(data.get('confidence'))}"
    if kind == "SpeakerVerified":
        return f"score {conf(data.get('score'))}"
    if kind == "VoiceLoopComplete":
        t = str(data.get("transcript") or "")[:28]
        return f"“{t}” {conf(data.get('latency'))}s"
    for key in ("persona", "text", "error", "transcript", "changed",
                "mic_muted", "after_swap_restart", "swap_mb", "duration"):
        if data.get(key) not in (None, ""):
            return f"{key}={str(data[key])[:24]}"
    return ""


# ── turn grouping (P3): the event wall read as a conversation ───────
def group_turns(items: list[dict]) -> list[dict]:
    """Collapse the flat ring into turns.

    Rule: a turn opens at VoiceLoopStart (persona) and closes at the next
    VoiceLoopComplete; events between them nest inside it. A complete with
    no matching start still yields a turn (never drop evidence). Newest
    first. This is why F7 no longer needs 45 rows to say "8 exchanges".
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
        if kind == "VoiceLoopStart":       # pragma: no cover (handled above)
            pass
    return list(reversed(turns))


def turn_rows(turns: list[dict], expand: int = -1,
              width: int = ROW_W) -> list[str]:
    """Rendered history rows: [clock] [persona] you→her [lat] [✓/✗].

    One expanded turn nests that turn's own pipeline events — the exact
    content the old wall showed for everything at once.
    """
    out: list[str] = []
    for i, t in enumerate(turns):
        g = getattr(PERSONAS.get(t["persona"]), "glyph", "·")
        lat = f" ⏱{t['lat']:.1f}s" if (t["lat"] or -1) >= 0 else ""
        mark = OK if t["ok"] else WARN
        you = escape(t["you"][:30]) or "—"
        her = escape(t["her"][:38]) or "—"
        out.append(f"{_ts(t['ts'])}  {g} {you} → {her}{lat}  {mark}")
        if i == expand:
            for e, n, _old in collapse_bursts(
                    list(reversed(t["events"]))):
                kind = str(_field(e, "kind", "type", "event") or "?")
                icon = _ICON.get(kind, "·")
                ann = escape(summary_of(kind, e.get("data") or {}))[:40]
                cnt = f" ×{n}" if n > 1 else ""
                out.append(f"    [{theme.DIM}]{_ts(_field(e, 'ts', 'time', 'timestamp'))} "
                           f"{icon} {escape(kind)}{cnt}[/{theme.DIM}]"
                           f"{(' ' + ann) if ann else ''}")
    return out


# ── the constellation (P2): real memory nodes, clustered ────────────
def layout(nodes: list[dict], w: int, h: int,
           cap: int = 64) -> list[tuple[int, int, dict]]:
    """Deterministic star field: region bands, hubs first, no RNG.

    Nodes are sorted by (indeg+links) so the visible sky is the vault's
    hubs; each region owns a contiguous column band, which is what makes
    it read as clusters instead of confetti. Frozen-safe: same input →
    same pixels, so the golden can't drift.
    """
    if not nodes or w < 8 or h < 3:
        return []
    ranked = sorted(nodes, key=lambda n: -(_n(n.get("indeg"))
                                           + _n(n.get("links"))))[:cap]
    regions: dict[str, list[dict]] = {}
    for n in ranked:
        regions.setdefault(str(n.get("region") or "Wiki"), []).append(n)
    order = sorted(regions, key=lambda r: -len(regions[r]))
    bands, span = {}, max(4, w // max(1, len(order)))
    x = 0
    for r in order:
        bands[r] = (x, min(w, x + span))
        x = min(w - 2, x + span)
    out: list[tuple[int, int, dict]] = []
    for r, members in ((r, regions[r]) for r in order):
        lo, hi = bands[r]
        hi = max(lo + 1, hi)
        for j, n in enumerate(members):
            c = lo + ((j * 5 + (j // 3) * 2) % max(1, hi - lo))
            row = (j * 3 + (j // 2)) % h
            out.append((_i(c, 0, w - 1), _i(row, 0, h - 1), n))
    return out


def recall_phase(t: float, ncand: int) -> tuple[str, int]:
    """Scalar animator: (phase, how_many_candidates_are_lit).

    pulse → ring → candidates light in sequence → winner → lit path →
    decay. Pure so a test can drive every frame without a terminal, and
    no layout is rebuilt per tick (the field is static; only marks move).
    """
    seq = 0.18 * max(1, ncand)
    if t < 0.35:
        return "pulse", 0
    if t < 0.7:
        return "ring", 0
    if t < 0.7 + seq:
        return "candidates", _i((t - 0.7) / 0.18, 1, max(1, ncand))
    if t < 1.1 + seq:
        return "winner", ncand
    if t < 1.7 + seq:
        return "path", ncand
    if t < 2.5 + seq:
        return "decay", ncand
    return "idle", 0


def sky_field(stars, w: int, h: int, lit: frozenset[int] = frozenset(),
              win: int = -1, focus: int = -1) -> list[str]:
    """Render the field; lit/win/focus override the base glyph."""
    grid = [[" "] * w for _ in range(h)]
    for i, (c, r, n) in enumerate(stars):
        col = _REGION_COL.get(str(n.get("region")), theme.DIM)
        if i == win:
            cell, cc = "★", theme.ACCENT
        elif i == focus:
            cell, cc = "◆", theme.HEALTHY
        elif i in lit:
            cell, cc = "✦", theme.WAITING
        else:
            rank = _n(n.get("indeg")) + _n(n.get("links"))
            cell, cc = _STAR[_i(rank % len(_STAR), 1, len(_STAR) - 1)], col
        grid[r][c] = f"[{cc}]{cell}[/{cc}]"
    return ["".join(row).rstrip() for row in grid]


# ── left card: banks + working set vs archive ──────────────────────
def memory_card(mem: dict, q: str = "", hits: list[dict] | None = None,
                bus_ok: bool | None = None, graph_n: int = 0,
                recent_n: int = 0) -> str:
    if not mem:
        return ("  " + theme.offline_line("engine :8760") + "\n"
                f"  [{theme.DIM}]she can't recall what she can't hear"
                f"[/{theme.DIM}]")
    if not mem.get("loaded", False):
        return (f"  {WARN} memory store not loaded\n"
                f"  [{theme.DIM}]{escape(str(mem.get('error') or ''))}"
                f"[/{theme.DIM}]")
    rows: list[str] = []
    # BANKS — labelled msgs: _SHARED_HISTORY holds {role,content} entries,
    # so the engine's key name "turns" is not what it counts.
    banks = mem.get("turns_per_persona") or {}
    for name, n in sorted(banks.items()):
        g = getattr(PERSONAS.get(name), "glyph", "·")
        rows.append(f"  {g} {escape(name):<10}"
                    f"[{theme.MOONLIGHT}]{n}[/{theme.MOONLIGHT}]"
                    f" msgs in context")
    tot = _field(mem, "total_msgs")
    log_n = _field(mem, "log_entries")
    if tot is not None:
        rows.append(f"  [{theme.DIM}]━━ working set[/{theme.DIM}]")
        rows.append(f"  Σ  [{theme.MOONLIGHT}]{tot}[/{theme.MOONLIGHT}]"
                    f" msgs · live in the prompt")
    if log_n is not None:
        rows.append(f"  ⌸  [{theme.MOONLIGHT}]{log_n}[/{theme.MOONLIGHT}]"
                    f" archive entries · on disk")
    # RECALL — the search box + its results, in the void that used to be
    # empty pink bleed under ACTIVITY.
    rows.append(f"  [{theme.DIM}]━━ recall[/{theme.DIM}]")
    shown = escape(q) if q else "_"
    rows.append(f"  [{theme.ACCENT}]⌕ {shown}[/]"
                + (f"  [{theme.DIM}]{len(hits or [])} hits[/{theme.DIM}]"
                   if q else f"  [{theme.DIM}]type to search[/{theme.DIM}]"))
    for i, h in enumerate((hits or [])[:5]):
        col = theme.HEALTHY if i == 0 else theme.MOONLIGHT
        star = "★" if i == 0 else "·"
        rows.append(f"    {star} [{col}]{escape(h['title'][:26])}"
                    f"[/{col}]")
    # BUS — name the orchestrator state instead of showing a sky that isn't
    if bus_ok:
        state = f"{OK} bus :8771"
    elif bus_ok is None:
        state = f"{WARN} bus :8771 —"
    else:
        state = f"{FAIL} bus :8771"
    rows.append(f"  [{theme.DIM}]━━ vault[/{theme.DIM}]")
    rows.append(f"  {state}"
                + (f" · {graph_n} pages · {recent_n} kept" if bus_ok
                   else f" [{theme.DIM}]start starlight-engine"
                        f" to see the sky[/]"))
    return "\n".join(rows)


def activity_graph(items: list[dict], buckets: int = 24,
                   span_s: float = 3600.0) -> str:
    now = time.time()
    t0 = now - span_s
    step = span_s / buckets
    counts = [0] * buckets
    for e in items:
        tv = _field(e, "ts", "time", "timestamp")
        if tv is None:
            continue
        try:
            tv = float(tv)
        except (TypeError, ValueError):
            continue
        if tv < t0:
            continue
        counts[_i((tv - t0) / step, 0, buckets - 1)] += 1
    peak = max(counts) if counts else 0
    total = 0
    for c in counts:
        total += c
    cells = []
    for c in counts:
        if not peak or not c:
            cells.append(f"[{theme.DIM}]·[/{theme.DIM}]")
        else:
            lvl = _i(c / peak * 7, 0, 7)
            col = (theme.ACCENT if lvl >= 5 else theme.MOONLIGHT
                   if lvl >= 3 else theme.WAITING)
            cells.append(f"[{col}]{'▁▂▃▄▅▆▇█'[lvl]}[/{col}]")
    label = (f"last {span_s / 60:.0f} min · {total} events"
             if peak else f"last {span_s / 60:.0f} min · quiet")
    return "  " + "".join(cells) + f"\n  [{theme.DIM}]{label}[/{theme.DIM}]"


# ── the moved event wall (debug overlay on e) ──────────────────────
def event_wall(items: list[dict], width: int = ROW_W) -> str:
    ring = len(items)
    evs = list(reversed(items[-60:]))
    rows = []
    for e, n, old in collapse_bursts(evs):
        kind = str(_field(e, "kind", "type", "event") or "?")
        ann = escape(summary_of(kind, e.get("data") or {}))[:44]
        span = (f" ×{n} ({_ts(_field(e, 'ts', 'time', 'timestamp'))}"
                f"–{_ts(old)})" if n > 1 else "")
        rows.append(f"  {_ts(_field(e, 'ts', 'time', 'timestamp'))}"
                    f"  [{_age(_field(e, 'ts', 'time', 'timestamp'))}]"
                    f" {_ICON.get(kind, '·')} {escape(kind)[:17]}{span}"
                    f" {ann}")
    cap = (f"\n  [{theme.DIM}]ring holds the last {ring} events"
           f" (engine cap, not a 60-min window)[/{theme.DIM}]"
           if ring >= 100 else "")
    body = "\n".join(rows[:max(3, width // 2)])
    return f"[b]EVENT BUS[/b] — telemetry, moved here from F7\n{body}{cap}"


class SkyPane(Static):
    """The constellation. Owns its width so the field re-lays on resize."""
    _w, _h = ROW_W, 5

    def on_resize(self, event) -> None:
        self._w = max(12, event.size.width - 2)
        self._h = max(3, event.size.height - 2)


class MemoryPage(Static):
    """F7 — memory: sky + recall + detail + grouped turns. `e` = raw bus."""

    can_focus = True
    DEFAULT_CSS = MEM_CSS
    BINDINGS = [
        ("escape", "mem_esc", "Back"),
        ("r", "mem_key('r')", "Refresh"),
        ("e", "mem_key('e')", "Event bus"),
        ("d", "mem_key('d')", "Detail"),
        ("up", "mem_key('up')", "Up"),
        ("down", "mem_key('down')", "Down"),
        ("enter", "mem_key('enter')", "Recall"),
        ("backspace", "mem_key('backspace')", "Delete"),
        *[(c, f"mem_key('{c}')", "")
          for c in ("slash", "full_stop", "underscore", "minus",
                    "colon", "apostrophe", "space", "at_sign")],
        *[(d, f"mem_key('{d}')", "") for d in "0123456789"],
        *[(c, f"mem_key('{c}')", "") for c in
          "abcdefghijklmnopqrstuvwxyz"],
    ]

    def __init__(self, **kw) -> None:
        super().__init__("", **kw)
        self._q = ""
        self._hits: list[dict] = []
        self._pages: list[dict] = []
        self._stars: list[tuple[int, int, dict]] = []
        self._focus = -1
        self._recent: list[dict] = []
        self._items: list[dict] = []
        self._mem: dict = {}
        self._bus: bool | None = None
        self._dbg = False
        self._expand = -1
        self._recall_t: float | None = None
        self._rt: Timer | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="mem-grid"):
            yield Vertical(Static("...", id="mem-card"))
            with Vertical(id="mem-stage"):
                yield SkyPane("...", id="mem-sky")
                yield Static("...", id="mem-detail")
                yield Static("...", id="mem-history")

    def on_show(self) -> None:
        t = getattr(self, "_timer", None)
        if t is not None:
            t.stop()
        self.refresh_now()
        self._timer = self.set_interval(5.0, self.refresh_now)

    def on_hide(self) -> None:
        # §rules: the animation must pause when hidden, not spin unseen.
        self._stop_recall()

    # ── data ────────────────────────────────────────────────────────
    @work(thread=True, exclusive=True)
    def refresh_now(self) -> None:
        mem = safe(ENGINE.memory, {}) or {}
        tl = safe(ENGINE.timeline, {}) or {}
        items = tl.get("timeline") or tl.get("events") or []
        graph: dict = {}
        recent: dict = {}
        try:
            graph = bus.graph()
            self._bus = True
        except EngineOffline:
            self._bus = False
        if self._bus:
            recent = safe(bus.recent, {}) or {}
        self.app.call_from_thread(self._absorb, mem, items, graph, recent)

    def _absorb(self, mem: dict, items: list, graph: dict,
                recent: dict) -> None:
        self._mem, self._items = mem, items
        nodes = (graph or {}).get("nodes") or []
        if nodes:
            self._pages = nodes
            self._focus = self._focus if 0 <= self._focus < len(nodes) \
                else (0 if nodes else -1)
            sky = self.query_one("#mem-sky", SkyPane)
            self._stars = layout(self._pages, sky._w, sky._h)
        self._recent = (recent or {}).get("entries") or []
        self._paint()

    def _paint(self) -> None:
        live = bool(self._mem.get("loaded"))
        state = (f"{OK} live" if live else f"{WARN} no store"
                 if self._mem else f"{FAIL} offline")
        banks = self._mem.get("turns_per_persona") or {}
        n_ctx = 0
        for v in banks.values():
            n_ctx += _n(v)
        card = (f"[b]MEMORY[/b]  {state}"
                + (f" · {n_ctx} msgs" if live else "") + "\n"
                + memory_card(self._mem, self._q, self._hits, self._bus,
                              len(self._pages), len(self._recent)))
        if live:
            card += "\n\n[b]ACTIVITY[/b]\n" + activity_graph(self._items)
        self.query_one("#mem-card", Static).update(card)
        self._paint_sky()
        self._paint_detail()
        self._paint_history()

    # ── sky + recall animation ──────────────────────────────────────
    def _paint_sky(self, phase: str = "idle", lit: int = 0) -> None:
        sky = self.query_one("#mem-sky", SkyPane)
        if self._bus is None:
            sky.update(f"[b]CONSTELLATION[/b]  {WARN} reading vault…")
            return
        if not self._bus:
            sky.update(f"[b]CONSTELLATION[/b]\n"
                       f"  {FAIL} bus :8771 down — the sky is dark, not empty\n"
                       f"  [{theme.DIM}]memory lives on the orchestrator"
                       f" (unit starlight-engine); start it and this fills"
                       f"[/]\n"
                       f"  [{theme.DIM}]recall still works on the archive"
                       f" below[/]")
            return
        if not self._pages:
            sky.update(f"[b]CONSTELLATION[/b]\n  {WARN} vault graph empty")
            return
        win = 0 if phase in ("winner", "path", "decay") and self._hits \
            else -1
        cand = set(range(min(lit, len(self._stars)))) if phase == \
            "candidates" else (set(range(1, min(4, len(self._stars))))
                               if phase in ("ring", "pulse") else set())
        rows = sky_field(self._stars, sky._w, sky._h, frozenset(cand),
                         win, self._focus)
        head = (f"[b]CONSTELLATION[/b] — {len(self._pages)} vault pages"
                f" · {len(self._stars)} hubs shown")
        if phase != "idle":
            head += f"  [{theme.WAITING}]◉ {phase}[/]"
        legend = "  ".join(f"[{c}]{r}[/]" for r, c in
                           list(_REGION_COL.items())[:6])
        sky.update(head + "\n" + "\n".join(rows)
                   + f"\n[{theme.DIM}]{legend}[/]")

    def _start_recall(self) -> None:
        if not self._hits or not self._stars or _FROZEN:
            return
        self._stop_recall()
        self._recall_t = time.monotonic()
        self._rt = self.set_interval(1.0 / RECALL_FPS, self._tick_recall)

    def _stop_recall(self) -> None:
        rt, self._rt = self._rt, None
        if rt is not None:
            rt.stop()
        self._recall_t = None

    def _tick_recall(self) -> None:
        if self._recall_t is None:
            self._stop_recall()
            return
        t = time.monotonic() - self._recall_t
        phase, lit = recall_phase(t, min(4, len(self._hits)))
        self._paint_sky(phase, lit)
        if phase == "idle":
            self._stop_recall()
            self._paint_sky()

    # ── detail + history ────────────────────────────────────────────
    def _paint_detail(self) -> None:
        d = self.query_one("#mem-detail", Static)
        if self._hits:
            lines = [f"[b]RECALL[/b] — ⌕ {escape(self._q)}"]
            for i, h in enumerate(self._hits[:5]):
                col = theme.HEALTHY if i == 0 else theme.MOONLIGHT
                g = "★" if i == 0 else "·"
                lines.append(f"  {g} [{col}]{escape(h['title'][:40])}[/]"
                             f"  [{theme.DIM}]{escape((h['path'] or '')[:34])}"
                             f"[/]")
            if len(lines) == 1:
                lines.append(f"  [{theme.DIM}]nothing matched — the vault"
                             f" has no page like that[/]")
            d.update("\n".join(lines))
            return
        if 0 <= self._focus < len(self._pages):
            n = self._pages[self._focus]
            m = _age(n.get("mtime"))
            d.update(f"[b]NODE[/b] — {escape(str(n.get('title'))[:48])}\n"
                     f"  region [{theme.MOONLIGHT}]{escape(str(n.get('region')))}"
                     f"[/] · links [{theme.MOONLIGHT}]{n.get('links')}"
                     f"[/] · cited by [{theme.MOONLIGHT}]{n.get('indeg')}"
                     f"[/] · edited {m} ago\n"
                     f"  [{theme.DIM}]{escape(str(n.get('id'))[:64])}[/]"
                     f"  [{theme.DIM}]↑↓ page · e raw bus[/]")
            return
        d.update(f"[b]RECALL[/b]\n  [{theme.DIM}]type ⌕ to search what she"
                 f" remembers · ↑↓ a star to open it[/]")

    def _paint_history(self) -> None:
        h = self.query_one("#mem-history", Static)
        wide = self.query_one("#mem-sky", SkyPane)._w
        if self._dbg:
            h.update(event_wall(self._items, wide)
                     if self._items else
                     f"[b]EVENT BUS[/b]\n  {FAIL} no events — engine offline")
            return
        if not self._items:
            h.update(f"[b]HISTORY[/b]\n  [{theme.DIM}]◌ nothing remembered"
                     f" yet[/]\n  [{theme.MOONLIGHT}]say something — it"
                     f" lands here[/]")
            return
        turns = group_turns(self._items)
        rows = turn_rows(turns, self._expand, wide)
        n_ev = len(self._items)
        h.update(f"[b]HISTORY[/b] — {len(turns)} turns from {n_ev} events"
                 f" · ↑↓ page · enter recall · e raw bus\n"
                 + "\n".join(rows[:18]))

    # ── input ───────────────────────────────────────────────────────
    _KEYMAP = {"slash": "/", "full_stop": ".", "underscore": "_",
               "minus": "-", "colon": ":", "apostrophe": "'",
               "space": " ", "at_sign": "@"}

    def action_mem_key(self, ch: str) -> None:
        if ch == "r":
            self.refresh_now()
            return
        if ch == "e":
            self._dbg = not self._dbg      # the bus wall, relocated
            self._paint_history()
            return
        if ch == "d":
            self._hits = []
            self._stop_recall()
            self._paint_detail()
            return
        if ch == "up":
            self._move(-1)
            return
        if ch == "down":
            self._move(1)
            return
        if ch == "enter":
            if self._q.strip():
                self._search()
            else:
                self._dbg = not self._dbg
            return
        if ch == "backspace":
            self._q = self._q[:-1]
            self._hits = []
            self._paint()
            return
        c = self._KEYMAP.get(ch, ch)
        if len(c) == 1 and (c.isalnum() or c in " ./_:-'"):
            self._q += c
            self._hits = []
            self._paint()

    def action_mem_esc(self) -> None:
        if self._dbg:
            self._dbg = False
            self._paint_history()
            return
        if self._q:
            self._q, self._hits = "", []
            self._stop_recall()
            self._paint()
            return
        cast("StarlightApp", self.app).action_page("dash")

    def _move(self, d: int) -> None:
        if self._hits:
            return
        n = len(self._pages)
        if not n:
            return
        self._focus = 0 if self._focus < 0 else (self._focus + d) % n
        self._paint()

    @work(thread=True, exclusive=True)
    def _search(self) -> None:
        q = self._q.strip()
        if not q:
            return
        try:
            raw = bus.search(q)
        except EngineOffline:
            self.app.call_from_thread(self._no_bus)
            return
        self.app.call_from_thread(self._show_hits, parse_results(raw), q)

    def _no_bus(self) -> None:
        self._hits = []
        self._bus = False
        self._paint()
        cast("StarlightApp", self.app).flash(
            "bus :8771 down — recall needs the orchestrator")

    def _show_hits(self, hits: list[dict], q: str) -> None:
        if q != self._q.strip():
            return
        self._hits = hits
        self._dbg = False
        self._paint()
        self._start_recall()

    def on_key(self, event) -> None:
        # typing wins over page switches: a bare letter would otherwise
        # bubble to f1..f9/app bindings and move pages mid-query.
        k = event.key
        if k in ("f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9",
                 "tab", "shift+tab", "ctrl+c", "ctrl+p", "ctrl+d",
                 "ctrl+g", "ctrl+o", "ctrl+s"):
            event.prevent_default()
            event.stop()


# ── standalone proof (no framework) ────────────────────────────────
def _selfcheck() -> None:
    # units are labelled honestly: the engine counts msgs, not turns
    card = memory_card({"loaded": True, "turns_per_persona":
                        {"moonlight": 52, "zero_two": 23},
                        "total_msgs": 75, "log_entries": 2045})
    assert "75" in card and "msgs" in card and "archive" in card
    assert "turns in context" not in card
    # burst collapse generalises beyond ConfigChanged
    burst = [{"event": "WakeDetected", "timestamp": 10 - i,
              "data": {"persona": "moonlight"}} for i in range(4)]
    rows = collapse_bursts(list(reversed(burst)))
    assert len(rows) == 1 and rows[0][1] == 4, rows
    # turns: start…complete is ONE row, not six
    tl = [{"event": "WakeDetected", "timestamp": 1.0, "data": {}},
          {"event": "VoiceLoopStart", "timestamp": 2.0,
           "data": {"persona": "moonlight"}},
          {"event": "CommandReady", "timestamp": 2.5, "data": {}},
          {"event": "VoiceLoopComplete", "timestamp": 3.0,
           "data": {"transcript": "hi", "response": "hey",
                    "latency": "1.5"}},
          {"event": "VoiceLoopStart", "timestamp": 4.0,
           "data": {"persona": "zero_two"}},
          {"event": "VoiceLoopComplete", "timestamp": 5.0,
           "data": {"transcript": "x", "response": "", "latency": "2"}}]
    ts = group_turns(tl)
    assert len(ts) == 2, ts                        # 6 events -> 2 turns
    assert ts[1]["you"] == "hi" and ts[1]["ok"], ts  # newest-first order
    assert ts[1]["ok"] and not ts[0]["ok"]           # empty reply = warn
    assert len(ts[1]["events"]) == 3                 # nested pipeline rows
    r = turn_rows(ts)[1]                           # the moonlight turn
    assert "hi" in r and "hey" in r and "1.5s" in r, r
    # noise: 16-decimal confidence renders as 2
    assert conf("0.5696610808372498") == "0.57"
    assert "conf 0.57" in summary_of("SpeechDetected",
                                     {"confidence": 0.5696610808372498})
    # search returns one string; parse it into rows
    hits = parse_results({"results":
                          "→ Voice Loop (log) — Wiki/Logs/loop.md\n"
                          "  → Other (concept) — Wiki/Concepts/o.md"})
    assert len(hits) == 2 and hits[0]["title"] == "Voice Loop", hits
    assert hits[0]["tag"] == "log" and hits[0]["path"].endswith("loop.md")
    # recall animator is a strict phase sequence, scalar only
    seq = [recall_phase(t / 20.0 * 3.0, 3)[0] for t in range(21)]
    for want in ("pulse", "ring", "candidates", "winner", "path", "decay"):
        assert want in seq, f"{want} missing from {seq}"
    assert recall_phase(4.0, 3)[0] == "idle"        # it terminates
    assert seq.index("candidates") < seq.index("winner") < seq.index("path")
    # layout: deterministic, bounded, single-cell safe
    nodes = [{"id": f"n{i}", "title": f"t{i}", "region": "Memories",
              "links": i, "indeg": 0, "mtime": 0} for i in range(80)]
    a = layout(nodes, 60, 9)
    assert len(a) == len(layout(nodes, 60, 9)) == 64, len(a)
    assert all(0 <= c < 60 and 0 <= r < 9 for c, r, _ in a)
    assert layout([], 60, 9) == [] and layout(nodes, 4, 9) == []
    sky = sky_field(a, 60, 9, frozenset({1}), 2, 3)
    assert len(sky) == 9
    import re as _re
    assert all(cell_len(_re.sub(r"\[/?[a-zA-Z#0-9]+\]", "", s)) <= 60
               for s in sky)
    # bus down is named, never rendered as an empty sky
    dark = memory_card({"loaded": True, "turns_per_persona": {},
                        "total_msgs": 0, "log_entries": 0},
                       bus_ok=False)
    assert "bus :8771" in dark
    # the moved wall states its cap instead of pretending a time window
    wall = event_wall([{"event": "WakeDetected", "timestamp": i * 1.0,
                        "data": {}} for i in range(1, 101)])
    assert "EVENT BUS" in wall and "engine cap" in wall
    print("F7 selfcheck: all assertions passed")


if __name__ == "__main__":
    _selfcheck()
