"""Composer send confirmation: a lost POST is reconciled, never blindly restored."""
import pytest

from . import composer as C
from . import engine as E


@pytest.mark.parametrize("accepted,resolved,expected", [
    (True, None, (True, "")),
    (False, {"request_state": "finished"}, (True, "finished")),
    (False, {"request_state": "finished_metadata"}, (True, "finished_metadata")),
    (False, {"request_state": "running"}, (True, "running")),
    (False, {"request_state": "unknown"}, (False, "unknown")),
    (False, {"request_state": "unavailable"}, (False, "unavailable")),
    (False, None, (False, "")),
    (False, "not a dict", (False, "")),
])
def test_resolve_send_only_accepts_proven_receipts(accepted, resolved, expected):
    assert C.resolve_send(accepted, resolved) == expected


def test_chat_result_fetches_one_fresh_token_and_never_resends(monkeypatch):
    client = E.EngineClient("http://127.0.0.1:8771")
    seen = {}
    calls = {"permissions": 0}

    def get_json(path, *, timeout=5.0, base_url=None):
        calls["permissions"] += 1
        seen["permissions_base"] = base_url
        seen["permissions_timeout"] = timeout
        return {"control_token": "nonce-1", "mode": "system"}

    def fetch(url, path, req, coalesce, timeout=None):
        seen["url"] = url
        seen["path"] = path
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        seen["coalesce"] = coalesce
        seen["lookup_timeout"] = timeout
        return {"request_id": "a" * 32, "request_state": "finished",
                "reply": "Done."}

    monkeypatch.setattr(E.runtime_control, "get_json", get_json)
    monkeypatch.setattr(E, "_fetch", fetch)
    result = client.chat_result("a" * 32)
    assert result["request_state"] == "finished"
    assert calls["permissions"] == 1
    assert seen["permissions_base"] == "http://127.0.0.1:8771"
    assert seen["url"] == "http://127.0.0.1:8771/chat/result?id=" + "a" * 32
    assert seen["path"] == "/chat/result?id=" + "a" * 32
    assert seen["headers"]["x-starlight-control"] == "nonce-1"
    assert seen["coalesce"] is False
    assert seen["lookup_timeout"] == E.LOOKUP_TIMEOUT


def test_chat_result_rejects_a_non_receipt_id(monkeypatch):
    client = E.EngineClient()
    monkeypatch.setattr(E.runtime_control, "get_json",
                        lambda *a, **k: {"control_token": "x"})
    with pytest.raises(ValueError):
        client.chat_result("not-an-id")
    with pytest.raises(ValueError):
        client.chat_result("A" * 32)


def test_chat_result_reports_missing_control_token(monkeypatch):
    client = E.EngineClient()
    monkeypatch.setattr(E.runtime_control, "get_json", lambda *a, **k: {})
    with pytest.raises(E.EngineOffline, match="control token"):
        client.chat_result("b" * 32)


def test_chat_admission_gets_more_headroom_than_a_poll(monkeypatch):
    client = E.EngineClient()
    seen = {}

    def post(path, body, base=None, *, request_id=None, timeout=None):
        seen["timeout"] = timeout
        seen["body"] = body
        return {"ok": True, "accepted": True}

    monkeypatch.setattr(E, "_timeout", lambda url: 1.0)
    monkeypatch.setattr(E, "_post", post)
    result = client.chat("hello", persona="moonlight", speak=False, wait=False)
    assert result["request_id"] and len(result["request_id"]) == 32
    assert seen["timeout"] == E.POST_CHAT_TIMEOUT
    assert seen["timeout"] > 1.0
