"""Tests for the TUI-editable ASR endpoint registry (live_asr).

Run:  python -m pytest engines/voice/tests/test_asr_config.py -v
"""
import os
import sys

import pytest

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

import live_asr  # noqa: E402
from live_asr import (get_asr_config, make_live_asr_stream,  # noqa: E402
                      normalize_asr_url, set_asr_config)

ENV_KEYS = ("ASR_BACKEND", "ASR_SERVICE_HTTP_URL", "ASR_SERVICE_WS_URL",
            "ASR_LEGACY_WS_URL")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for k in ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(live_asr, "STATE_FILE", str(tmp_path / "asr.json"))
    saved = dict(live_asr._runtime)
    live_asr._runtime.clear()
    yield
    live_asr._runtime.clear()
    live_asr._runtime.update(saved)


def test_defaults_point_at_service():
    cfg = get_asr_config()
    assert cfg["backend"] == "service"
    assert cfg["service_http"] == "http://127.0.0.1:8780"
    assert cfg["effective_ws"] == "ws://127.0.0.1:8780/v1/asr/stream"
    assert cfg["effective_http"] == "http://127.0.0.1:8780"


def test_env_override_beats_defaults(monkeypatch):
    monkeypatch.setenv("ASR_BACKEND", "legacy")
    monkeypatch.setenv("ASR_LEGACY_WS_URL", "ws://127.0.0.1:9999/ws")
    cfg = get_asr_config()
    assert cfg["backend"] == "legacy"
    assert cfg["effective_ws"] == "ws://127.0.0.1:9999/ws"
    assert cfg["effective_http"] is None


def test_set_persists_and_reloads(tmp_path):
    set_asr_config(backend="legacy", legacy_ws="ws://10.0.0.5:9000/ws")
    live_asr._runtime.clear()
    cfg = get_asr_config()
    assert cfg["backend"] == "legacy"
    assert cfg["legacy_ws"] == "ws://10.0.0.5:9000/ws"
    assert cfg["effective_ws"] == "ws://10.0.0.5:9000/ws"


def test_runtime_edit_beats_env(monkeypatch):
    monkeypatch.setenv("ASR_BACKEND", "legacy")
    set_asr_config(backend="service")
    assert get_asr_config()["backend"] == "service"


def test_validation_rejects_bad_values():
    with pytest.raises(ValueError):
        set_asr_config(backend="cloud")
    with pytest.raises(ValueError):
        set_asr_config(service_http="127.0.0.1:8780")
    with pytest.raises(ValueError):
        set_asr_config(legacy_ws="http://127.0.0.1:8765/ws")


def test_set_only_touches_given_fields():
    before = get_asr_config()
    set_asr_config(backend="legacy")
    cfg = get_asr_config()
    assert cfg["backend"] == "legacy"
    assert cfg["service_http"] == before["service_http"]
    assert cfg["service_ws"] == before["service_ws"]


def test_normalize_service_http_derives_ws():
    fields = normalize_asr_url("service", "http://127.0.0.1:8790/")
    assert fields == {"service_http": "http://127.0.0.1:8790",
                      "service_ws": "ws://127.0.0.1:8790/v1/asr/stream"}


def test_normalize_service_ws_derives_http():
    fields = normalize_asr_url("service", "ws://gpu-box:8780/v1/asr/stream")
    assert fields == {"service_ws": "ws://gpu-box:8780/v1/asr/stream",
                      "service_http": "http://gpu-box:8780"}


def test_normalize_legacy_variants():
    assert normalize_asr_url("legacy", "ws://127.0.0.1:8765") == {
        "legacy_ws": "ws://127.0.0.1:8765/ws"}
    assert normalize_asr_url("legacy", "http://127.0.0.1:8765/anything") == {
        "legacy_ws": "ws://127.0.0.1:8765/ws"}


def test_normalize_rejects_garbage():
    with pytest.raises(ValueError):
        normalize_asr_url("service", "not a url")
    with pytest.raises(ValueError):
        normalize_asr_url("legacy", "ftp://x")


def test_make_live_asr_stream_follows_config():
    import service_asr
    stream = make_live_asr_stream()
    assert isinstance(stream, service_asr.ServiceASRStream)
    set_asr_config(backend="legacy")
    stream = make_live_asr_stream()
    assert isinstance(stream, live_asr.LiveASRStream)
