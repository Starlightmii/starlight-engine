"""Requested gateway aliases and actual response metadata must remain distinct."""
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
import threading

import pytest
from brain import provider, provider_settings


@pytest.fixture
def observed(monkeypatch):
    rows = deque(maxlen=20)
    monkeypatch.setattr(provider_settings, "_OBSERVATIONS", rows)
    monkeypatch.setattr(provider.inference_priority, "provider_admission", lambda name: nullcontext())
    return rows


def chosen(name="gateway-alias"):
    return provider.Provider("cloud", "http://127.0.0.1:9999/v1", name, "synthetic-private-key")


def test_reported_model_is_separate_from_requested_route(observed):
    p = chosen()
    choice = {"message": {"content": "ready"}}
    def operation():
        p.verify_response_model({"model": "upstream-model"})
        return choice
    assert p._run_observed(operation) is choice
    row = observed[-1]
    assert row["model"] == row["requested_model"] == "gateway-alias"
    assert row["reported_model"] == "upstream-model" and row["ok"]
    assert p.key not in json.dumps(row)


def test_async_stream_observation_reaches_the_sync_caller(observed):
    p = chosen()
    async def receive():
        p.verify_response_model({"model": "streamed-upstream"})
        return {"message": {"content": "ready"}}
    p._run_observed(lambda: asyncio.run(receive()))
    assert observed[-1]["reported_model"] == "streamed-upstream"


def test_missing_model_does_not_inherit_a_previous_response(observed):
    p = chosen()
    p._run_observed(lambda: p.verify_response_model({"model": "first"}))
    p._run_observed(lambda: None)
    assert observed[-1]["reported_model"] is None


@pytest.mark.parametrize("invalid", [123, "", "x" * 201, "model\nsecret", "synthetic-private-key"])
def test_invalid_or_secret_model_metadata_is_not_exposed(observed, invalid):
    p = chosen()
    p._run_observed(lambda: p.verify_response_model({"model": invalid}))
    assert observed[-1]["reported_model"] is None
    assert p.key not in json.dumps(list(observed))


def test_parallel_requests_cannot_exchange_model_metadata(observed):
    ready = threading.Barrier(2)
    def request(name):
        p = chosen(name)
        def operation():
            p.verify_response_model({"model": "actual-" + name})
            ready.wait(timeout=2)
        p._run_observed(operation)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(request, ("one", "two")))
    assert {r["model"]: r["reported_model"] for r in observed} == {
        "one": "actual-one", "two": "actual-two"}


def test_failed_request_preserves_failure_without_leaking_body(observed):
    p = chosen()
    def fail():
        raise provider.ProviderError("Provider HTTP 401 synthetic-private-key")
    with pytest.raises(provider.ProviderError):
        p._run_observed(fail)
    row = observed[-1]
    assert row["ok"] is False and row["error"]["code"] == "authentication_failed"
    assert p.key not in json.dumps(row)
