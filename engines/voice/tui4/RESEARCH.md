# tui4 RESEARCH — Textual TUI patterns digest (2026-09-04)

**Method / provenance:** 4 planned web-research subagents died to provider outages (503 / context overflow) twice; material below was gathered **directly** and is graded by how it was verified:

- **[SOURCE]** — read from the pinned install itself (`/opt/starlight-venvs/moonlight-v2/.../textual/`, v0.89.1): authoritative for our version.
- **[DOCS]** — official textual.textualize.io pages (cached during research).
- **[SHOWCASE]** — real repo source (URL + file read).

Textual version: **0.89.1** (pinned, moonlight venv). Everything below marked [SOURCE] works on 0.89.1 exactly; [DOCS] items were checked against 0.89-era doc pages.

---

## 1 · Motion

### 1.1 `styles.animate()` / `widget.animate()` — the one animation primitive [SOURCE]
`Animator.animate(obj, attribute, value, *, duration, speed, easing, delay, on_complete, level)` — verified signature in `_animator.py`. Defaults: `DEFAULT_EASING = "in_out_cubic"`, `DEFAULT_SCROLL_EASING = "out_cubic"` (`_easing.py`). Works on styles (`opacity`, `offset`, colors) and any numeric attribute.
```python
self.query_one("#speak-bar").styles.animate("opacity", 1.0, duration=0.4)
self.query_one("#listen-panel").animate("offset_x", 0, duration=0.3, easing="out_cubic")
```
https://textual.textualize.io/guide/animations/ — **adopt** (tui4 already uses `styles.animate` for page fades; extend to panel reveals).

### 1.2 Easing catalogue available on 0.89.1 [SOURCE]
`_easing.py` EASING dict: `linear, in_cubic, out_cubic, in_out_cubic, in_expo, out_expo, in_out_expo, in_circ, out_circ, in_out_circ, in_back, out_back, in_out_back, in_elastic, out_elastic, in_out_elastic, in_bounce, out_bounce, in_out_bounce`. Preview all with `textual easing` (textual-dev). Taste rule: `out_cubic` for movement, `in_out_cubic` for fades; **avoid elastic/bounce** (reads toy-ish, user hates gimmicky).
— **adopt** (name specific easings in theme.tcss transitions).

### 1.3 TCSS `transition:` property [SOURCE]
`css/transition.py`: `Transition(duration=1.0, easing="linear", delay=0.0)` — in TCSS written `transition: 0.4s in_out_cubic;`. Applies to animatable style properties when they change (e.g. border color, background). Cheapest way to make every state change smooth app-wide:
```tcss
PipelineChip { transition: 0.3s in_out_cubic; }
PipelineChip.-live { background: $accent; }
```
— **adopt** (chips + meters in `theme.tcss`).

### 1.4 Timers: `set_interval` / `set_timer` (+ `@work`) [SOURCE][DOCS]
Polling loops belong on `self.set_interval(0.5, self._poll)` inside the widget (auto-cancelled on unmount) — matches current DashPage/chat pattern; `@work(exclusive=True)` for async fetches so a slow HTTP call can't overlap itself.
```python
@work(exclusive=True)
async def _poll(self) -> None: ...
def on_mount(self) -> None: self.set_interval(0.5, self._poll)
```
https://textual.textualize.io/guide/timers/ + `textual.timer` — **adopt** (guard `_poll` with `@work(exclusive=True)`).

### 1.5 `TEXTUAL_ANIMATIONS` env kill-switch [SOURCE]
`textual.types.AnimationLevel = Literal['none','basic','full']`; every `animate(..., level=...)` call is gated by it. Over SSH / low-end terms users can set `TEXTUAL_ANIMATIONS=none` and the app stays functional. — **adopt** (pass `level="basic"` for decorative pulses so they degrade first).

### 1.6 Bar-fill animation trick [DOCS]
No native "animate a ProgressBar to N" in 0.89 (bar `<widget>_bar.py` is absent from 0.89.1 — verified; ProgressBar exists but its animation is manual). Pattern: drive `Bar`-style meters by animating a float attribute and rendering it — reactive smart-refresh does the rest (see 3.2).
— **adapt** (already hand-rolling `█░` bars in theme.bar; make the level a reactive attr, not a string rebuild).

## 2 · Composition

### 2.1 Dock fixed chrome, fill the rest with 1fr [DOCS]
Docked widgets (header/footer/rail) never scroll away; body gets `width: 1fr; height: 1fr`. Shell stays identical at 100×30 and 80×24. — **adopt** (topbar/speak-bar already docked ✓; keep any new chrome docked, never in-flow).
https://textual.textualize.io/styles/dock/

### 2.2 Grid with auto-grown rows + row-span/column-span [DOCS]
`layout: grid; grid-size: 3` (columns only → rows appear on demand), `grid-columns: auto 1fr 1fr`, `grid-gutter: 1`; `#feed { column-span: 2 }`, `#listen { row-span: 2 }` + optional `tint: magenta 40%` highlight. One flat container replaces nested H/V nesting and reflows (not overflows) when narrow. — **adopt** (`#dash-grid` already a grid; switch ListenPanel to `row-span: 2` at 80×24 via a media-width rule).
https://textual.textualize.io/guide/layout/

### 2.3 Panel `border_title` / `border_subtitle` for labeled cards [SHOWCASE]
Real dashboards label panels via border titles instead of burning a row: verified pattern in Textualize docs/examples and used across showcase apps; 0.89 supports `border_title` on any widget with a border.
```python
Panel(...)  # or Static with border
widget.border_title = "PIPELINE"
widget.border_subtitle = "live"
```
— **adopt** (`listen-panel`, `event-feed`, `speak-bar` labels move into border titles → frees a row at 80×24).

### 2.4 RichLog for append-only feeds [SOURCE]
`RichLog.write(content, shrink=True, scroll_end=None)` + `clear()` verified in `_rich_log.py`; `overflow-y: scroll` in its DEFAULT_CSS, auto_scroll, animated pinning. Better than Static text-rebuild for the event bus (no full re-render, keeps scrollback, colors per line via Rich markup). — **adopt** (replace `EventFeed(Static)` string rebuild with RichLog).
https://textual.textualize.io/widgets/rich_log/

### 2.5 Real `Sparkline` widget with component-class colors [SOURCE]
`Sparkline(data)` exists in 0.89.1 with `sparkline--max-color` / `sparkline--min-color` component classes (verified in `_sparkline.py`) — replaces the hand-drawn `▁▁▁▁▁` row in DashPage with proper color interpolation (moonlight purple → cyan).
```tcss
Sparkline { color: #C4B5FD; }
Sparkline > .sparkline--max-color { color: #67E8F9; }
```
— **adopt** (`pages/dash.py` RMS row).

### 2.6 Dynamic-height rows: `height: auto` + `content-align` [DOCS]
Rows that grow with content (`height: auto`) keep dense panels tight at 80×24; combine with `min-height: 3` so borders never collapse. — **adopt** (event feed + chat log rows).

## 3 · Showcase steals

### 3.1 cronboard (★1447, antoniorodr/cronboard) [SHOWCASE]
Read: `src/cronboard/app.py`, `src/cronboard/themes/everforest_dark_hard.py`, `tests/conftest.py`.
- **Custom Theme object** registered at `on_mount`: `self.register_theme(Theme(name=..., primary, secondary, accent, foreground, background, success, warning, error, surface))` — then `$accent` etc. work everywhere in TCSS. Cleaner than tui4's hand-formatted f-string colors: map theme.py tokens into a real Theme so TCSS can use `$primary`.
- **ASCII-art title Label** (their block-letter logo as a 3-line Label) — matches our 🌙 STARLIGHT VOICE brand row; keep ours, it's equivalent.
- **Test fixtures**: `@pytest_asyncio.fixture async def pilot(app)` wrapping `app.run_test()` — the clean pytest-native shape for our Pilot suites.
https://github.com/antoniorodr/cronboard — **adopt** (Theme object + pilot fixture).

### 3.2 Reactive-driven rendering, not string rebuilds [DOCS]
Reactivity guide: reactive attrs auto-refresh only the affected widget ("smart refresh"), batch multiple changes into one refresh; `watch_x(old, new)` hooks for side effects; `always_update=True` to force; `refresh=... / layout=True` to control scope. This is THE fix for re-render storms: DashPage currently rebuilds big f-string bodies every 0.5s — move each meter to its own small widget with reactive attrs. — **adopt** (incrementally: chips first).
https://textual.textualize.io/guide/reactivity/

### 3.3 Textual's own widget examples as reference bank [SHOWCASE]
`Textualize/textual` `docs/examples/widgets/` — 89 files (button.py, data_table.py, sparkline…) each a minimal single-feature app; fastest lookup when building any widget. https://github.com/Textualize/textual/tree/main/docs/examples/widgets — **adopt** as standing reference.

## 4 · Perf + Tests

### 4.1 `run_test()` + Pilot is the official harness [DOCS]
Headless context manager; `pilot.press/click/pause`, size override via `run_test(size=(w,h))`. tui4's smoke/live suites already conform; formalize as pytest fixtures (3.1). — **adopt**.
https://textual.textualize.io/guide/testing/

### 4.2 Snapshot testing with pytest-textual-snapshot [DOCS]
`pip install pytest-textual-snapshot`; then:
```python
def test_dash(snap_compare):
    assert snap_compare("engines/voice/tui4/__main__.py",
                        terminal_size=(100, 30), press=["1"])
```
Golden run: `pytest --snapshot-update` **only after eyeballing the HTML report**; later runs diff automatically; report is an HTML artifact (pairs with our SVG export habit). — **adopt** (add as new test layer; don't replace smoke).
https://github.com/Textualize/pytest-textual-snapshot

### 4.3 `export_screenshot()` stays the SVG look-check loop [SOURCE][DOCS]
Documented app method, used in P6/a4 already; keep as the manual pre-snapshot check. — **keep**.

### 4.4 Poll + refresh discipline [DOCS]
- One `set_interval` per widget (already true), fetch via `@work(exclusive=True)` (1.4).
- Mutate reactives, never `remove/re-add` widgets in the poll path (recompose is the nuclear option — reactivity guide).
- Batch: multiple reactive writes = one refresh automatically (3.2). — **adopt**.

### 4.5 Upgrade-candidates (parked; do NOT act now)
Anything relying on ≥0.90/1.x (new Theme API tweaks, `Bar` widget, newer animator internals). Revisit only if/when the pin is bumped. Each doc page checked was the 0.89-era version; the pinned-source checks above are the ground truth.

---

## Top 5 quick wins (taste-filtered: animated + dense, zero sci-fi)

| # | Win | File | Effort | Payoff |
|---|-----|------|--------|--------|
| 1 | TCSS `transition:` on chips/meters (1.3) | `theme.tcss` | S | every state change glides; feels alive immediately |
| 2 | EventFeed → RichLog with scroll_end (2.4) | `pages/dash.py` | M | true scrollback feed, per-line colors, cheaper ticks |
| 3 | Real Sparkline + component colors (2.5) | `pages/dash.py`, `theme.tcss` | S | RMS row gains color interpolation, drops hand-drawn chars |
| 4 | Register a real `Theme` object (3.1) | `theme.py`/`app.py` | S | `$primary/$accent` usable in all TCSS; palette stays single-source |
| 5 | Snapshot test layer (4.2) | `tests/` (new) + venv pip | M | visual regressions caught in CI-style runs, HTML report |

*Anchor-checked against the codebase 2026-09-04 — see git history for the check run; every row's target file/id exists (`theme.tcss`, `pages/dash.py#event-feed`, `pages/dash.py` RMS spark row, `theme.py`, suites in `tui4/`).*
