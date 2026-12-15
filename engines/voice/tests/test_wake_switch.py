"""Wake-switch + canned-reply regression tests (voice loop).

These pin three failures that made the loop look broken while every service
reported healthy:

  1. "wake_enabled: false" (and the listen_all round-trip) wrote
     threshold 1.0 — a value no score can exceed, so the wake models could
     never fire: warm engine, dead air, no turn ever.
  2. Coming back from listen-all restored 0.3/0.3, silently DE-TUNING the
     measured thresholds (0.22/0.08; measured false-positive ceiling on all
     negatives is 0.023).
  3. The backchannel acks ("yeah", "mm-hmm") and the fast_reply bank shipped
     ON by default: the acks are played on the speakers the mic hears, and
     their tail reached the command buffer, so ASR transcribed her own
     interjections.

Run:  python -m pytest engines/voice/tests/test_wake_switch.py -v
"""
import os
import sys
import types
from unittest.mock import Mock

import pytest

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

import main  # noqa: E402
from test_permissions_http import api  # noqa: E402
from main import CONFIG, WAKE_NEVER, WAKE_TUNED, VoicePipeline  # noqa: E402


def _pipeline_stub():
    """Minimal self for _apply_listen_all — no pipeline boot, no audio."""
    return types.SimpleNamespace(listen_all=False, wake=types.SimpleNamespace(models={}, load_models=Mock()))


def _switch(listen_all: bool):
    stub = _pipeline_stub()
    VoicePipeline._apply_listen_all(stub, listen_all)
    return stub


def test_measured_thresholds_are_the_single_truth():
    """WAKE_TUNED mirrors the measured config — never a magic pair."""
    assert WAKE_TUNED == CONFIG["wake"]["threshold"]
    assert WAKE_TUNED["moonlight"] < 0.5     # tuned, not the 0.3/0.3 pair
    assert WAKE_NEVER == 1.0                 # documented never-fire sentinel


def test_listen_all_never_leaves_the_loop_deaf():
    """listen-all bypasses scoring, so the never-fire sentinel is safe there
    — but ONLY there."""
    stub = _switch(True)
    stub.wake.load_models.assert_not_called()
    assert stub.listen_all is True
    assert CONFIG["wake"]["threshold"] == {"moonlight": WAKE_NEVER,
                                           "zero_two": WAKE_NEVER}
    assert stub.wake.threshold == CONFIG["wake"]["threshold"]


def test_wake_gated_restores_the_measured_thresholds():
    """Turning the bypass off must restore 0.22/0.08, not 0.3/0.3."""
    _switch(True)
    stub = _switch(False)
    stub.wake.load_models.assert_called_once()
    assert stub.listen_all is False
    assert CONFIG["wake"]["threshold"] == WAKE_TUNED
    assert stub.wake.threshold == WAKE_TUNED


def test_no_threshold_can_be_set_above_one():
    """A threshold >1 is unsatisfiable — the deafness class of bug."""
    for value in list(CONFIG["wake"]["threshold"].values()) + [WAKE_TUNED["moonlight"]]:
        assert 0 < value <= 1.0, f"unsatisfiable wake threshold: {value}"


def test_canned_interjections_are_off_by_default():
    assert CONFIG["backchannel"]["enabled"] is False, \
        "presence/engagement acks leak into ASR — they must ship off"
    assert CONFIG.get("fast_reply") is False, \
        "fast_reply short-circuits the LLM on short utterances"
    # and the knobs to restore them stay intact (one POST /config re-enables)
    for k in ("trigger_silence", "cooldown", "max_per_utterance",
              "min_utterance"):
        assert k in CONFIG["backchannel"]


def test_config_handler_calls_the_pipeline_not_itself(api):
    """Exercise the actual HTTP handler against a stub, without loading wake models."""
    pipeline = api.engine.PIPELINE
    pipeline._apply_listen_all = Mock(side_effect=lambda on: setattr(pipeline, "listen_all", on))
    for value in (True, False):
        status, _, result = api.request("POST", "/config", body={"listen_all": value},
                                       headers={"X-Starlight-Control": api.token()})
        assert status == 200 and result["ok"] and result["persisted"]
        assert result["changed"]["listen_all"] is value
        pipeline._apply_listen_all.assert_called_once_with(value)
        pipeline._apply_listen_all.reset_mock()


@pytest.mark.parametrize("typed", [False, True])
def test_legacy_unaddressed_input_reaches_selected_persona(monkeypatch, typed):
    # The legacy intent router is the thing this test mocks and asserts on.
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "legacy")
    import voice_loop
    import intent_router
    loop = voice_loop.VoiceLoop()
    loop.conversation_history = {}
    route = Mock(return_value=intent_router.IntentResult("local", "It is noon.", intent="time"))
    monkeypatch.setattr(intent_router, "route_intent", route)
    monkeypatch.setattr(voice_loop, "_log_turn", lambda *args: None)
    answer = loop.process_command(None, "zero_two", pre_transcript="What time is it?",
                                  text_input=typed, speak=False)
    route.assert_called_once_with("What time is it?", "zero_two")
    assert answer["response"] == "It is noon."
    assert answer["voice"] == voice_loop.PERSONA_VOICES["zero_two"]
