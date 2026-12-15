"""Protected provider API integration using the isolated voice-handler fixture."""
import json

import pytest

import realtime_voice
from brain import provider, provider_settings as settings
from test_permissions_http import api
from test_provider_settings import provider_state, file_snapshot


@pytest.fixture
def providers_api(provider_state, api, monkeypatch):
    # The generic permission fixture deliberately stubs provider.status.
    # Reinstall this test's temp-backed view after it has built the HTTP server.
    monkeypatch.setattr(provider, "status", provider_state.status)
    return api


def control(api, **extra):
    return {"X-Starlight-Control": api.token(), **extra}


def test_public_snapshot_is_local_only_redacted_and_does_not_call_model(providers_api, provider_state):
    status, headers, data = providers_api.request("GET", "/providers")
    assert status == 200
    assert headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in headers
    assert data["mode"] == "local"
    assert data["providers"]["cloud"]["key_configured"] is True
    assert data["providers"]["cloud"]["last_test"] is None
    assert "fixture-private-key-A" not in json.dumps(data)
    assert "control_token" not in data
    assert not provider_state.requests


@pytest.mark.parametrize("path,body", [("/providers/config", {"provider": "cloud", "mode": "cloud"}),
                                       ("/providers/test", {"provider": "cloud"})])
@pytest.mark.parametrize("headers", [{}, {"X-Starlight-Control": "expired"}])
def test_writes_and_explicit_tests_require_current_control_token(providers_api, provider_state, path, body, headers):
    before = file_snapshot(provider_state)
    status, response_headers, data = providers_api.request("POST", path, body=body, headers=headers)
    assert status == 403
    assert response_headers["Cache-Control"] == "no-store"
    assert file_snapshot(provider_state) == before
    assert not provider_state.requests


@pytest.mark.parametrize("method,path,body", [("GET", "/providers", None),
                                              ("POST", "/providers/config", {"provider": "cloud", "mode": "cloud"}),
                                              ("POST", "/providers/test", {"provider": "cloud"})])
@pytest.mark.parametrize("extra", [{"Origin": "https://evil.example"}, {"Host": "127.0.0.1.evil.example"}])
def test_foreign_origin_or_host_cannot_use_even_a_valid_token(providers_api, provider_state, method, path, body, extra):
    before = file_snapshot(provider_state)
    status, headers, data = providers_api.request(method, path, body=body, headers=control(providers_api, **extra))
    assert status == 403
    assert headers.get("Access-Control-Allow-Origin") != "*"
    assert file_snapshot(provider_state) == before
    assert not provider_state.requests


def test_new_process_nonce_is_required_after_rotation(providers_api, provider_state, monkeypatch):
    old = providers_api.token()
    monkeypatch.setattr(providers_api.engine, "_CONTROL_TOKEN", "rotated-fixture-control-token")
    body = {"provider": "cloud", "mode": "cloud"}
    before = file_snapshot(provider_state)
    status, _, _ = providers_api.request("POST", "/providers/config", body=body,
                                         headers={"X-Starlight-Control": old})
    assert status == 403 and file_snapshot(provider_state) == before
    status, _, data = providers_api.request("POST", "/providers/config", body=body, headers=control(providers_api))
    assert status == 200 and data["ok"]
    assert realtime_voice.get_mode() == "omni"


def test_config_round_trip_applies_mode_endpoint_model_and_private_key(providers_api, provider_state):
    origin = "http://localhost:3000"
    secret = "http-fixture-private-key"
    body = {"provider": "cloud", "base_url": "https://new.fixture.invalid/v1/", "model": "new-fixture-model",
            "mode": "cloud", "api_key": secret}
    status, headers, result = providers_api.request("POST", "/providers/config", body=body,
                                                   headers=control(providers_api, Origin=origin))
    assert status == 200 and result["ok"]
    assert headers["Access-Control-Allow-Origin"] == origin
    assert headers["Cache-Control"] == "no-store"
    assert result["settings"]["mode"] == "omni"
    cloud = result["settings"]["providers"]["cloud"]
    assert cloud["base_url"] == "https://new.fixture.invalid/v1"
    assert cloud["model"] == "new-fixture-model" and cloud["key_configured"] is True
    assert secret not in json.dumps(result)
    assert provider._credential(cloud["base_url"]) == secret
    assert not provider_state.requests


@pytest.mark.parametrize("path,body", [("/providers/config", None), ("/providers/config", []),
                                       ("/providers/config", {"provider": "cloud", "mode": "cloud", "extra": True}),
                                       ("/providers/config", {"provider": "cloud", "clear_key": "false"}),
                                       ("/providers/test", {"provider": "cloud", "mode": "cloud"}),
                                       ("/providers/test", {"provider": "unknown"})])
def test_invalid_api_payload_has_no_config_or_model_side_effect(providers_api, provider_state, path, body):
    before = file_snapshot(provider_state)
    status, _, _ = providers_api.request("POST", path, body=body, headers=control(providers_api))
    assert status == 400
    assert file_snapshot(provider_state) == before
    assert not provider_state.requests


@pytest.mark.parametrize("raw", [b"{", b'{"provider":"cloud","provider":"local"}',
                                  b'{"provider":"cloud","mode":NaN}'])
def test_invalid_json_is_rejected_before_backend(providers_api, provider_state, raw):
    before = file_snapshot(provider_state)
    status, _, _ = providers_api.request("POST", "/providers/config", raw=raw,
                                         headers=control(providers_api, **{"Content-Type": "application/json"}))
    assert status == 400
    assert file_snapshot(provider_state) == before


def test_wrong_content_type_and_oversize_body_are_rejected(providers_api, provider_state):
    before = file_snapshot(provider_state)
    status, _, _ = providers_api.request("POST", "/providers/config", raw=b"{}",
        headers=control(providers_api, **{"Content-Type": "text/plain"}))
    assert status == 415
    status, _, _ = providers_api.request("POST", "/providers/config", raw=b"{}",
        headers=control(providers_api, **{"Content-Type": "application/json", "Content-Length": "65537"}))
    assert status == 413
    assert file_snapshot(provider_state) == before


def test_explicit_api_check_saves_result_without_changing_selected_mode(providers_api, provider_state):
    status, _, result = providers_api.request("POST", "/providers/test", body={"provider": "cloud"}, headers=control(providers_api))
    assert status == 200 and result["ok"] is True
    assert result["test"]["tools_executed"] == 0
    assert result["settings"]["providers"]["cloud"]["last_test"]["ok"] is True
    assert realtime_voice.get_mode() == "local"
    assert len(provider_state.requests) == 1


def test_api_check_failure_exposes_safe_facts_without_secret_or_raw_body(providers_api, provider_state):
    def fail(*args, **kwargs):
        raise provider.ProviderError("Provider HTTP 401 raw body fixture-private-key-A")
    provider_state.behavior = fail
    status, _, result = providers_api.request("POST", "/providers/test", body={"provider": "cloud"}, headers=control(providers_api))
    assert status == 200 and result["ok"] is False
    assert result["test"]["error"]["code"] == "authentication_failed"
    assert "fixture-private-key-A" not in json.dumps(result)
    assert "raw body" not in json.dumps(result)
    assert len(provider_state.requests) == 1


def test_busy_check_is_http_conflict_without_second_provider_request(providers_api, provider_state):
    settings._BUSY["cloud"] = settings._configuration("cloud")[3]
    status, _, result = providers_api.request("POST", "/providers/test", body={"provider": "cloud"}, headers=control(providers_api))
    assert status == 409 and result["ok"] is False
    assert not provider_state.requests


def test_write_failure_is_http_500_and_restores_prior_state(providers_api, provider_state, monkeypatch):
    before = file_snapshot(provider_state)
    def fail(value):
        raise OSError("fixture-private-key-A synthetic persistence failure")
    monkeypatch.setattr(realtime_voice, "set_mode", fail)
    status, _, result = providers_api.request("POST", "/providers/config",
        body={"provider": "cloud", "model": "must-not-remain", "mode": "cloud"}, headers=control(providers_api))
    assert status == 500 and result["ok"] is False
    assert "fixture-private-key-A" not in json.dumps(result)
    assert file_snapshot(provider_state) == before


@pytest.mark.parametrize("path,method", [("/providers", "GET"), ("/providers/config", "POST"), ("/providers/test", "POST")])
def test_provider_preflight_requires_trusted_local_origin(providers_api, path, method):
    headers = {"Origin": "http://localhost:3000", "Access-Control-Request-Method": method,
               "Access-Control-Request-Headers": "Content-Type, X-Starlight-Control"}
    status, returned, _ = providers_api.request("OPTIONS", path, headers=headers)
    assert status == 204 and returned["Access-Control-Allow-Origin"] == headers["Origin"]
    status, _, _ = providers_api.request("OPTIONS", path, headers={**headers, "Origin": "https://evil.example"})
    assert status == 403
