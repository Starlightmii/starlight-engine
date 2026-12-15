"""F7 memory invariants (kit rebuild, 2026-10-19). Run from repo root:

    /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/memory_f7_test.py -q

Scope: the kit F7 contract. F7 must show MEMORY (tiles, turn history,
activity, the vault star map), label units honestly, and name a down bus
instead of faking an empty vault. Pure logic only — no live engine.
"""
from __future__ import annotations

# pyright: reportMissingImports=false
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engines.voice.tui4.pages import memory as M  # noqa: E402

TL = [{"event": "WakeDetected", "timestamp": 1.0, "data": {}},
      {"event": "VoiceLoopStart", "timestamp": 2.0,
       "data": {"persona": "moonlight"}},
      {"event": "CommandReady", "timestamp": 2.5, "data": {}},
      {"event": "VoiceLoopComplete", "timestamp": 3.0,
       "data": {"transcript": "hi", "response": "hey", "latency": "1.5"}},
      {"event": "VoiceLoopStart", "timestamp": 4.0,
       "data": {"persona": "zero_two"}},
      {"event": "VoiceLoopComplete", "timestamp": 5.0,
       "data": {"transcript": "x", "response": "", "latency": "2"}}]

NODES = [{"id": "Wiki/Projects/moonlight-tts", "title": "moonlight-tts",
          "region": "Projects", "links": 7, "indeg": 11, "mtime": 0.0},
         {"id": "Wiki/Memories/user-prefs", "title": "user-prefs",
          "region": "Memories", "links": 3, "indeg": 5, "mtime": 0.0},
         {"id": "Wiki/Concepts/vad-state-truth", "title": "vad-state-truth",
          "region": "Concepts", "links": 2, "indeg": 2, "mtime": 0.0}]


def test_turns_collapse_the_wall():
    turns = M.group_turns(TL)
    assert len(turns) == 2
    assert turns[0]["you"] == "x" and turns[0]["her"] == ""      # newest first
    assert turns[1]["you"] == "hi" and turns[1]["her"] == "hey"


def test_history_rows_split_into_table_cells():
    """The kit history table is four columns: time · heard · reply · e2e.
    A turn without a reply must NOT fake a 0.00 s latency."""
    rows = M.history_rows(M.group_turns(TL))
    assert len(rows) == 2
    at, heard, reply, lat = rows[1]
    assert heard == "hi" and reply == "hey"
    assert lat == 1500.0
    assert rows[0][3] == 2000.0 and rows[0][2] == ""


def test_bursts_collapse_beyond_configchanged():
    """A 40× wake spam is one story, not forty lines."""
    burst = [{"event": "WakeDetected", "timestamp": 10.0 - i,
              "data": {"persona": "moonlight"}} for i in range(4)]
    rows = M.collapse_bursts(list(reversed(burst)))
    assert len(rows) == 1 and rows[0][1] == 4


def test_confidence_is_two_decimals():
    assert M.conf("0.5696610808372498") == "0.57"
    assert "0.5696610808372498" not in M.summary_of(
        "SpeechDetected", {"confidence": 0.5696610808372498})


def test_units_are_msgs_not_turns():
    """engine /memory counts _SHARED_HISTORY messages but names the key
    "turns" — the IN PROMPT tile must not inherit that lie (52+23 = 75
    msgs) and must never read as 0 turns."""
    tiles = M.mem_tiles({"loaded": True, "turns_per_persona":
                          {"moonlight": 52, "zero_two": 23},
                          "total_msgs": 75, "log_entries": 2045},
                         NODES, kept=2)
    by_label = {t[0]: t for t in tiles}
    assert by_label["in prompt"][1] == "75"
    assert by_label["in prompt"][2] == "msgs"
    assert "zero_two 23" in by_label["in prompt"][3]
    assert by_label["archive"][1] == "2045"
    assert by_label["vault"][1] == "3"
    assert by_label["concepts"][1] == "1"


def test_offline_is_dashed_never_a_zero_vault():
    """An offline engine must read as offline — a 0-page vault would be a
    lie about a store that was never asked."""
    tiles = M.mem_tiles({}, [], kept=0)
    assert all(t[1] == "—" for t in tiles)
    assert "offline" in tiles[0][3]


def test_vault_regions_are_sorted_and_deterministic():
    # the kit's order is FIXED (the star map's cluster angles follow it) —
    # it must not reshuffle when the counts change
    regions = M.vault_regions(NODES)
    assert [r[0] for r in regions] == ["Memories", "Projects", "Concepts"]
    assert all(r[2] == 1 for r in regions)
    assert regions == M.vault_regions(NODES)          # no RNG → goldens
    assert set(r[1] for r in regions) <= {"muted", "lav", "cyan", "amber",
                                          "mint", "pink"}


def test_garbage_vault_fields_degrade_not_crash():
    """A weird region must never kill a paint or a region count."""
    regions = M.vault_regions([{"region": "weird", "indeg": "NaN",
                                 "links": None}])
    assert len(regions) == 1 and regions[0][0] == "weird"
    assert M.vault_regions([{"region": None}])[0][0] == "Wiki"
    assert M.vault_regions([]) == []


def test_hub_of_walks_the_most_linked_first():
    assert M.hub_of(NODES, 0)["title"] == "moonlight-tts"
    assert M.hub_of(NODES, 1)["title"] == "user-prefs"
    assert M.hub_of([], 0) == {}
    assert M.hub_of(NODES, 99)["title"] == "vad-state-truth"   # clamped


def test_activity_counts_bucket_the_window():
    import time as _t
    now = _t.time()
    items = [{"ts": now - 5}, {"ts": now - 5}, {"ts": now - 3601}]
    counts = M.activity_counts(items, buckets=30, span_s=3600.0)
    assert len(counts) == 30
    assert sum(counts) == 2                 # the stale event fell out
    assert max(counts) == 2


def test_search_string_parses_into_rows():
    """Bus returns one multi-line string, not JSON rows."""
    hits = M.parse_results({"results":
        "→ Voice Loop (log) — Wiki/Logs/loop.md\n"
        "  → Other thing (concept) — Wiki/Concepts/o.md"})
    assert len(hits) == 2
    assert hits[0]["title"] == "Voice Loop"
    assert hits[0]["kind"] == "log"
    assert hits[0]["path"].endswith("loop.md")


def test_no_mutation_endpoints_are_wired():
    """Bus registers exactly three /memory/* GET routes; pin/forget/archive
    do not exist, so F7 must offer no such affordance."""
    src = (Path(__file__).parent / "pages" / "memory.py").read_text()
    assert "_post(" not in src and "POST " not in src
    from engines.voice.tui4 import bus
    assert not any(hasattr(bus, n) for n in ("pin", "forget", "compact"))
    assert sorted(n for n in ("search", "recent", "graph", "pin", "forget")
                  if callable(getattr(bus, n, None))) == [
        "graph", "recent", "search"]


def test_f7_reads_the_bus_not_the_voice_loop():
    """Constellation/recall come from :8771 via bus.py; only the turn
    history (telemetry) still rides :8760."""
    from engines.voice.tui4 import bus
    assert bus.BUS.endswith(":8771")
    for name in ("search", "recent", "graph"):
        assert callable(getattr(bus, name)), name


def test_the_f7_page_paints_the_vault(monkeypatch):
    """The page must SHOW the vault, not an empty frame.

    A dropped fixture key made the page's worker raise KeyError('memory'):
    every tile read "—", the history table was empty and the
    constellation blank — and the golden was regenerated OVER that empty
    frame, so the gate was green over a dead page. This asserts the
    painted page, not the helper functions."""
    import asyncio

    from engines.voice.tui4.app import StarlightApp
    from engines.voice.tui4.test_snapshots import (_CANNED,
                                                   _patch_canned_engine)

    # the FIXTURE's monkeypatch, not a throwaway one: a MonkeyPatch()
    # built here is never undone, so the canned engine leaked into every
    # test that ran after this one (the setup wizard's mic step then saw
    # the canned payload instead of the live one)
    _patch_canned_engine(monkeypatch)
    # the fixture's own contract: the keys the page reads must exist
    for key in ("memory", "bus_graph", "timeline", "stats"):
        assert key in _CANNED, key

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.6)
            pilot.app.action_page("memory")
            await pilot.pause(0.8)
            page = pilot.app.query_one("#page-memory")
            tiles = {t[0]: t for t in
                     M.mem_tiles(page._mem, page._pages, page._kept)}
            assert tiles["vault"][1] != "—", "the vault tile is empty"
            assert tiles["in prompt"][1] != "—", "the in-prompt tile is empty"
            from textual.widgets import DataTable
            table = pilot.app.query_one("#history", DataTable)
            assert table.row_count >= 1, "the history table is empty"
    asyncio.run(run())
