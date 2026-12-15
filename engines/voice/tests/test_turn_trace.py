"""Tests for the extended turn_trace (JSONL stages + summarize).

Run:  pytest engines/voice/tests/test_turn_trace.py -v
"""
import json
import os
import sys

import pytest

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

import turn_trace as tt  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    monkeypatch.setenv("TURN_TRACE_PATH", str(tmp_path / "turns.jsonl"))
    tt.end_turn()  # clear any state leaked from other tests
    yield
    tt.end_turn()


def _read(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_marks_write_jsonl_with_canonical_stages(tmp_path):
    path = tmp_path / "turns.jsonl"
    tt.begin_turn({"turn_id": "t1"})
    import time
    for name in ("wake", "last_voiced_sample", "vad_endpoint", "input_commit",
                 "transcript_final", "llm_request_sent", "llm_first_token",
                 "llm_done", "speech_plan", "tts_ready", "play_start", "play_end"):
        tt.mark(name)
        time.sleep(0.001)
    payload = tt.end_turn()
    assert payload and payload["turn"] == "t1"

    recs = _read(path)
    stages = [r["stage"] for r in recs]
    assert stages[0] == "wake"
    assert "asr_final" in stages and "transcript_final" not in stages
    assert recs[-1]["stage"] == "turn_done"
    assert all(r["turn"] == "t1" for r in recs)
    assert recs[-1]["marks_ms"]["wake"] == 0.0
    assert payload["turn"] == "t1"


def test_marks_outside_an_active_turn_are_ignored(tmp_path):
    path = tmp_path / "turns.jsonl"
    assert tt.mark("play_end") is None
    assert not path.exists()
    tt.begin_turn()
    assert tt.mark("wake") is not None
    tt.end_turn()
    before = len(_read(path))
    # late tts_wait_done after the turn closed -> must not create junk
    assert tt.mark("play_end") is None
    assert len(_read(path)) == before


def test_summarize_reports_missing_stages_and_stalls(tmp_path):
    path = tmp_path / "turns.jsonl"
    base = 100.0
    rows = [
        ("wake", base), ("last_voiced_sample", base + 0.4),
        ("asr_final", base + 1.0), ("llm_request_sent", base + 1.1),
        ("llm_done", base + 1.4),
        ("speech_plan", base + 1.4 + 6.0),  # 6s stall
        ("tts_ready", base + 8.0), ("play_start", base + 8.0),
        ("play_end", base + 9.0), ("turn_done", base + 9.1),
    ]
    with open(path, "w", encoding="utf-8") as f:
        for stage, mono in rows:
            f.write(json.dumps({"t": 1.0, "mono": mono, "pid": 1,
                                "turn": "t9", "stage": stage}) + "\n")

    turns = tt.summarize(path=path, last=5)
    assert len(turns) == 1
    tr = turns[0]
    assert tr["present"] == list(tt.EXPECTED_STAGES)
    assert tr["stages_ms"]["asr_final"] == pytest.approx(1000.0, abs=1.0)
    assert tr["stalls"] and tr["stalls"][0].startswith("llm_done->speech_plan")
    assert tr["missing"] == []

    # a truncated turn (crash / barge-in before TTS) shows what never arrived
    with open(path, "a", encoding="utf-8") as f:
        for stage, mono in (("wake", base + 20), ("asr_final", base + 20.5)):
            f.write(json.dumps({"t": 2.0, "mono": mono, "pid": 1,
                                "turn": "t10", "stage": stage}) + "\n")
    turns = tt.summarize(path=path, last=5)
    tr10 = turns[-1]
    assert "llm_done" in tr10["missing"] and "play_end" in tr10["missing"]
    assert "wake" in tr10["present"]


def test_cli_summarize_json(tmp_path, capsys):
    path = tmp_path / "turns.jsonl"
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"t": 1.0, "mono": 5.0, "pid": 1,
                            "turn": "t1", "stage": "wake"}) + "\n")
    rc = tt._main(["summarize", "--path", str(path), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["turn"] == "t1"
    assert "play_end" in out[0]["missing"]

    rc = tt._main(["summarize", "--path", str(tmp_path / "nope.jsonl")])
    assert rc == 1


def test_unchanged_summary_avoids_rescan_and_replacement_invalidates(tmp_path,monkeypatch):
    path=tmp_path/"trace.jsonl"
    def row(turn,stage,mono):
        return json.dumps({"turn":turn,"stage":stage,"mono":mono})+"\n"
    path.write_text(row("a","wake",1)+row("a","asr_final",7)+row("a","llm_done",8))
    first=tt.summarize(path,last=1)
    assert first[0]["stalls"]==["wake->asr_final 6000ms"]
    first[0]["present"].clear()
    import builtins
    opened=[]
    def tracking(*args,**kwargs):
        opened.append(args[0]);return builtins.open(*args,**kwargs)
    monkeypatch.setattr(tt,"open",tracking,raising=False)
    assert tt.summarize(path,last=1)[0]["present"]
    assert not opened
    with path.open("a") as f:f.write(row("b","wake",9))
    assert tt.summarize(path,last=1)[0]["turn"]=="b"
    assert len(opened)==1
    replacement=tmp_path/"replace"
    replacement.write_text(row("c","wake",1))
    replacement.replace(path)
    assert tt.summarize(path,last=1)[0]["turn"]=="c"
    assert tt.summarize(path,last=0)==[]


def test_repeated_voiced_marks_coalesce_but_final_timestamp_is_exact(monkeypatch,tmp_path):
    now=[100.]
    monkeypatch.setattr(tt.time,"monotonic",lambda:now[0])
    tt.begin_turn({"turn_id":"coalesced"})
    tt.mark("wake")
    for i in range(100):
        now[0]=100+(i+1)*.08
        tt.mark("last_voiced_sample")
    final=now[0]
    now[0]+=.16
    tt.mark("vad_endpoint")
    tt.end_turn()
    rows=_read(tmp_path/"turns.jsonl")
    voiced=[r for r in rows if r["stage"]=="last_voiced_sample"]
    assert len(voiced)<=10
    assert voiced[-1]["mono"]==pytest.approx(final)
    assert rows[-1]["marks_ms"]["last_voiced_sample"]==pytest.approx(8000)
    assert rows[-1]["marks_ms"]["vad_endpoint"]==pytest.approx(8160)

def test_cancelled_turn_flushes_last_voiced_sample(monkeypatch,tmp_path):
    now=[100.]
    monkeypatch.setattr(tt.time,"monotonic",lambda:now[0])
    tt.begin_turn({"turn_id":"cancelled"})
    tt.mark("wake")
    now[0]+=.08;tt.mark("last_voiced_sample")
    now[0]+=.08;tt.mark("last_voiced_sample")
    now[0]+=.08;tt.end_turn()
    rows=_read(tmp_path/"turns.jsonl")
    assert rows[-2]["stage"]=="last_voiced_sample"
    assert rows[-2]["mono"]==pytest.approx(100.16)
