"""Runtime-setting contract tests; temporary paths only, no production mutations."""
import copy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
import urllib.request

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runtime_settings as R


@pytest.mark.parametrize("body", [
    None, [], {}, {"not_a_setting": True}, {"llm_api_key": "never-return-this"},
    {"chat_speak": "false"}, {"voice_loop": 0}, {"llm_reasoning": None},
    {"vad": {"enabled": "false"}}, {"vad": {"speech_confidence": True}},
    {"vad": {"silence_threshold": float("nan")}},
    {"vad": {"speech_confidence": float("inf")}},
    {"vad": {"silence_threshold": 10 ** 400}},
    {"vad_gate": {"warmup_frames": 2.5}}, {"vad_gate": {"warmup_frames": 21}},
    {"vad_gate": {"smooth_window_size": 7}},
    {"vad": {"semantic_min_silence": 0.2}}, {"vad": {}},
    {"wake": {"cooldown": 1}}, {"wake": {"threshold": {"unknown": 0.3}}},
    {"wake_words": {"unknown": ["hello"]}},
    {"wake_words": {"moonlight": [None]}},
    {"wake_enabled": True, "listen_all": True},
    {"owner": "panel"}, {"mic_muted": True, "owner": 9},
    {"mic_muted": True, "owner": "a", "mic_owner": "b"},
    {"mic_muted_owner": "panel"}, {"token": "never-return-this"},
    {"execution_access": "root"}, {"llm_mode": "mistyped"},
    {"tts_engine": "invented"}, {"llm_local_model": False},
    {"asr_service_http": "file:///tmp/not-a-server"},
    {"asr_service_http": "http://not a host"},
    {"asr_service_http": "http://user:never-return-this@example.com"},
    {"asr_legacy_ws": "http://127.0.0.1:8765/ws"},
])
def test_invalid_complete_request_has_no_persistence_side_effect(body, tmp_path):
    target = tmp_path / "not-created" / "runtime-settings.json"
    with pytest.raises(R.ValidationError) as error:
        R.validate_updates(body)
    assert "never-return-this" not in str(error.value)
    assert not target.parent.exists()


def test_valid_nested_update_is_copied_and_normalized():
    body = {"llm_mode": "cloud", "tts_engine": "gpt-sovits",
            "vad": {"silence_threshold": 1, "enabled": False},
            "vad_gate": {"warmup_frames": 0, "speech_on": 0.95},
            "wake": {"threshold": {"moonlight": 0.01, "zero_two": 1}},
            "wake_words": {"words": {"moonlight": ["  Hello Moonlight  "]}},
            "barge_in": {"rms_duration": 3, "rms_threshold": 0.01}}
    original = copy.deepcopy(body)
    result = R.validate_updates(body)
    assert body == original
    assert result["llm_mode"] == "omni"
    assert result["tts_engine"] == "gsv_lite"
    assert result["wake_words"] == {"moonlight": ["hello moonlight"]}
    assert result["vad"]["silence_threshold"] == 1.0
    assert type(result["vad_gate"]["warmup_frames"]) is int
    result["vad"]["enabled"] = True
    assert body["vad"]["enabled"] is False


def test_url_validation_does_not_make_network_calls(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Validation must not contact an endpoint")
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    result = R.validate_updates({
        "llm_router_url": "https://api.example.com/v1/",
        "llm_local_url": "http://127.0.0.1:8081/v1",
        "asr_service_http": "http://127.0.0.1:8780/",
        "asr_service_ws": "ws://127.0.0.1:8780/v1/asr/stream",
    })
    assert result["asr_service_http"] == "http://127.0.0.1:8780"
    assert result["llm_router_url"].startswith("https://api.example.com/")


def test_atomic_merge_is_private_and_survives_a_fresh_process(tmp_path):
    target = tmp_path / "settings.json"
    R.persist_updates({"chat_speak": False, "wake": {"threshold": {"moonlight": 0.2}}}, target)
    expected = R.persist_updates({"llm_reasoning": False, "wake": {"threshold": {"zero_two": 0.1}}}, target)
    assert expected["wake"]["threshold"] == {"moonlight": 0.2, "zero_two": 0.1}
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    module_dir = str(Path(R.__file__).parent)
    script = "import sys,json;sys.path.insert(0,sys.argv[1]);import runtime_settings;print(json.dumps(runtime_settings.load(sys.argv[2])))"
    check = subprocess.run([sys.executable, "-c", script, module_dir, str(target)],
                           capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(check.stdout) == expected


def test_lease_and_external_owner_fields_are_never_persisted(tmp_path):
    target = tmp_path / "settings.json"
    body = {"mic_muted": True, "owner": "test-panel", "mic_owner": "test-panel",
            "llm_mode": "cloud", "execution_access": "system",
            "persona": "zero_two", "asr_backend": "service",
            "llm_cloud_model": "example-model",
            "wake_words": {"moonlight": ["hello moonlight"]}}
    assert R.persist_updates(body, target) == {}
    assert not target.exists()
    saved = R.persist_updates({**body, "chat_speak": False}, target)
    assert saved == {"chat_speak": False}
    assert set(json.loads(target.read_text())["settings"]) == {"chat_speak"}


def test_wake_legacy_alias_has_one_durable_meaning(tmp_path):
    target = tmp_path / "settings.json"
    assert R.persist_updates({"wake_enabled": False}, target) == {"listen_all": True}
    assert R.load(target) == {"listen_all": True}
    assert "wake_enabled" not in target.read_text()


def test_invalid_request_does_not_create_storage(tmp_path):
    target = tmp_path / "not-created" / "settings.json"
    with pytest.raises(R.ValidationError):
        R.persist_updates({"chat_speak": False, "vad": {"speech_confidence": "0.4"}}, target)
    assert not target.parent.exists()


def test_acknowledgements_select_only_successfully_applied_values():
    body = {"chat_speak": False, "llm_reasoning": False, "verify": {"enabled": True},
            "vad": {"silence_threshold": 1.1, "enabled": False},
            "llm_cloud_model": "external", "wake_enabled": False}
    changed = {"chat_speak": False, "llm_reasoning": "false",
               "verify.enabled": False, "vad.silence_threshold": 1.1,
               "vad": {"enabled": False}, "llm_error": "failed",
               "wake_enabled": False}
    assert R.acknowledged_updates(body, changed) == {
        "chat_speak": False, "vad": {"silence_threshold": 1.1, "enabled": False},
        "listen_all": True}
    assert R.acknowledged_updates({"chat_speak": False}, {}) == {}
    assert R.acknowledged_updates({"vad": {"silence_threshold": 1.1}},
                                  {"vad.silence_threshold": 10 ** 400}) == {}


def test_failed_atomic_replace_preserves_prior_snapshot(monkeypatch, tmp_path):
    target = tmp_path / "settings.json"
    R.persist_updates({"chat_speak": True}, target)
    before = target.read_bytes()
    def fail(*args):
        raise OSError("injected replace failure")
    monkeypatch.setattr(R.os, "replace", fail)
    with pytest.raises(R.StorageError) as error:
        R.persist_updates({"chat_speak": False}, target)
    assert error.value.committed is False
    assert target.read_bytes() == before
    assert not list(tmp_path.glob(".runtime-settings-*"))


def test_post_commit_sync_error_is_not_reported_as_no_change(monkeypatch, tmp_path):
    target = tmp_path / "settings.json"
    R.persist_updates({"chat_speak": True}, target)
    original = R.os.fsync
    calls = []
    def fail_directory(fd):
        calls.append(fd)
        if len(calls) == 2:
            raise OSError("injected directory sync failure")
        return original(fd)
    monkeypatch.setattr(R.os, "fsync", fail_directory)
    with pytest.raises(R.StorageError) as error:
        R.persist_updates({"chat_speak": False}, target)
    assert error.value.committed is True
    assert R.load(target)["chat_speak"] is False


def test_concurrent_writers_do_not_lose_independent_keys(tmp_path):
    target = tmp_path / "settings.json"
    keys = ["chat_speak", "llm_reasoning", "voice_loop", "fast_reply",
            "predict", "tts_stream", "asr_vad_gate", "asr_smart_endpoint"]
    with ThreadPoolExecutor(max_workers=len(keys)) as pool:
        list(pool.map(lambda key: R.persist_updates({key: True}, target), keys))
    assert R.load(target) == {key: True for key in keys}


@pytest.mark.parametrize("raw", [
    '{"version":1,"settings":{"chat_speak":"false"}}',
    '{"version":1,"settings":{"mic_muted":true}}',
    '{"version":1,"settings":{"llm_mode":"omni"}}',
    '{"version":true,"settings":{}}',
    '{"version":2,"settings":{}}', '{"version":1,"settings":{},"extra":true}',
    'not-json',
])
def test_invalid_saved_data_is_not_silently_replaced(raw, tmp_path):
    target = tmp_path / "settings.json"
    target.write_text(raw)
    target.chmod(0o600)
    with pytest.raises(R.ValidationError):
        R.persist_updates({"chat_speak": False}, target)
    assert target.read_text() == raw


def test_symlink_and_world_readable_state_are_rejected(tmp_path):
    victim = tmp_path / "victim.json"
    victim.write_text('{"version":1,"settings":{"chat_speak":true}}')
    victim.chmod(0o600)
    target = tmp_path / "settings.json"
    target.symlink_to(victim)
    with pytest.raises(R.StorageError):
        R.persist_updates({"chat_speak": False}, target)
    assert json.loads(victim.read_text())["settings"]["chat_speak"] is True
    target.unlink()
    target.write_text(victim.read_text())
    target.chmod(0o644)
    with pytest.raises(R.StorageError):
        R.load(target)


def test_bootstrap_preserves_external_choices_and_lease_defaults():
    config = {"mic_muted": False, "llm_mode": "omni", "audio": {"device": "kept"},
              "vad": {"silence_threshold": 0.9, "semantic_min_silence": 0.3}}
    saved = {"chat_speak": False, "llm_reasoning": False, "listen_all": False,
             "vad": {"silence_threshold": 1.2, "enabled": False},
             "heartbeat": {"enabled": True}}
    returned = R.bootstrap_config(config, saved)
    assert config["llm_mode"] == "omni"
    assert config["mic_muted"] is False
    assert config["audio"] == {"device": "kept"}
    assert config["vad"]["semantic_min_silence"] == 0.3
    assert config["vad"]["silence_threshold"] == 1.2
    returned["vad"]["enabled"] = True
    assert config["vad"]["enabled"] is False
    before = copy.deepcopy(config)
    with pytest.raises(R.ValidationError):
        R.bootstrap_config(config, {"mic_muted": True})
    assert config == before


def test_module_bootstrap_updates_only_existing_preference_owners():
    voice = SimpleNamespace(LLM_REASONING_ENABLED=True, LLM_STREAM_ENABLED=True,
                            TTS_STREAM_ENABLED=True, TTS_ENGINE="pocket")
    calls = []
    asr = SimpleNamespace(set_stream_flags=lambda **kw: calls.append(kw),
                          endpoint_config={"backend": "external-owner"})
    result = R.apply_module_flags(
        {"llm_reasoning": False, "tts_stream": False, "tts_engine": "gsv_lite",
         "asr_vad_gate": False, "asr_smart_endpoint": True},
        voice_module=voice, asr_module=asr)
    assert voice.LLM_REASONING_ENABLED is False
    assert voice.LLM_STREAM_ENABLED is True
    assert voice.TTS_STREAM_ENABLED is False
    assert voice.TTS_ENGINE == "gsv_lite"
    assert calls == [{"vad_gate": False, "smart_endpoint": True}]
    assert asr.endpoint_config == {"backend": "external-owner"}
    assert result["asr_smart_endpoint"] is True


def test_xdg_path_does_not_repurpose_user_environment(monkeypatch, tmp_path):
    before_home = os.environ.get("HOME")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert R.state_path() == tmp_path / "starlight/runtime-settings.json"
    assert os.environ.get("HOME") == before_home


def test_successful_update_aliases_and_partial_failures_are_scoped():
    body = {"chat_speak": False, "tts_stream": True, "llm_reasoning": False,
            "asr_vad_gate": False, "asr_smart_endpoint": True,
            "asr_streaming": False, "vad": {"enabled": False, "silence_threshold": 1.1}}
    changed = {
        "chat_speak": False, "tts_stream": True, "tts_stream_error": "sync failed",
        "llm_reasoning": False, "llm_error": "external endpoint failed",
        "asr_stream": {"vad_gate": False, "smart_endpoint": True},
        "asr_error": "external endpoint failed", "asr_streaming": False,
        "vad.enabled": False, "vad.enabled_error": "not applied",
        "vad.silence_threshold": 1.1,
    }
    assert R.successful_updates(body, changed) == {
        "chat_speak": False, "llm_reasoning": False,
        "asr_vad_gate": False, "asr_smart_endpoint": True, "asr_streaming": False,
        "vad": {"silence_threshold": 1.1}}
    changed["asr_stream_error"] = "stream flag owner failed"
    result = R.successful_updates(body, changed)
    assert "asr_vad_gate" not in result and "asr_smart_endpoint" not in result
    assert result["asr_streaming"] is False


def test_group_and_aggregate_errors_do_not_persist_provisional_ack(tmp_path):
    body = {"chat_speak": False, "vad": {"enabled": False}}
    changed = {"chat_speak": False, "vad": {"enabled": False, "error": "failure"}}
    applied = R.successful_updates(body, changed)
    assert applied == {"chat_speak": False}
    assert R.persist_updates(applied, tmp_path / "settings.json") == applied
    assert R.successful_updates(body, {**changed, "error": "unlocalized failure"}) == {}
    assert R.successful_updates(body, {"chat_speak": False, "errors": ["unlocalized"]}) == {}
    assert R.successful_updates(body, {
        "chat_speak": False, "vad.enabled": False, "errors": {"vad": "failed"}
    }) == {"chat_speak": False}
