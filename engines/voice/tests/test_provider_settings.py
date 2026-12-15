"""Provider settings persistence and native checks, isolated from owner state."""
from collections import deque
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

import llm_endpoints
import realtime_voice
from brain import activity, provider, provider_settings as settings


def native_choice(name="starlight_connection_test", arguments=None):
    return {"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "synthetic-call", "type": "function", "function": {
            "name": name, "arguments": json.dumps({"word": "ready"} if arguments is None else arguments)}}]}}


@pytest.fixture
def provider_state(monkeypatch, tmp_path):
    paths = SimpleNamespace(endpoints=tmp_path / "state/endpoints.json", mode=tmp_path / "state/mode",
                            keys=tmp_path / "config/keys.json", tests=tmp_path / "state/provider-tests.json")
    monkeypatch.setattr(llm_endpoints, "STATE_FILE", str(paths.endpoints))
    monkeypatch.setattr(llm_endpoints, "_runtime", {})
    monkeypatch.setattr(realtime_voice, "MODE_FILE", str(paths.mode))
    monkeypatch.setattr(provider, "_key_path", lambda: paths.keys)
    monkeypatch.setattr(settings, "_test_path", lambda: paths.tests)
    monkeypatch.setattr(settings, "_BUSY", {})
    monkeypatch.setattr(settings, "_OBSERVATIONS", deque(maxlen=20))
    for name in llm_endpoints._ENV_KEYS.values():
        monkeypatch.delenv(name, raising=False)
    state = SimpleNamespace(paths=paths, requests=[], behavior=None, local_model="fixture-local-loaded",
                            real_configured=provider.configured)
    llm_endpoints.set_llm_config(router_url="https://cloud.fixture.invalid/v1", cloud_model="fixture-cloud-a",
                                local_url="http://127.0.0.1:19001/v1", local_model="auto")
    realtime_voice.set_mode("local")
    provider._save_key("https://cloud.fixture.invalid/v1", "fixture-private-key-A")
    monkeypatch.setattr(activity, "snapshot", lambda: {"active": [], "recent": []})
    monkeypatch.setattr(provider, "local_status", lambda cfg=None: {
        "state": "ready", "model": state.local_model, "native_tools": True, "context": 8192})

    def status(*, cfg=None, mode=None):
        cfg = llm_endpoints.get_llm_config() if cfg is None else cfg
        mode = realtime_voice.get_mode() if mode is None else mode
        which = "local" if mode == "local" else "cloud"
        return {"mode": mode, "provider": which, "model": state.local_model if which == "local" else cfg["cloud_model"],
                "valid": True, "workspace": "host", "execution_access": "system"}

    state.status = status
    monkeypatch.setattr(provider, "status", status)

    class FakeProvider:
        def __init__(self, which, base, model):
            self.name, self.base, self.model = which, base, model

        def request(self, *args, **kwargs):
            state.requests.append({"provider": self.name, "base": self.base, "model": self.model,
                                   "args": args, "kwargs": kwargs})
            if state.behavior:
                return state.behavior(self, *args, **kwargs)
            return native_choice()

    def configured(mode, *, cfg=None, key=None):
        cfg = llm_endpoints.get_llm_config() if cfg is None else cfg
        which = "local" if mode == "local" else "cloud"
        return FakeProvider(which, cfg["local_url" if which == "local" else "router_url"],
                            state.local_model if which == "local" else cfg["cloud_model"])

    state.configured = configured
    monkeypatch.setattr(provider, "configured", configured)
    return state


def file_snapshot(state):
    return {name: (path.read_bytes(), path.stat().st_mode & 0o777) if path.exists() else None
            for name, path in vars(state.paths).items()}


def test_mode_only_change_preserves_endpoints_model_and_key(provider_state):
    before = file_snapshot(provider_state)
    result = settings.configure({"provider": "cloud", "mode": "cloud"})
    assert result["ok"] and result["changed"] == ["mode"]
    assert realtime_voice.get_mode() == "omni"
    after = file_snapshot(provider_state)
    assert all(after[name] == before[name] for name in ("keys", "endpoints", "tests"))
    assert not provider_state.requests


def test_blank_key_preserves_and_explicit_clear_removes_only_target(provider_state):
    other = "https://other.fixture.invalid/v1"
    provider._save_key(other, "other-fixture-key")
    before = provider_state.paths.keys.read_bytes()
    result = settings.configure({"provider": "cloud", "api_key": "   "})
    assert result["ok"] and result["changed"] == []
    assert provider_state.paths.keys.read_bytes() == before
    result = settings.configure({"provider": "cloud", "clear_key": True})
    assert result["settings"]["providers"]["cloud"]["key_configured"] is False
    assert provider._credential(other) == "other-fixture-key"
    assert provider._credential("https://cloud.fixture.invalid/v1") == ""


def test_private_store_and_snapshot_never_expose_key_or_fingerprint(provider_state):
    result = settings.test_connection({"provider": "cloud"})
    public = json.dumps(result)
    stored = json.loads(provider_state.paths.tests.read_text())
    assert "fixture-private-key-A" not in public
    assert stored["cloud"]["identity"] not in public
    assert "identity" not in result["settings"]["providers"]["cloud"]
    assert provider_state.paths.keys.stat().st_mode & 0o777 == 0o600
    assert provider_state.paths.tests.stat().st_mode & 0o777 == 0o600
    assert provider_state.paths.endpoints.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("body", [
    None, [], {}, {"provider": "unknown", "mode": "cloud"}, {"provider": "cloud"},
    {"provider": "cloud", "surprise": True}, {"provider": "cloud", "mode": None},
    {"provider": "cloud", "mode": "invalid"}, {"provider": "cloud", "model": False},
    {"provider": "cloud", "model": ""}, {"provider": "cloud", "model": "bad\nmodel"},
    {"provider": "cloud", "base_url": "http://external.invalid/v1"},
    {"provider": "cloud", "base_url": "https://user:pass@external.invalid/v1"},
    {"provider": "cloud", "base_url": []}, {"provider": "cloud", "api_key": 7},
    {"provider": "cloud", "api_key": "bad\nkey"}, {"provider": "cloud", "clear_key": 1},
    {"provider": "cloud", "api_key": "replacement", "clear_key": True},
])
def test_invalid_configuration_is_rejected_before_any_write(provider_state, body):
    before = file_snapshot(provider_state)
    memory = dict(llm_endpoints._runtime)
    with pytest.raises(ValueError):
        settings.configure(body)
    assert file_snapshot(provider_state) == before
    assert llm_endpoints._runtime == memory
    assert not provider_state.requests


def test_combined_save_failure_restores_files_permissions_and_runtime(provider_state, monkeypatch):
    before = file_snapshot(provider_state)
    memory = dict(llm_endpoints._runtime)
    original = realtime_voice.set_mode

    def failing_mode(value):
        original(value)
        raise OSError("synthetic save failure with fixture-private-key-A")

    monkeypatch.setattr(realtime_voice, "set_mode", failing_mode)
    with pytest.raises(settings.SettingsError) as caught:
        settings.configure({"provider": "cloud", "base_url": "https://new.fixture.invalid/v1",
                            "model": "new-model", "api_key": "fixture-new-key", "mode": "cloud"})
    assert caught.value.status == 500
    assert "restored" in str(caught.value)
    assert "fixture-private-key-A" not in str(caught.value)
    assert file_snapshot(provider_state) == before
    assert llm_endpoints._runtime == memory


def test_failed_first_configuration_removes_newly_created_files(provider_state, monkeypatch):
    for path in vars(provider_state.paths).values():
        path.unlink(missing_ok=True)
    llm_endpoints._runtime.clear()
    original = realtime_voice.set_mode

    def failing_mode(value):
        original(value)
        raise OSError("synthetic first save failure")

    monkeypatch.setattr(realtime_voice, "set_mode", failing_mode)
    with pytest.raises(settings.SettingsError):
        settings.configure({"provider": "cloud", "base_url": "https://first.fixture.invalid/v1",
                            "model": "first-model", "api_key": "first-fixture-key", "mode": "cloud"})
    assert all(not path.exists() for path in vars(provider_state.paths).values())
    assert llm_endpoints._runtime == {}


def test_saved_selection_beats_environment_and_stale_process_defaults(provider_state, monkeypatch):
    monkeypatch.setenv("LLM_ROUTER_URL", "https://env.fixture.invalid/v1")
    monkeypatch.setenv("MOONLIGHT_LLM_MODEL", "environment-model")
    settings.configure({"provider": "cloud", "base_url": "https://saved.fixture.invalid/v1", "model": "saved-model"})
    llm_endpoints._runtime.clear()  # a restarted process has no in-memory overrides
    assert llm_endpoints.get_llm_config()["router_url"] == "https://saved.fixture.invalid/v1"
    assert llm_endpoints.get_llm_config()["cloud_model"] == "saved-model"
    llm_endpoints._runtime.update(router_url="https://stale.fixture.invalid/v1", cloud_model="stale-model")
    assert llm_endpoints.get_llm_config()["cloud_model"] == "saved-model"


def test_one_registry_read_cannot_mix_two_atomic_file_versions(provider_state, monkeypatch):
    before = {k: llm_endpoints.get_llm_config()[k] for k in llm_endpoints.DEFAULTS}
    after = {**before, "router_url": "https://later.fixture.invalid/v1", "cloud_model": "later-model"}
    original = llm_endpoints._read_state_file
    changed = False

    def read_and_replace():
        nonlocal changed
        value = original()
        if not changed:
            changed = True
            temporary = provider_state.paths.endpoints.with_suffix(".next")
            temporary.write_text(json.dumps(after))
            os.replace(temporary, provider_state.paths.endpoints)
        return value

    monkeypatch.setattr(llm_endpoints, "_read_state_file", read_and_replace)
    got = llm_endpoints.get_llm_config()
    actual = {k: got[k] for k in llm_endpoints.DEFAULTS}
    assert actual in (before, after)


@pytest.mark.parametrize("change", [
    {"model": "different-model"}, {"base_url": "https://different.fixture.invalid/v1"},
    {"api_key": "different-fixture-key"}, {"clear_key": True},
])
def test_saved_test_is_invalidated_by_exact_endpoint_model_or_key(provider_state, change):
    assert settings.test_connection({"provider": "cloud"})["ok"]
    assert settings.view("cloud")["last_test"]["ok"]
    settings.configure({"provider": "cloud", **change})
    assert settings.view("cloud")["last_test"] is None


def test_mode_change_keeps_same_configuration_test(provider_state):
    checked = settings.test_connection({"provider": "cloud"})["test"]
    settings.configure({"provider": "cloud", "mode": "both"})
    assert settings.view("cloud")["last_test"] == checked


def test_explicit_check_uses_only_one_native_echo_and_never_selects_provider(provider_state):
    result = settings.test_connection({"provider": "cloud"})
    assert result["ok"] and result["test"]["reachable"] and result["test"]["native_tools"]
    assert result["test"]["tools_executed"] == 0
    assert realtime_voice.get_mode() == "local"
    assert len(provider_state.requests) == 1
    call = provider_state.requests[0]
    messages, schemas, reasoning, budget = call["args"]
    assert len(messages) == len(schemas) == 1
    assert schemas[0]["function"]["name"] == "starlight_connection_test"
    assert reasoning is False and budget == 160
    assert call["kwargs"]["require_tool"] is True
    assert call["kwargs"]["preferred_tool"] == "starlight_connection_test"
    assert call["kwargs"]["timeout"] == settings.TEST_TIMEOUT
    assert settings._BUSY == {}


@pytest.mark.parametrize("choice", [native_choice("terminal"), native_choice(arguments={"word": "wrong"}),
                                     native_choice(arguments={"word": "ready", "extra": True}),
                                     {"message": {"content": "ready"}},
                                     {"message": {"tool_calls": native_choice()["message"]["tool_calls"] * 2}}])
def test_wrong_or_missing_native_call_is_reachable_but_not_ready(provider_state, choice):
    provider_state.behavior = lambda *args, **kwargs: copy.deepcopy(choice)
    result = settings.test_connection({"provider": "cloud"})
    assert not result["ok"]
    assert result["test"]["reachable"] is True and result["test"]["native_tools"] is False
    assert result["test"]["tools_executed"] == 0
    assert result["test"]["error"]["code"] == "native_tool_test_failed"
    assert len(provider_state.requests) == 1


@pytest.mark.parametrize("error,code", [(provider.ProviderError("Provider HTTP 401 fixture-private-key-A"), "authentication_failed"),
                                        (provider.ProviderError("Provider HTTP 403 fixture-private-key-A"), "authentication_failed"),
                                        (provider.ProviderError("Provider HTTP 429 fixture-private-key-A"), "rate_limited"),
                                        (TimeoutError("fixture-private-key-A timeout"), "timeout"),
                                        (provider.ProviderError("priority busy fixture-private-key-A"), "busy")])
def test_check_errors_are_sanitized_persisted_and_not_retried(provider_state, error, code):
    def fail(*args, **kwargs):
        raise error
    provider_state.behavior = fail
    result = settings.test_connection({"provider": "cloud"})
    assert not result["ok"] and result["test"]["error"]["code"] == code
    assert "fixture-private-key-A" not in json.dumps(result)
    assert "fixture-private-key-A" not in provider_state.paths.tests.read_text()
    assert len(provider_state.requests) == 1 and settings._BUSY == {}


def test_busy_is_per_provider_and_rejects_duplicate_checks(provider_state):
    entered, release = threading.Event(), threading.Event()
    results, errors = [], []

    def behavior(selected, *args, **kwargs):
        if selected.name == "cloud":
            entered.set()
            assert release.wait(3)
        return native_choice()

    def run():
        try:
            results.append(settings.test_connection({"provider": "cloud"}))
        except Exception as exc:
            errors.append(exc)

    provider_state.behavior = behavior
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        assert entered.wait(2)
        assert settings.view("cloud")["state"] == "testing"
        with pytest.raises(settings.SettingsError) as caught:
            settings.test_connection({"provider": "cloud"})
        assert caught.value.status == 409
        assert settings.test_connection({"provider": "local"})["ok"]
        assert len(provider_state.requests) == 2
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive() and not errors
    assert results[0]["ok"] and settings._BUSY == {}


def test_provider_freeze_and_fingerprint_share_one_configuration_snapshot(provider_state, monkeypatch):
    entered, release, change_started, change_done = (threading.Event() for _ in range(4))
    results, errors = [], []

    captured = []

    def configuring(mode, *, cfg=None, key=None):
        captured.append({"cfg": copy.deepcopy(cfg), "key": key})
        entered.set()
        assert release.wait(3)
        return provider_state.configured(mode, cfg=cfg, key=key)

    def check():
        try:
            results.append(settings.test_connection({"provider": "cloud"}))
        except Exception as exc:
            errors.append(exc)

    def change():
        change_started.set()
        try:
            settings.configure({"provider": "cloud", "model": "changed-during-check", "api_key": "changed-fixture-key"})
            change_done.set()
        except Exception as exc:
            errors.append(exc)

    monkeypatch.setattr(provider, "configured", configuring)
    worker = threading.Thread(target=check, daemon=True)
    changer = threading.Thread(target=change, daemon=True)
    worker.start()
    try:
        assert entered.wait(2)
        changer.start()
        assert change_started.wait(1)
        assert change_done.wait(2), "provider discovery unnecessarily blocked a settings update"
    finally:
        release.set()
        worker.join(3)
        if changer.ident:
            changer.join(3)
    assert not errors and not worker.is_alive() and not changer.is_alive()
    assert change_done.is_set()
    assert results[0]["test"]["model"] == "fixture-cloud-a"
    assert captured[0]["cfg"]["cloud_model"] == "fixture-cloud-a"
    assert captured[0]["key"] == "fixture-private-key-A"
    assert settings.view("cloud")["last_test"] is None


@pytest.fixture
def protocol_server():
    state = {"requests": [], "status": 200, "delay": 0, "choice": native_choice()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append({"path": self.path, "body": body, "authorization": self.headers.get("Authorization")})
            if state["delay"]:
                time.sleep(state["delay"])
            value = {"model": body["model"], "choices": [state["choice"]]} if state["status"] == 200 else {"error": "fixture-private-key-A upstream raw body"}
            raw = json.dumps(value).encode()
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
    thread.start()
    state["base"] = f"http://127.0.0.1:{server.server_port}/v1"
    yield state
    server.shutdown()
    server.server_close()
    thread.join(2)


@pytest.mark.parametrize("kind", ["success", "authentication", "timeout"])
def test_actual_native_protocol_on_loopback_is_bounded_and_secret_safe(provider_state, protocol_server, monkeypatch, kind):
    settings.configure({"provider": "cloud", "base_url": protocol_server["base"], "api_key": "fixture-private-key-A"})
    monkeypatch.setattr(provider, "configured", provider_state.real_configured)
    if kind == "authentication":
        protocol_server["status"] = 401
    elif kind == "timeout":
        protocol_server["delay"] = .3
        monkeypatch.setattr(settings, "TEST_TIMEOUT", .1)
    result = settings.test_connection({"provider": "cloud"})
    assert result["ok"] is (kind == "success")
    if kind != "success":
        assert result["test"]["error"]["code"] == ("authentication_failed" if kind == "authentication" else "timeout")
    if kind == "timeout":
        assert result["test"]["elapsed_ms"] < 1500
    assert len(protocol_server["requests"]) == 1
    request = protocol_server["requests"][0]
    assert request["authorization"] == "Bearer fixture-private-key-A"
    assert request["path"] == "/v1/chat/completions"
    assert request["body"]["tool_choice"]["function"]["name"] == "starlight_connection_test"
    assert "fixture-private-key-A" not in json.dumps(result)
    assert settings._BUSY == {}
