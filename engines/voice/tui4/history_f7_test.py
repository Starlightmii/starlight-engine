"""F7 history sub-tab — the kit's r3-04 frame on OUR measured data.

Run from repo root:

    PYTHONPATH=$PWD /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/history_f7_test.py -q

Scope: h opens history inside F7 (no new page), the demo session is the
kit pose, the detail head drops pairs that do not fit instead of
ellipsizing mid-value, every advertised key is real, search picks a row,
copy/export carry the data, and compact 80×24 hides the detail card.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

os.environ.setdefault("TUI4_FROZEN", "1")

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engines.voice.tui4 import history_data as H  # noqa: E402
from engines.voice.tui4.app import FROZEN_NOW, ContextBar, StarlightApp  # noqa: E402
from engines.voice.tui4.pages.history import (  # noqa: E402
    HistoryPanel, HistorySearchScreen, SearchResults, SessionScreen,
    TranscriptView)
from textual.containers import VerticalScroll  # noqa: E402
from textual.widgets import Input, Label  # noqa: E402


def _run(coro):
    asyncio.run(coro())


def test_h_opens_history_inside_f7_and_swaps_the_hints():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f7")
            await pilot.pause()
            page = app.screen.query_one("#page-memory")
            assert page._view == "memory"
            assert app.query_one("#context-bar", ContextBar)._page == "memory"
            assert not page.query_one("#history-panel").display

            await pilot.press("h")
            await pilot.pause()
            assert page._view == "history"
            assert page.query_one("#history-panel").display
            assert not page.query_one("#mem-main").display
            assert app.query_one("#context-bar", ContextBar)._page == (
                "memory-history")

            panel = page.query_one("#history-panel", HistoryPanel)
            assert panel._data["count"] == 5
            assert panel.selected()["title"] == "Today 08:31–08:56"
            note = page.query_one("#history-note").render()._renderable.plain
            assert "n 42" in note and "end→audio" in note

            await pilot.press("h")
            await pilot.pause()
            assert page._view == "memory"
            assert app.query_one("#context-bar", ContextBar)._page == "memory"
    _run(run)


def test_head_drops_unfitted_pairs_instead_of_ellipsizing():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f7")
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            tv = app.screen.query_one("#history-transcript", TranscriptView)
            head = tv.render().plain.splitlines()[0]
            assert "turns 14" in head and "p95 2.6 s" in head
            assert "barge-ins" not in head        # does not fit the card
            assert len(head) <= tv.size.width

            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, SessionScreen)
            tv = app.screen.query_one("#session-transcript", TranscriptView)
            head = tv.render().plain.splitlines()[0]
            assert "barge-ins —" in head           # wide card: the full head
            assert len(head) <= tv.size.width
    _run(run)


def test_session_moves_open_and_back():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f7")
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            panel = app.screen.query_one("#history-panel", HistoryPanel)
            first = panel.selected()["title"]
            await pilot.press("down")
            await pilot.pause()
            assert panel.selected()["title"] != first
            second = panel.selected()["title"]

            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, SessionScreen)
            assert app.screen.query_one("#session-card").border_title == second

            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, SessionScreen)
            assert panel.selected()["title"] == second

            await pilot.press("escape")
            await pilot.pause()
            assert app.screen.query_one("#page-memory")._view == "memory"
    _run(run)


def test_copy_and_export_carry_the_selected_session(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "HISTORY_DIR", str(tmp_path))
    copied: list[str] = []

    async def run():
        app = StarlightApp(no_login=True)
        app.copy_to_clipboard = lambda text: copied.append(text)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f7")
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            panel = app.screen.query_one("#history-panel", HistoryPanel)
            title = panel.selected()["title"]

            await pilot.press("y")
            await pilot.pause()
            assert copied and title in copied[-1]
            assert "barge-ins —" in copied[-1]

            await pilot.press("x")
            await pilot.pause()
            files = list(tmp_path.glob("*.md"))
            assert len(files) == 1
            body = files[0].read_text(encoding="utf-8")
            assert body.startswith(f"# Starlight · {title}")
            assert "barge-ins: not recorded by the engine yet" in body

            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("y")
            await pilot.pause()
            assert len(copied) == 2 and copied[-1] == copied[-2]
    _run(run)


def test_search_filters_scopes_picks_and_returns_the_row():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f7")
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            panel = app.screen.query_one("#history-panel", HistoryPanel)
            demo = H.demo_sessions(FROZEN_NOW)

            await pilot.press("ctrl+f")
            await pilot.pause()
            assert isinstance(app.screen, HistorySearchScreen)
            await pilot.press("s", "a", "y")
            await pilot.pause()
            results = app.screen.query_one("#search-results", SearchResults)
            assert results.data["total"] == 2
            assert results.data["sessions"] == 2
            assert len(results.data["results"]) == 2

            await pilot.press("down")
            await pilot.pause()
            assert results.cursor == 1

            await pilot.press("enter")
            await pilot.pause()
            assert not isinstance(app.screen, HistorySearchScreen)
            picked = demo["sessions"][2]
            assert panel.selected()["start"] == picked["start"]
            assert panel._highlight == 1
            assert panel.query_one("#history-detail").border_title == (
                picked["title"])

            await pilot.press("ctrl+f")
            await pilot.pause()
            await pilot.press("s", "a", "y")
            await pilot.pause()
            await pilot.press("tab")
            await pilot.pause()
            results = app.screen.query_one("#search-results", SearchResults)
            assert results.only_her
            assert results.data["total"] == 1
            assert results.data["results"][0]["who"] == "her"

            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, HistorySearchScreen)
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen.query_one("#page-memory")._view == "memory"
    _run(run)


def test_search_card_hugs_short_results_and_caps_long_ones():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f7")
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            await pilot.press("ctrl+f")
            await pilot.pause()
            await pilot.pause()
            keys = app.screen.query_one("#search-keys", Label)
            assert "fuzzy off" in str(keys.renderable)

            await pilot.press("s", "a", "y")
            await pilot.pause()
            card = app.screen.query_one("#search-card")
            scroll = app.screen.query_one("#search-scroll", VerticalScroll)
            keys = app.screen.query_one("#search-keys", Label)
            assert card.region.height == 16
            assert not scroll.show_vertical_scrollbar
            assert keys.region.y == scroll.region.y + scroll.region.height

            app.screen.query_one("#search-input", Input).value = "e"
            await pilot.pause()
            assert card.region.height == 30
            assert scroll.show_vertical_scrollbar
            assert keys.region.y == scroll.region.y + scroll.region.height
            await pilot.press("escape")
    _run(run)


def test_empty_state_is_a_state_not_a_broken_card():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f7")
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            panel = app.screen.query_one("#history-panel", HistoryPanel)
            panel.absorb({"groups": [], "sessions": [], "count": 0,
                          "n_lat": 0, "trace_since": None, "days": 7})
            empty = panel.query_one("#history-empty")
            assert empty.display
            assert empty.title == "No sessions yet"
            assert not panel.query_one("#history-main").display

            panel.absorb(H.demo_sessions(FROZEN_NOW))
            assert not empty.display
            assert panel.query_one("#history-main").display
    _run(run)


def test_compact_hides_the_detail_card_but_keeps_the_list():
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f7")
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            panel = app.screen.query_one("#history-panel", HistoryPanel)
            assert not panel.query_one("#history-detail").display
            assert panel.query_one("#history-list").size.width >= 70

            for _ in range(4):
                await pilot.press("down")
            await pilot.pause()
            assert panel.selected()["title"] == "Yesterday 19:40–19:52"
            assert panel.query_one("#history-list-scroll").scroll_offset.y > 0
            assert app.query_one("#context-bar", ContextBar)._page == (
                "memory-history")

            # search still names its keys at 80 wide: the descriptor gives
            # way before a live key does
            await pilot.press("ctrl+f")
            await pilot.pause()
            await pilot.press(*"the")
            await pilot.pause()
            keys = app.screen.query_one("#search-keys", Label)
            row = keys.renderable
            assert row.cell_len <= keys.size.width
            plain = str(row)
            assert "pick" in plain and "open" in plain
            assert "only her" in plain or "all" in plain
            await pilot.press("escape")
    _run(run)


def test_spark_tolerates_a_session_with_no_traced_latency():
    from engines.voice.tui4.pages.history import spark
    assert spark([]) == ""
    assert len(spark([1000, 2000])) == 2
