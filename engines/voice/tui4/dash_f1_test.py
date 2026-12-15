"""F1 dash contract tests — the kit §3 rebuild (2026-10-19).

The dashboard is now: orb state pill · pipeline strip (position) · stat
tiles (measured) · turns waterfall (stage split) · services rail (port
truth). These tests pin what makes it honest — the strip's active stage
is POSITION never health, turn rows keep their stage split keys, the
turn series collects each completion exactly once, and CommandReady
still must not be mistaken for a completion.
"""
from __future__ import annotations

from engines.voice.tui4.engine import KNOWN_PORTS
from engines.voice.tui4.pages.dash import (
    DashPage, _aec_barge, _event_summary, _new_turns, _num_ms, _port_dot,
    _turn_rows)

_pipeline_active = DashPage._pipeline_active


def test_num_ms_splits_value_and_unit():
    assert _num_ms(967) == ("967", "ms")
    assert _num_ms(1184) == ("1.2", "s")
    assert _num_ms(None) == ("—", "")
    assert _num_ms(0) == ("—", "")


def test_turn_rows_keep_the_stage_split():
    evs = [
        {"event": "VoiceLoopComplete", "timestamp": 10.0,
         "data": {"transcript": "are you awake",
                  "latency": 5.2,
                  "stage_ms": {"asr_ms": 540, "llm_ttft_ms": 4022}}},
        {"event": "WakeDetected", "timestamp": 11.0, "data": {}},  # not a turn
        {"event": "CommandReady", "timestamp": 12.0, "data": {}},  # never one
        {"event": "VoiceLoopComplete", "timestamp": 20.0,
         "data": {"latency": 3.1, "stage_ms": {"tts_first_sentence_ms": 388}}},
    ]
    rows = _turn_rows(evs, 6)
    assert len(rows) == 2
    # keys match the kit TurnWaterfall contract (asr/llm/tts/audio);
    # audio is the residual — lane sum == the measured end-to-end
    assert rows[0]["heard"] == "are you awake"
    assert rows[0]["asr"] == 540.0 and rows[0]["llm"] == 4022.0
    assert rows[0]["tts"] == 0.0
    assert rows[0]["audio"] == 5200.0 - (540.0 + 4022.0)
    assert rows[1]["tts"] == 388.0
    assert rows[1]["audio"] == 3100.0 - 388.0
    assert rows[0]["n"] == 1 and rows[1]["n"] == 2


def test_turn_rows_number_from_the_session_count():
    # the ring tail is the session's newest turns — ids line up with
    # the TURNS tile instead of restarting at 1 every reconnect
    evs = [{"event": "VoiceLoopComplete", "timestamp": 1.0 * i + 2,
            "data": {"transcript": f"t{i}", "latency": 1.0,
                     "stage_ms": {"asr_ms": 500}}}
           for i in range(1)]
    assert _turn_rows(evs, 6, total=9)[0]["n"] == 9
    assert _turn_rows(evs, 6)[0]["n"] == 1


def test_turn_rows_drops_empty_rows():
    # a completion with no measured split at all is noise
    evs = [{"event": "VoiceLoopComplete", "timestamp": 1.0, "data": {}}]
    assert _turn_rows(evs) == []


def test_turn_history_collects_each_completion_once():
    evs = [
        {"event": "VoiceLoopComplete", "timestamp": 10.0,
         "data": {"latency": 5.2, "stage_ms": {"llm_ttft_ms": 4022}}},
        {"event": "VoiceLoopComplete", "timestamp": 20.0,
         "data": {"latency": 3.1, "stage_ms": {"llm_ttft_ms": 2100}}},
    ]
    turns, seen = _new_turns(evs, 0.0)
    assert turns == [(4022.0, 5200.0), (2100.0, 3100.0)]
    assert seen == 20.0
    # restart/repoll safety: the same ring must not double-count
    turns2, seen2 = _new_turns(evs, seen)
    assert turns2 == [] and seen2 == 20.0


def test_pipeline_active_is_position_not_health():
    # healthy idle engine: mic is the live stage (0), never all-dim
    idle = {"live_asr": {}, "barge_in": {}, "command_buffer": {}}
    assert _pipeline_active(idle, hearing=False, wake_recent=False) == 0
    # the FireRed gate hears speech → vad stage lit
    assert _pipeline_active(idle, hearing=True, wake_recent=False) == 2
    # a warm ASR socket is not an utterance.
    asr = {"live_asr": {"active": True}}
    assert _pipeline_active(asr, hearing=False, wake_recent=False) == 0
    assert _pipeline_active(asr, hearing=True, wake_recent=False) == 3
    # playback → speak (the 7th stage)
    play = {"barge_in": {"is_playing": True}}
    assert _pipeline_active(play, hearing=False, wake_recent=False) == 6
    assert _pipeline_active({"worker_speaking": "cf"}, False, False) == 6
    # a wake reminder keeps the wake stage honest (1)
    assert _pipeline_active(idle, hearing=False, wake_recent=True) == 1


def test_aec_barge_line_reports_real_session_counts():
    line = _aec_barge({"aec": {"mode": "webrtc"},
                       "barge_in": {"interrupt_count": 3}})
    # the kit's row: "<mode> · barge-in on|off" (the count lives in the
    # verify row, not here)
    assert "webrtc" in line and "barge-in on" in line
    assert "off" in _aec_barge({"aec": {"mode": "none"}})
    assert "barge-in off" in _aec_barge({})
    assert not line.startswith("aec")


def test_event_summary_prefers_turn_carrying_fields():
    assert _event_summary({"transcript": "are you awake"}) \
        == "transcript=are you awake"
    assert _event_summary({"latency": 5.2}) == "latency=5.2"
    assert _event_summary({"word": "moonlight"}) == "word=moonlight"
    assert _event_summary({}) == ""


def test_loop_port_dot_reads_the_loop_health_not_the_engines_map():
    # the engine cannot probe its own port, so /stats `ports` has no "8760"
    # key — the dot must come from /health or it reads dead forever while
    # the pipeline is demonstrably running
    assert _port_dot({}, 8760, True) is True
    assert _port_dot({"8760": False}, 8760, True) is True    # health wins
    assert _port_dot({"8760": True}, 8760, False) is False   # health is truth
    # every other port keeps the engine's map (string or int keys)
    assert _port_dot({"9880": True}, 9880) is True
    assert _port_dot({9880: True}, 9880) is True
    assert _port_dot({}, 9880) is False
    # and the port strip actually shows the loop
    assert 8760 in KNOWN_PORTS
