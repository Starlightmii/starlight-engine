"""Settings must affect the actual pipeline, survive restart, and never falsely acknowledge failure."""
import copy
import json
from types import SimpleNamespace

import pytest

from test_permissions_http import api
import runtime_settings


@pytest.fixture
def settings_api(api, monkeypatch):
    import voice_loop
    import tts_endpoints
    monkeypatch.setattr(tts_endpoints, "STATE_FILE", api.tmp_path / "tts.json")
    monkeypatch.setattr(tts_endpoints, "_runtime", {})
    for key in ("LLM_STREAM_ENABLED", "LLM_REASONING_ENABLED", "PREDICT_ENABLED",
                "FAST_REPLY_ENABLED", "TTS_STREAM_ENABLED", "TTS_ENGINE"):
        monkeypatch.setattr(voice_loop, key, getattr(voice_loop, key))
    pipeline = api.engine.PIPELINE
    pipeline.vad = SimpleNamespace(silence_threshold=.9, speech_confidence=.5)
    pipeline.vad_gate.speech_on = .5
    pipeline.vad_gate.warmup_frames = 6
    pipeline.barge_in = SimpleNamespace(rms_threshold=.1, rms_duration=.3)
    pipeline.wake = SimpleNamespace(threshold={"moonlight": .5, "zero_two": .5})
    for name in ("backchannel", "aec", "clap"):
        setattr(pipeline, name, SimpleNamespace(enabled=True))
    pipeline._apply_listen_all = lambda on: setattr(pipeline, "listen_all", on)
    pipeline._predictive_preload_voice = lambda who: None
    return api


def post(api, body):
    return api.request("POST", "/config", body=body,
                       headers={"X-Starlight-Control": api.token()})


def test_ordinary_settings_require_nonce_and_reject_foreign_origin(settings_api):
    api = settings_api
    before = copy.deepcopy(api.engine.CONFIG)
    for headers in ({}, {"X-Starlight-Control": "bad"},
                    {"X-Starlight-Control": api.token(), "Origin": "https://evil.example"}):
        status, _, result = api.request("POST", "/config", body={"chat_speak": False}, headers=headers)
        assert status == 403
        assert api.engine.CONFIG == before
    assert not runtime_settings.state_path().exists()


@pytest.mark.parametrize("bad", [
    {"chat_speak": "false"}, {"voice_loop": 1}, {"vad": {"silence_threshold": 0}},
    {"vad_gate": {"warmup_frames": 1.5}}, {"llm_mode": "broken"},
    {"unknown_switch": True}, {"heartbeat": {"not_enabled": True}},
    {"wake_enabled": True, "listen_all": True},
])
def test_invalid_mixed_payload_is_rejected_before_any_change(settings_api, bad):
    api = settings_api
    before = copy.deepcopy(api.engine.CONFIG)
    payload = {"chat_speak": False, **bad}
    status, _, result = post(api, payload)
    assert status == 400 and result["ok"] is False and result["changed"] == {}
    assert api.engine.CONFIG == before
    assert not runtime_settings.state_path().exists()


def test_pipeline_flags_and_numeric_settings_read_back_and_restore_at_bootstrap(settings_api, monkeypatch):
    api = settings_api
    original = copy.deepcopy(api.engine.CONFIG)
    body = {
        "voice_loop": False, "chat_speak": False, "llm_stream": False,
        "llm_reasoning": False, "fast_reply": False, "predict": False,
        "listen_all": True, "asr_streaming": False,
        "vad": {"enabled": False, "semantic_enabled": False,
                "silence_threshold": .7, "speech_confidence": .4},
        "vad_gate": {"speech_on": .6, "warmup_frames": 4},
        "barge_in": {"rms_threshold": .2, "rms_duration": .4},
        "backchannel": {"enabled": False}, "aec": {"enabled": False},
        "clap": {"enabled": False}, "heartbeat": {"enabled": True},
        "wake": {"threshold": {"moonlight": .4, "zero_two": .6}},
    }
    status, _, result = post(api, body)
    assert status == 200 and result["ok"] and result["persisted"]
    assert runtime_settings.load() == body
    status, _, actual = api.request("GET", "/config")
    for key in ("voice_loop", "chat_speak", "llm_stream", "llm_reasoning", "listen_all",
                "backchannel", "aec", "clap", "heartbeat", "predict", "wake"):
        assert actual[key] == body[key]
    assert api.engine.PIPELINE.vad.silence_threshold == .7
    assert api.engine.PIPELINE.vad.semantic_enabled is False
    assert api.engine.PIPELINE.vad_gate.warmup_frames == 4
    assert api.engine.PIPELINE.barge_in.rms_duration == .4

    class CapturedStartup(Exception):
        pass
    def constructor():
        import voice_loop
        for key in ("voice_loop", "chat_speak", "heartbeat", "clap", "listen_all"):
            assert api.engine.CONFIG[key] == body[key]
        assert voice_loop.LLM_STREAM_ENABLED is False
        assert voice_loop.LLM_REASONING_ENABLED is False
        assert voice_loop.PREDICT_ENABLED is False
        raise CapturedStartup
    monkeypatch.setattr(api.engine, "CONFIG", original)
    monkeypatch.setattr(api.engine, "VoicePipeline", constructor)
    with pytest.raises(CapturedStartup):
        api.engine.main()


def test_failed_component_is_partial_and_not_persisted(settings_api):
    api = settings_api
    api.engine.PIPELINE.heartbeat = None
    status, _, result = post(api, {"heartbeat": {"enabled": True}, "chat_speak": False})
    assert status == 409 and result["ok"] is False
    assert "heartbeat.enabled_error" in result["errors"]
    assert runtime_settings.load() == {"chat_speak": False}


def test_storage_failure_reports_active_but_unsaved_change(settings_api, monkeypatch):
    def fail(*args, **kwargs):
        raise runtime_settings.StorageError("synthetic failure")
    monkeypatch.setattr(runtime_settings, "persist_updates", fail)
    status, _, result = post(settings_api, {"chat_speak": False})
    assert status == 409 and result["ok"] is False and result["persisted"] is False
    assert result["changed"]["chat_speak"] is False
    assert "persistence_error" in result["errors"]


def test_missing_voice_enrollment_cannot_show_enabled(settings_api):
    api = settings_api
    api.engine.PIPELINE.verifier = SimpleNamespace(
        enabled=False, classifier=None, owner_embedding=None, embedding_path="")
    status, _, result = post(api, {"verify": {"enabled": True}})
    assert status == 409 and "Enroll" in result["changed"]["verify.enabled_error"]
    assert not api.engine.PIPELINE.verifier.enabled
    assert runtime_settings.load() == {}


def test_persona_is_saved_before_live_change(settings_api, monkeypatch):
    import persona_preference
    api = settings_api
    status, _, result = post(api, {"persona": "zero_two"})
    assert status == 200 and result["changed"]["persona"] == "zero_two"
    assert persona_preference.preferred_persona() == "zero_two"
    def fail(who):
        raise OSError("synthetic disk failure")
    monkeypatch.setattr(persona_preference, "set_preferred_persona", fail)
    status, _, result = post(api, {"persona": "moonlight"})
    assert status == 409 and result["ok"] is False
    assert api.engine.PIPELINE.last_wake_persona == "zero_two"
    assert persona_preference.preferred_persona() == "zero_two"


@pytest.mark.parametrize("persona,expected",[("zero_two","zero_two"),("moonlight","qiqi")])
def test_startup_tts_warms_selected_persona(settings_api,monkeypatch,persona,expected):
    import voice_loop
    from brain import activity,self_control
    pipeline=settings_api.engine.PIPELINE
    pipeline.last_wake_persona=persona
    pipeline.post_wake=False
    pipeline.barge_in.is_playing=False
    pipeline.cmd_buf=SimpleNamespace(is_recording=False)
    monkeypatch.setattr(voice_loop,"tts_mode_off",lambda:False)
    monkeypatch.setattr(self_control,"sleeping",lambda:False)
    monkeypatch.setattr(activity,"snapshot",lambda:{"active":[]})
    seen=[]
    monkeypatch.setattr(voice_loop,"tts_preload",lambda voice:seen.append(voice) or {"ok":True})
    assert settings_api.engine._warm_selected_tts(pipeline)=={"ok":True}
    assert seen==[expected]
    pipeline.post_wake=True
    assert settings_api.engine._warm_selected_tts(pipeline)=={"status":"deferred"}
    assert seen==[expected]


def test_explicit_user_mute_persists_without_stealing_panel_lease(settings_api,monkeypatch):
    api=settings_api
    monkeypatch.setattr(api.engine,"_mic_lease_watchdog",lambda:None)
    status,_,r=post(api,{"mic_user_muted":True})
    assert status==200 and r["persisted"] and r["changed"]["mic_user_muted"] is True
    assert api.engine.CONFIG["mic_muted"] and api.engine.CONFIG["mic_muted_owner"]=="user"
    assert runtime_settings.load()["mic_user_muted"] is True
    status,_,r=post(api,{"mic_muted":True,"owner":"tui4:stt"})
    assert status==200 and r["changed"]["mic_lease_owner"]=="tui4:stt"
    status,_,r=post(api,{"mic_muted":False,"owner":"tui4:stt"})
    assert status==200 and r["changed"]["mic_lease_owner"] is None
    assert api.engine.CONFIG["mic_muted"] and api.engine.CONFIG["mic_muted_owner"]=="user"
    restored={"mic_muted":False}
    runtime_settings.bootstrap_config(restored)
    assert restored["mic_user_muted"] is True
    status,_,r=post(api,{"mic_user_muted":False})
    assert status==200 and r["persisted"] and not api.engine.CONFIG["mic_muted"]
    assert runtime_settings.load()["mic_user_muted"] is False
