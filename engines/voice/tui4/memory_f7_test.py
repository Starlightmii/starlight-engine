"""F7 memory invariants (B-build). Run from repo root:

    /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/memory_f7_test.py -q

Scope: the re-scope contract. F7 must show MEMORY (constellation/recall/
archive), group telemetry into turns, label units honestly, and name a
down bus instead of faking an empty sky. Pure logic only — no live engine.
"""
from __future__ import annotations

# pyright: reportMissingImports=false
import sys
import time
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


def test_turns_collapse_the_wall():
    """6 telemetry events read as 2 exchanges, not 6 disconnected rows."""
    ts = M.group_turns(TL)
    assert len(ts) == 2
    assert ts[1]["you"] == "hi" and ts[1]["ok"]          # newest first
    assert not ts[0]["ok"]                                # empty reply
    assert len(ts[1]["events"]) == 3                      # nested pipeline


def test_turn_rows_show_conversation_not_telemetry():
    rows = M.turn_rows(M.group_turns(TL))
    assert "hi" in rows[1] and "hey" in rows[1] and "1.5s" in rows[1]


def test_expand_nests_that_turns_events_only():
    rows = M.turn_rows(M.group_turns(TL), expand=1)
    assert len(rows) > 2                                  # nested lines
    assert any("VoiceLoopStart" in r and r.startswith("    ")
               for r in rows)


def test_bursts_collapse_beyond_configchanged():
    """The old page only folded ConfigChanged; wake spam still stacked 4
    identical rows. Any same-name run folds now."""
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
    "turns" — the panel must not inherit that lie (52+23 == '75 msgs')."""
    card = M.memory_card({"loaded": True, "turns_per_persona":
                          {"moonlight": 52, "zero_two": 23},
                          "total_msgs": 75, "log_entries": 2045})
    assert "msgs" in card and "turns in context" not in card
    assert "working set" in card and "archive" in card   # 75 vs 2045 split


def test_search_string_parses_into_rows():
    """Bus returns one multi-line string, not JSON rows."""
    hits = M.parse_results({"results":
        "→ Voice Loop (log) — Wiki/Logs/loop.md\n"
        "  → Other thing (concept) — Wiki/Concepts/o.md"})
    assert len(hits) == 2
    assert hits[0]["title"] == "Voice Loop"
    assert hits[0]["tag"] == "log"
    assert hits[0]["path"].endswith("loop.md")


def test_recall_phase_sequence_and_terminates():
    seq = [M.recall_phase(t / 20.0 * 3.0, 3)[0] for t in range(21)]
    for want in ("pulse", "ring", "candidates", "winner", "path", "decay"):
        assert want in seq, want
    assert seq.index("candidates") < seq.index("winner") < seq.index("path")
    assert M.recall_phase(4.0, 3)[0] == "idle"           # no infinite spin


def test_layout_deterministic_and_bounded():
    nodes = [{"id": f"n{i}", "title": f"t{i}", "region": "Memories",
              "links": i, "indeg": 0, "mtime": 0} for i in range(80)]
    a = M.layout(nodes, 60, 9)
    assert len(a) == 64                                   # capped, bounded
    assert a == M.layout(nodes, 60, 9)                    # no RNG → goldens
    assert all(0 <= c < 60 and 0 <= r < 9 for c, r, _ in a)
    assert M.layout([], 60, 9) == [] and M.layout(nodes, 4, 9) == []


def test_garbage_vault_fields_degrade_not_crash():
    """A weird region must never kill a paint or leak markup."""
    a = M.layout([{"region": "weird", "indeg": "NaN", "links": None}],
                 40, 5)
    assert len(a) == 1
    rows = M.sky_field(a, 40, 5, frozenset({0}), 0, 0)
    assert rows and len(rows) == 5
    assert rows[0].count("[") == rows[0].count("]")      # markup balanced


def test_bus_down_is_named_never_an_empty_sky():
    card = M.memory_card({"loaded": True, "turns_per_persona": {},
                          "total_msgs": 0, "log_entries": 0}, bus_ok=False)
    assert "bus :8771" in card


def test_event_wall_states_its_cap():
    """The '100 events / last 60 min' claim was two unrelated things: the
    ring is a 100-event cap, not a time window."""
    wall = M.event_wall([{"event": "WakeDetected", "timestamp": i * 1.0,
                          "data": {}} for i in range(1, 101)])
    assert "EVENT BUS" in wall and "engine cap" in wall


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


def test_recall_timeout_uses_monotonic_not_wall_clock():
    """Frozen time.time() in the golden harness must not make the animator
    think a recall started in 1970 (it would skip straight to idle)."""
    t0 = time.monotonic()
    phase, _n = M.recall_phase(0.0, 3)
    assert phase == "pulse"
    assert time.monotonic() - t0 < 1.0
