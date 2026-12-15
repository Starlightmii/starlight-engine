"""In-process GET handler test. No devices, socket, external tools or provider."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace as Obj

from brain import activity


def test_wake_meter_reports_real_task_transitions_without_provider_reads(tmp_path, monkeypatch):
    for key in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    spec = importlib.util.spec_from_file_location("_orb_test_engine", Path(__file__).parents[1]/"main.py")
    engine = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, engine)
    spec.loader.exec_module(engine)
    silent = Obj(stats=lambda: {}, _silent_chunks_skipped=0)
    gate = Obj(in_speech=False, last_prob=0., speech_on=.6, speech_off=.3,
               mean_frame_ms=1, speech_frames=0, chunks_seen=0, silence_floor=0.,
               silence_skips=0)
    pipe = Obj(vad_gate=gate, wake=silent, vad=silent, post_wake=True,
               barge_in=Obj(is_playing=False),
               capture=Obj(stats=lambda: {"rms": 0.}, last_chunk_age_s=lambda: .1))
    monkeypatch.setattr(engine, "PIPELINE", pipe)
    monkeypatch.setattr(engine, "_activity_snapshot", lambda: 1/0)
    responses = []
    handler = Obj(path="/debug/wake", _send_json=lambda code, row: responses.append((code, row)))

    def sample():
        engine.DebugHandler.do_GET(handler)
        assert responses[-1][0] == 200
        return responses[-1][1]

    with activity.task("moonlight"):
        activity.stage("reasoning", "Thinking")
        a = sample()
        with activity.tool("write_file"):
            b = sample()
        activity.stage("answering", "Responding")
        c = sample()
    pipe.barge_in.is_playing = True
    d = sample()
    assert [s["active"][0]["phase"] for s in (a,b,c)] == ["reasoning", "tool", "answering"]
    assert not b["playing"] and d["playing"] and not d["active"]
    assert a["telemetry"]["instance_id"] == d["telemetry"]["instance_id"]
    assert a["telemetry"]["sequence"] < b["telemetry"]["sequence"] < d["telemetry"]["sequence"]
    assert "outcome" not in b["active"][0] and "recent" not in b
