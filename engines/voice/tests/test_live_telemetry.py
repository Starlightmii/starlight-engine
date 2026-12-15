"""Telemetry freshness contracts without production state or model requests."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sys
import time
from types import MethodType, SimpleNamespace

import pytest

import llm_endpoints
import realtime_voice
from brain import activity, provider, provider_settings as settings
from test_permissions_http import api

VOICE = Path(__file__).resolve().parents[1]
REAL_PROVIDER_STATUS = provider.status


def assert_stamp(value):
    assert isinstance(value, dict)
    assert isinstance(value.get("instance_id"), str) and len(value["instance_id"]) >= 16
    assert type(value.get("sequence")) is int and value["sequence"] > 0
    parsed = datetime.fromisoformat(value["generated_at"].replace("Z", "+00:00"))
    assert parsed.utcoffset() is not None and parsed.utcoffset().total_seconds() == 0
    return value


@pytest.fixture
def telemetry_state(monkeypatch, tmp_path):
    state = SimpleNamespace(
        mode="local", local_model="loaded-local-A",
        config={"router_url": "https://cloud.fixture.invalid/v1",
                "local_url": "http://127.0.0.1:19031/v1",
                "cloud_model": "cloud-configured-A", "local_model": "auto"},
        tasks=[], cfg_reads=0, mode_reads=0,
    )
    def get_config():
        state.cfg_reads += 1
        return dict(state.config)
    def get_mode():
        state.mode_reads += 1
        return state.mode
    monkeypatch.setattr(llm_endpoints, "get_llm_config", get_config)
    monkeypatch.setattr(realtime_voice, "get_mode", get_mode)
    monkeypatch.setattr(provider, "_credential", lambda base: "test-only-private-credential")
    monkeypatch.setattr(provider, "_execution_status", lambda: {
        "agent_mode": "universal", "workspace": "host",
        "execution_access": "system", "approval_required": False})
    monkeypatch.setattr(provider, "local_status", lambda cfg=None: {
        "state": "ready", "model": state.local_model, "display_model": state.local_model,
        "models": [state.local_model], "context": 8192,
        "native_tools": True, "key_configured": False,
        "base_url": (cfg or state.config)["local_url"]})
    monkeypatch.setattr(provider, "status", REAL_PROVIDER_STATUS)
    monkeypatch.setattr(settings, "_test_path", lambda: tmp_path / "provider-tests.json")
    monkeypatch.setattr(settings, "_BUSY", {})
    monkeypatch.setattr(settings, "_OBSERVATIONS", deque(maxlen=20))
    monkeypatch.setattr(activity, "snapshot", lambda: {
        "active": copy.deepcopy(state.tasks), "recent": [],
        "counts": {}, "at": time.time()})
    return state


def test_provider_status_uses_supplied_frozen_config_and_mode(telemetry_state, monkeypatch):
    frozen = dict(telemetry_state.config, cloud_model="frozen-cloud")
    def reread():
        pytest.fail("Frozen telemetry reread mutable provider preferences")
    monkeypatch.setattr(llm_endpoints, "get_llm_config", reread)
    monkeypatch.setattr(realtime_voice, "get_mode", reread)
    result = provider.status(cfg=frozen, mode="omni")
    assert result["provider"] == "cloud" and result["mode"] == "omni"
    assert result["model"] == "frozen-cloud"
    assert result.get("context") is None
    assert result["local"]["model"] == "loaded-local-A"


def test_snapshot_takes_one_configuration_and_mode_snapshot(telemetry_state, monkeypatch):
    state = telemetry_state
    state.mode = "omni"
    observed = []
    original_view = settings.view
    def racing_view(which, cfg=None):
        observed.append((which, dict(cfg)))
        # Simulate a setting changing after this snapshot captured its input.
        # A nested status() reread must not produce a mixed response.
        state.mode = "local"
        state.config["cloud_model"] = "later-cloud"
        return original_view(which, cfg)
    monkeypatch.setattr(settings, "view", racing_view)
    result = settings.snapshot()
    assert state.cfg_reads == 1 and state.mode_reads == 1
    assert result["mode"] == "omni"
    assert result["config"]["cloud_model"] == "cloud-configured-A"
    assert result["providers"]["cloud"]["model"] == "cloud-configured-A"
    assert result["configured"]["model"] == "cloud-configured-A"
    assert result["configured"]["provider"] == "cloud"
    assert result["active"] == result["configured"]
    assert all(cfg["cloud_model"] == "cloud-configured-A" for _, cfg in observed)
    assert_stamp(result["telemetry"])


def test_configured_running_and_last_observed_models_do_not_replace_each_other(telemetry_state):
    state = telemetry_state
    state.mode = "omni"
    state.tasks = [{"id": "running-local-task", "provider": "local",
                    "model": "task-frozen-local", "display_model": "Local weights",
                    "status": "running", "label": "private task text"}]
    settings.record_use(SimpleNamespace(name="local", base=state.config["local_url"],
                                        model="previous-local"), True, elapsed_ms=15)
    first = settings.snapshot()
    assert first["configured"]["model"] == "cloud-configured-A"
    assert first["running_tasks"][0]["model"] == "task-frozen-local"
    assert first["last_request"]["model"] == "previous-local"
    assert "private task text" not in json.dumps(first)
    assert "test-only-private-credential" not in json.dumps(first)
    state.config["cloud_model"] = "cloud-configured-B"
    second = settings.snapshot()
    assert second["configured"]["model"] == "cloud-configured-B"
    assert second["running_tasks"] == first["running_tasks"]
    assert second["last_request"] == first["last_request"]
    assert second["telemetry"]["instance_id"] == first["telemetry"]["instance_id"]
    assert second["telemetry"]["sequence"] > first["telemetry"]["sequence"]


def test_local_discovery_refresh_changes_loaded_model_without_changing_selection(telemetry_state):
    first = settings.snapshot()
    assert first["config"]["local_model"] == "auto"
    telemetry_state.local_model = "loaded-local-B"
    second = settings.snapshot()
    assert second["config"]["local_model"] == "auto"
    assert second["configured"]["model"] == "loaded-local-B"
    assert second["providers"]["local"]["model"] == "loaded-local-B"
    assert first["configured"]["model"] == "loaded-local-A"


def test_cloud_mode_does_not_publish_local_context_as_cloud_context(telemetry_state):
    telemetry_state.mode = "omni"
    value = settings.snapshot()
    assert value["configured"]["provider"] == "cloud"
    assert value["configured"].get("context") is None
    assert value["providers"]["local"]["discovery"]["context"] == 8192


def fresh_telemetry_module():
    # Loading the actual module in a separate namespace simulates a new process
    # without mutating the running module used by other handler tests.
    path = VOICE / "runtime_telemetry.py"
    spec = importlib.util.spec_from_file_location("_telemetry_restart_" + str(time.monotonic_ns()), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_metadata_is_monotonic_and_instance_changes_on_restart():
    first_process = fresh_telemetry_module()
    first = assert_stamp(first_process.stamp())
    second = assert_stamp(first_process.stamp())
    assert first["instance_id"] == second["instance_id"]
    assert second["sequence"] > first["sequence"]
    assert datetime.fromisoformat(second["generated_at"].replace("Z", "+00:00")) >= datetime.fromisoformat(first["generated_at"].replace("Z", "+00:00"))
    restarted = assert_stamp(fresh_telemetry_module().stamp())
    assert restarted["instance_id"] != first["instance_id"]


def test_metadata_sequence_is_unique_across_concurrent_readers():
    module = fresh_telemetry_module()
    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(lambda _: module.stamp(), range(64)))
    assert len({value["instance_id"] for value in values}) == 1
    assert len({value["sequence"] for value in values}) == len(values)
    for value in values:
        assert_stamp(value)


@pytest.fixture
def telemetry_api(api, telemetry_state, monkeypatch):
    import live_asr
    import tts_endpoints
    import voice_loop

    state = telemetry_state
    engine = api.engine
    # The permission fixture installs lightweight stubs. Restore the actual
    # status implementation while keeping all preferences and discovery local.
    monkeypatch.setattr(provider, "status", REAL_PROVIDER_STATUS)
    pipe = engine.PIPELINE
    for name in ("aec", "vad", "wake", "cmd_buf", "semantic_vad",
                 "live_asr", "verifier", "barge_in"):
        setattr(pipe, name, SimpleNamespace(stats=lambda: {}))
    pipe.capture = SimpleNamespace(stats=lambda: {}, native_aec_active=lambda: False)
    pipe.speech_turn_status = lambda: {}
    pipe.post_wake = False
    pipe._tap_chunks = None
    pipe.vad_telemetry = None
    pipe._caption_turn_token = None
    pipe._t0 = time.time() - 10
    state.gpu = {"gpu": {"used_mib":1280,"free_mib":4544,"total_mib":6144,
                            "reserved_mib":320,"util_pct":12, "source":"nvml",
                            "parts":[("llm",1200)]}, "sample_age_s":1.0, "fresh":True}
    pipe._gpu_admission_status = lambda: dict(state.gpu)
    pipe._tui4_cache = {
        "ts": time.time(), "ports": {"8081": True},
        "gpu": {"vram_used_gb": 5.75},
        "llm_mode": "obsolete-mode", "persona": "obsolete-persona",
        "tts_engine": "obsolete-tts", "tts_backend": "obsolete-backend",
        "tts_endpoint": "http://obsolete-tts.invalid", "asr_backend": "obsolete-asr",
        "asr_endpoint": "ws://obsolete.invalid", "uptime_s": -100,
    }
    pipe._tui4_stats = MethodType(engine.VoicePipeline._tui4_stats, pipe)
    pipe.stats = MethodType(engine.VoicePipeline.stats, pipe)
    monkeypatch.setattr(engine, "_assistant_sleeping", lambda: False)
    monkeypatch.setattr(engine, "_wake_words_state", lambda: {})
    monkeypatch.setattr(engine, "CAPTIONS", SimpleNamespace(status=lambda: {}, token=lambda: None))
    state.asr = {"backend": "service", "effective_ws": "ws://fixture-a.invalid/stream",
                 "service_http": "http://fixture-a.invalid",
                 "service_ws": "ws://fixture-a.invalid/stream",
                 "legacy_ws": "ws://fixture-legacy.invalid/ws", "effective_http": "http://fixture-a.invalid"}
    state.tts = {"backend": "gsv_lite", "base_url": "http://fixture-tts.invalid:9880",
                 "host": "fixture-tts.invalid", "port": "9880"}
    monkeypatch.setattr(live_asr, "get_asr_config", lambda: dict(state.asr))
    monkeypatch.setattr(tts_endpoints, "get_tts_config", lambda: dict(state.tts))
    monkeypatch.setattr(voice_loop, "TTS_ENGINE", "gsv_lite")
    api.state = state
    return api


def test_warm_resource_cache_does_not_freeze_runtime_selection(telemetry_api, monkeypatch):
    import voice_loop
    api = telemetry_api
    state, pipe = api.state, api.engine.PIPELINE
    state.mode = "omni"
    pipe.last_wake_persona = "zero_two"
    first = pipe.stats()
    assert first["llm_mode"] == first["activity"]["provider"]["mode"] == "omni"
    assert first["persona"] == "zero_two"
    assert first["tts_engine"] == "gsv_lite"
    assert first["tts_backend"] == "gsv_lite"
    assert first["tts_endpoint"] == "http://fixture-tts.invalid:9880"
    assert first["asr_backend"] == "service"
    assert first["asr_endpoint"] == "ws://fixture-a.invalid/stream"
    assert first["uptime_s"] >= 10
    assert first["ports"] == {"8081": True}
    assert first["gpu"]["vram_used_gb"] == 1.25
    assert first["gpu"]["parts"] == [("llm",1200)]
    assert first["gpu"]["sample_age_s"] == 1
    assert "resource_sampled_at" in first and first["resource_age_s"] >= 0
    assert_stamp(first["telemetry"])

    state.mode = "local"
    state.asr.update(backend="legacy", effective_ws="ws://fixture-legacy.invalid/ws")
    state.tts.update(backend="gpt_sovits", base_url="http://next-tts.invalid:9080")
    monkeypatch.setattr(voice_loop, "TTS_ENGINE", "gpt_sovits")
    pipe.last_wake_persona = "moonlight"
    pipe._t0 -= 10
    second = pipe.stats()
    assert second["llm_mode"] == second["activity"]["provider"]["mode"] == "local"
    assert second["persona"] == "moonlight"
    assert second["tts_engine"] == "gpt_sovits"
    assert second["tts_backend"] == "gpt_sovits"
    assert second["tts_endpoint"] == "http://next-tts.invalid:9080"
    assert second["asr_backend"] == "legacy"
    assert second["asr_endpoint"] == "ws://fixture-legacy.invalid/ws"
    assert second["uptime_s"] >= first["uptime_s"] + 9
    assert second["ports"] == first["ports"]
    assert second["gpu"] == first["gpu"]
    assert second["resource_sampled_at"] == first["resource_sampled_at"]
    assert second["resource_age_s"] >= first["resource_age_s"]
    assert second["telemetry"]["sequence"] > first["telemetry"]["sequence"]


def test_activity_distinguishes_configured_provider_from_running_task(telemetry_api):
    state = telemetry_api.state
    state.mode = "omni"
    state.tasks = [{"id": "inflight", "provider": "local", "model": "frozen-model",
                    "display_model": "Frozen weights", "status": "running"}]
    value = telemetry_api.engine._activity_snapshot()
    assert value["configured_provider"] == value["provider"]
    assert value["configured_provider"]["provider"] == "cloud"
    assert value["active"][0]["provider"] == "local"
    assert value["active"][0]["model"] == "frozen-model"
    assert_stamp(value["telemetry"])


def test_http_telemetry_envelopes_share_process_identity_and_do_not_cache(telemetry_api):
    results = []
    for path in ("/health", "/providers", "/activity", "/stats"):
        status, headers, value = telemetry_api.request("GET", path)
        assert status == 200
        assert headers["Cache-Control"] == "no-store"
        results.append(assert_stamp(value["telemetry"]))
    assert len({value["instance_id"] for value in results}) == 1
    sequences = [value["sequence"] for value in results]
    assert sequences == sorted(sequences) and len(set(sequences)) == len(sequences)


def test_configured_asr_route_does_not_replace_active_generation_telemetry(telemetry_api):
    state, pipe = telemetry_api.state, telemetry_api.engine.PIPELINE
    frozen = dict(state.asr)
    pipe.live_asr = SimpleNamespace(
        active=True, backend="service", _session_config=frozen,
        stats=lambda: {"active": True, "backend": "service",
                       "endpoint": frozen["effective_ws"]})
    state.asr.update(backend="legacy", effective_ws="ws://next-asr.invalid/ws")
    current = pipe.stats()
    assert current["asr_backend"] == "legacy"
    assert current["asr_endpoint"] == "ws://next-asr.invalid/ws"
    assert current["asr_active_backend"] == "service"
    assert current["asr_active_endpoint"] == "ws://fixture-a.invalid/stream"
    pipe.live_asr.active = False
    stopped = pipe.stats()
    assert stopped["asr_active_backend"] is None
    assert stopped["asr_active_endpoint"] is None


def test_gpu_age_updates_independently_of_port_cache(telemetry_api):
    pipe = telemetry_api.engine.PIPELINE
    first = pipe.stats()
    telemetry_api.state.gpu.update(sample_age_s=5.5)
    second = pipe.stats()
    assert first["resource_sampled_at"] == second["resource_sampled_at"]
    assert second["gpu"]["sample_age_s"] == 5.5
    telemetry_api.state.gpu.update(fresh=False, sample_age_s=20)
    assert "gpu" not in pipe.stats()
