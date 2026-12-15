"""A streaming-control operation belongs to one selected TTS endpoint."""
import sys
from types import SimpleNamespace

import pytest
import tts_runtime as T


@pytest.fixture
def loop(monkeypatch):
    module = SimpleNamespace(TTS_ENGINE="gsv_lite", TTS_STREAM_ENABLED=False)
    monkeypatch.setitem(sys.modules, "voice_loop", module)
    monkeypatch.setattr(T, "_OBSERVED", {})
    return module


def test_startup_observation_is_cached_under_the_queried_endpoint(loop, monkeypatch):
    chosen = iter(["http://fixture-a.invalid", "http://fixture-b.invalid"])
    monkeypatch.setattr(T, "base_url", lambda: next(chosen))
    calls = []
    def request(base, payload=None):
        calls.append(base)
        return {"engine": "gpt_sovits", "streaming_mode": base.endswith("b.invalid")}
    monkeypatch.setattr(T, "_request", request)
    assert T.sync_streaming() is False
    assert calls == ["http://fixture-a.invalid"]
    assert T._OBSERVED["http://fixture-a.invalid"]["streaming_mode"] is False
    assert "http://fixture-b.invalid" not in T._OBSERVED
    assert loop.TTS_STREAM_ENABLED is False


def test_preference_apply_stays_with_initial_endpoint_when_selection_changes(loop, monkeypatch):
    a, b = "http://fixture-a.invalid", "http://fixture-b.invalid"
    selected = {"base": a}
    states = {a: False, b: False}
    calls = []
    monkeypatch.setattr(T, "base_url", lambda: selected["base"])
    def request(base, payload=None):
        calls.append((base, payload))
        if payload is not None:
            states[base] = payload["streaming_mode"]
            return {"ok": True}
        # A settings edit happens while the initial backend response arrives.
        selected["base"] = b
        return {"engine": "gpt_sovits", "streaming_mode": states[base]}
    monkeypatch.setattr(T, "_request", request)
    assert T.sync_streaming(True) is True
    assert states[a] is True, "saved preference was not applied to the observed endpoint"
    assert states[b] is False, "selection change redirected an in-flight control"
    assert all(base == a for base, _ in calls)
    assert len([payload for _, payload in calls if payload is not None]) == 1
    assert T._OBSERVED[a]["streaming_mode"] is True
