"""Provider telemetry must describe the selected real execution policy."""
import pytest

import llm_endpoints
import realtime_voice
from brain import provider
from desktop import access


@pytest.fixture
def configured_status(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "universal")
    monkeypatch.setattr(access, "local_override", lambda: tmp_path / "unused-override")
    cfg = {"local_url": "http://127.0.0.1:8081/v1",
           "router_url": "http://127.0.0.1:20128/v1", "cloud_model": "fixture-cloud"}
    monkeypatch.setattr(llm_endpoints, "get_llm_config", lambda: cfg)
    monkeypatch.setattr(provider, "local_status", lambda _cfg: {
        "state": "ready", "model": "fixture-local", "native_tools": True,
        "context": 4096, "key_configured": False})
    monkeypatch.setattr(provider, "_credential", lambda _base: "")
    return cfg


@pytest.mark.parametrize("inference", ["local", "omni"])
def test_status_tracks_full_and_ask_without_restart(configured_status, monkeypatch, inference):
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: inference)
    access.set_mode("system")
    full = provider.status()
    assert full["workspace"] == "host" and full["execution_access"] == "system"
    assert full["approval_required"] is False and full["agent_mode"] == "universal"
    assert full["provider"] == ("local" if inference == "local" else "cloud")
    access.set_mode("ask")
    ask = provider.status()
    assert ask["workspace"] == "host" and ask["execution_access"] == "ask"
    assert ask["approval_required"] is True
    assert ask["model"] == full["model"]


@pytest.mark.parametrize("historical", ["full", "conversation"])
def test_historical_native_grants_keep_isolated_workspace(configured_status, monkeypatch, historical):
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "local")
    access.set_mode(historical)
    result = provider.status()
    assert result["execution_access"] == historical
    assert result["workspace"] == "isolated" and result["approval_required"] is True


@pytest.mark.parametrize("inference", ["local", "omni"])
def test_legacy_runtime_does_not_claim_full_host_execution(configured_status, monkeypatch, inference):
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: inference)
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "legacy")
    access.set_mode("system")
    result = provider.status()
    assert result["agent_mode"] == "legacy" and result["workspace"] == "isolated"
    assert result["execution_access"] == "system" and result["approval_required"] is True


def test_cloud_configuration_failure_still_reports_execution_policy(configured_status, monkeypatch):
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "omni")
    configured_status["router_url"] = "ftp://invalid"
    access.set_mode("system")
    result = provider.status()
    assert result["valid"] is False
    assert result["workspace"] == "host" and result["execution_access"] == "system"
    assert result["approval_required"] is False
