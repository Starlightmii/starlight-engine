"""F7 history data layer — honest joins, measured numbers only.

Run from repo root:

    PYTHONPATH=$PWD /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/history_data_test.py -q

The contract: a session's p50/p95 comes from a trace record matched to a
logged turn; unmeasured prints None (the UI draws —); barge-ins are not
persisted by the engine and are never invented.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engines.voice.tui4 import history_data as H  # noqa: E402


def _at(y: int, m: int, d: int, hh: int, mm: int) -> float:
    return time.mktime((y, m, d, hh, mm, 0, 0, 0, -1))


NOW = _at(2026, 6, 15, 12, 0)


def _turn(ts: float, user: str, assistant: str = "",
          persona: str = "moonlight", path: str = "") -> dict:
    return {"ts": ts, "persona": persona, "user": user,
            "assistant": assistant, "path": path}


def _marks(a: float | None, b: float | None) -> dict:
    marks: dict = {}
    if a is not None:
        marks["vad_endpoint"] = a
    if b is not None:
        marks["tts_ready"] = b
    return marks


def _trace(turn: str, t: float, a: float | None,
           b: float | None) -> dict:
    """The shape read_traces hands the rest of the module."""
    return {"turn": turn, "end": t, "marks": _marks(a, b)}


def _trace_line(turn: str, t: float, a: float | None,
                b: float | None) -> dict:
    """The shape the engine writes to turns.jsonl."""
    return {"stage": "turn_done", "turn": turn, "t": t,
            "marks_ms": _marks(a, b)}


def _write(path: Path, rows: list[dict]) -> str:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows),
                    encoding="utf-8")
    return str(path)


# ── numbers ─────────────────────────────────────────────────────────
def test_percentile_is_nearest_rank():
    assert H.percentile([], 50) is None
    assert H.percentile([42], 50) == 42
    # nearest rank (ceil), not an interpolated average
    assert H.percentile([1000, 2000, 3000, 4000], 50) == 2000
    assert H.percentile([1000, 2000, 3000, 4000], 95) == 4000


def test_traced_latency_is_speech_end_to_audio_ready():
    assert H.traced_latency(_trace("t", 0, 1000, 2500)) == 1500
    assert H.traced_latency(_trace("t", 0, 1000, None)) is None
    assert H.traced_latency(_trace("t", 0, None, 2500)) is None
    assert H.traced_latency(_trace("t", 0, 5000, 1000)) is None  # negative
    assert H.traced_latency(_trace("t", 0, 0, H.MAX_LAT_MS + 1)) is None
    assert H.traced_latency({"marks": {"vad_endpoint": "1",
                                       "tts_ready": "2"}}) is None


# ── readers ─────────────────────────────────────────────────────────
def test_read_turns_skips_garbage_and_sorts(tmp_path):
    p = tmp_path / "conv.jsonl"
    p.write_text(
        json.dumps({"ts": 300, "user": "later",
                    "assistant": "hi", "persona": "moonlight",
                    "meta": {"path": "/x"}}) + "\n"
        + "not json\n"
        + json.dumps({"ts": "NaN", "user": "bad"}) + "\n"
        + json.dumps({"ts": 200, "user": ""}) + "\n"
        + json.dumps({"ts": 100, "user": "earlier",
                      "meta": "not a dict"}) + "\n",
        encoding="utf-8")
    rows = H.read_turns(str(p))
    assert [r["user"] for r in rows] == ["earlier", "later"]
    assert rows[1]["path"] == "/x"
    assert rows[0]["path"] == ""
    assert H.read_turns(str(tmp_path / "missing.jsonl")) == []


def test_read_traces_keeps_turn_done_and_caches(tmp_path):
    p = tmp_path / "turns.jsonl"
    p.write_text(
        json.dumps(_trace_line("t1", 100, 0, 1200)) + "\n"
        + json.dumps({"stage": "mark", "turn": "t2"}) + "\n"
        + "garbage\n"
        + json.dumps({"stage": "turn_done", "turn": "",
                      "marks_ms": {}}) + "\n"
        + json.dumps(_trace_line("t3", 300, 10, 20)) + "\n",
        encoding="utf-8")
    traces = H.read_traces(str(p))
    assert set(traces) == {"t1", "t3"}
    assert traces["t1"]["end"] == 100
    # cached by file identity, then invalidated by a rewrite
    assert H.read_traces(str(p)) is traces
    p.write_text(json.dumps(_trace_line("t4", 400, 0, 50)) + "\n",
                 encoding="utf-8")
    assert set(H.read_traces(str(p))) == {"t4"}
    assert H.read_traces(str(tmp_path / "missing.jsonl")) == {}


# ── matching ────────────────────────────────────────────────────────
def test_trace_match_is_nearest_one_to_one_and_bounded():
    turns = [_turn(1000.0, "a"), _turn(1003.0, "b"), _turn(1400.0, "c")]
    traces = {
        "x": _trace("x", 1001.0, 0, 2000),
        "y": _trace("y", 1002.0, 0, 3000),
        "far": _trace("far", 1200.0, 0, 4000),   # > 90 s from 1003
    }
    got = H.match_latencies(turns, traces)
    assert got[0] == 2000 and got[1] == 3000
    assert 2 not in got                      # the far trace matches nothing

    # one trace, two candidate turns: only the nearest gets it
    got = H.match_latencies([_turn(1000.0, "a"), _turn(1040.0, "b")],
                            {"x": _trace("x", 1001.0, 0, 777)})
    assert got == {0: 777}

    assert H.match_latencies(turns, {}) == {}
    assert H.match_latencies([], traces) == {}


# ── sessions ────────────────────────────────────────────────────────
def test_sessions_group_at_the_hour_gap_and_drop_old_turns():
    turns = [
        _turn(_at(2026, 6, 15, 9, 0), "nine"),
        _turn(_at(2026, 6, 15, 9, 10), "nine ten"),
        _turn(_at(2026, 6, 15, 11, 0), "eleven"),
        _turn(_at(2026, 6, 14, 22, 0), "last night"),
        _turn(_at(2026, 6, 1, 12, 0), "too old"),
    ]
    data = H.build_sessions(turns, {}, now=NOW)
    assert [s["first"] for s in data["sessions"]] == [
        "eleven", "nine", "last night"]
    assert data["sessions"][1]["turns"] == 2
    assert data["sessions"][0]["mins"] >= 1
    assert data["count"] == 3
    assert [g[0] for g in data["groups"]] == [
        "today · mon 15 jun", "yesterday · sun 14 jun"]
    assert data["sessions"][0]["title"].startswith("Today 11:00–11:00")


def test_rows_add_a_persona_switch_and_never_fake_a_reply():
    turns = [
        _turn(_at(2026, 6, 15, 10, 0), "one", "hello"),
        _turn(_at(2026, 6, 15, 10, 1), "two", "", persona="zero_two",
              path="/api/turn"),
    ]
    rows = H.build_sessions(turns, {}, now=NOW)["sessions"][0]["rows"]
    assert ("10:01", "sys", "persona → zero_two") in rows
    assert ("10:01", "sys", "/api/turn · no reply") in rows
    assert [r[1] for r in rows] == ["you", "her", "sys", "you", "sys"]


def test_p50_p95_come_from_matched_traces_only():
    t0 = _at(2026, 6, 15, 10, 0)
    turns = [_turn(t0, "one", "hello"), _turn(t0 + 20, "two", "hey")]
    traces = {"a": _trace("a", t0, 1000, 3000)}
    s = H.build_sessions(turns, traces, now=NOW)["sessions"][0]
    assert s["lats"] == [2000]
    assert s["p50"] == 2000 and s["p95"] == 2000
    assert s["n"] == 1
    assert s["barge_ins"] is None
    assert H.build_sessions(turns, {}, now=NOW)["sessions"][0]["p50"] is None


def test_trace_since_is_the_oldest_traced_end():
    traces = {"a": _trace("a", 100.0, 0, 1), "b": _trace("b", 50.0, 0, 1)}
    data = H.build_sessions([], traces, now=NOW)
    assert data["trace_since"] == 50.0
    assert H.build_sessions([], {}, now=NOW)["trace_since"] is None


# ── search ──────────────────────────────────────────────────────────
def _two_sessions():
    t = _at(2026, 6, 15, 10, 0)
    return H.build_sessions([
        _turn(t, "Hello There", "hi darling"),
        _turn(t + 10, "again", "HELLO back"),
    ], {}, now=NOW)


def test_search_is_case_insensitive_and_can_scope_to_her():
    data = _two_sessions()
    hit = H.search_results(data["sessions"], "hello")
    assert hit["total"] == 2 and hit["sessions"] == 1
    # newest turn first inside a session — her "HELLO back" is turn 2
    assert [r["who"] for r in hit["results"]] == ["her", "you"]
    assert [r["turn"] for r in hit["results"]] == [2, 1]
    for r in hit["results"]:
        at, who, text = data["sessions"][0]["rows"][r["row"]]
        assert who == r["who"] and "hello" in text.casefold()

    hers = H.search_results(data["sessions"], "hello", only_her=True)
    assert hers["total"] == 1
    assert hers["results"][0]["who"] == "her"

    assert H.search_results(data["sessions"], "   ")["results"] == []
    assert H.search_results(data["sessions"], "zzz")["total"] == 0


def test_search_reports_more_than_it_shows():
    sessions = _two_sessions()["sessions"]
    capped = H.search_results(sessions, "hello", limit=1)
    assert capped["total"] == 2
    assert len(capped["results"]) == 1


# ── copy / export ───────────────────────────────────────────────────
def test_copy_and_markdown_state_what_is_measured():
    s = _two_sessions()["sessions"][0]
    text = H.session_text(s)
    assert s["title"] in text
    assert "barge-ins —" in text
    assert "10:00  you   Hello There" in text

    md = H.session_markdown(s)
    assert md.startswith(f"# Starlight · {s['title']}")
    assert "barge-ins: not recorded by the engine yet" in md
    assert "latency: no traced turns in this session" in md


def test_export_writes_the_markdown(tmp_path):
    s = _two_sessions()["sessions"][0]
    path = H.export_session(s, directory=str(tmp_path))
    assert path.endswith(".md")
    assert Path(path).read_text(encoding="utf-8") == H.session_markdown(s)
    assert time.strftime("%Y%m%d-%H%M",
                         time.localtime(s["start"])) in os.path.basename(path)


def test_load_joins_the_two_files(tmp_path):
    t0 = _at(2026, 6, 15, 10, 0)
    conv = _write(tmp_path / "conv.jsonl", [_turn(t0, "hi", "hey")])
    trace = _write(tmp_path / "turns.jsonl", [_trace_line("a", t0, 0, 1500)])
    data = H.load(now=NOW, conv_path=conv, trace_path=trace)
    assert data["count"] == 1
    assert data["n_lat"] == 1
    assert data["sessions"][0]["p50"] == 1500
    assert H.load(now=NOW, conv_path=str(tmp_path / "no1"),
                  trace_path=str(tmp_path / "no2"))["count"] == 0


def test_demo_is_the_kit_pose_without_invented_barge_ins():
    data = H.demo_sessions(NOW)
    assert data["count"] == 5 and len(data["groups"]) == 2
    assert data["sessions"][0]["title"] == "Today 08:31–08:56"
    assert data["n_lat"] == 42
    assert all(s["barge_ins"] is None for s in data["sessions"])
    assert not any("barge" in r[2].casefold()
                   for s in data["sessions"] for r in s["rows"])
