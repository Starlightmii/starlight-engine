"""Action endpoints admit local UI/CLI requests, not external websites."""
import sys
from types import SimpleNamespace

import pytest

from test_permissions_http import api


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"},
    {"Origin": "null"},
    {"Host": "evil.example"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_external_chat_never_reaches_agent(api, monkeypatch, headers):
    import voice_loop
    monkeypatch.setattr(voice_loop, "VoiceLoop", lambda: pytest.fail("unexpected agent turn"))
    # text/plain is a browser-simple request and must not bypass the guard.
    status, response_headers, _ = api.request("POST", "/chat",
        raw=b'{"text":"do something","speak":false}',
        headers={**headers, "Content-Type": "text/plain"})
    assert status == 403
    assert response_headers.get("Access-Control-Allow-Origin") != "*"


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://localhost:3000"}])
def test_local_chat_does_not_require_control_nonce(api, monkeypatch, headers):
    import voice_loop
    calls = []
    def command(*args, **kwargs):
        calls.append(kwargs["pre_transcript"])
        return {"persona": "moonlight", "response": "Synthetic reply", "total_latency": 0}
    monkeypatch.setattr(voice_loop, "VoiceLoop",
                        lambda: SimpleNamespace(process_command=command))
    status, response_headers, data = api.request("POST", "/chat",
        body={"text": "local request", "speak": False, "wait": True}, headers=headers)
    assert status == 200 and data["response"] == "Synthetic reply"
    assert calls == ["local request"]
    assert response_headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"},
    {"Origin": "null"},
    {"Host": "evil.example"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_external_tools_query_never_executes(api, monkeypatch, headers):
    monkeypatch.setitem(sys.modules, "tool_engine", SimpleNamespace(
        list_tools=lambda: [], run_tool=lambda *a: pytest.fail("unexpected tool execution")))
    status, response_headers, _ = api.request("GET", "/tools?q=synthetic", headers=headers)
    assert status == 403
    assert response_headers.get("Access-Control-Allow-Origin") != "*"


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://localhost:3000"}])
def test_local_tools_query_runs_without_nonce(api, monkeypatch, headers):
    calls = []
    def run(text):
        calls.append(text)
        return "Synthetic tool reply"
    monkeypatch.setitem(sys.modules, "tool_engine", SimpleNamespace(
        list_tools=lambda: [], run_tool=run))
    status, _, data = api.request("GET", "/tools?q=synthetic", headers=headers)
    assert status == 200 and data["handled"] is True
    assert calls == ["synthetic"]


def test_tools_listing_stays_read_only_without_control_gate(api, monkeypatch):
    monkeypatch.setitem(sys.modules, "tool_engine", SimpleNamespace(
        list_tools=lambda: ["synthetic"], run_tool=lambda *a: pytest.fail("unexpected execution")))
    status, _, data = api.request("GET", "/tools", headers={"Origin": "https://example.com"})
    assert status == 200 and data == {"tools": ["synthetic"]}


def test_local_chat_preflight_needs_no_nonce(api):
    status, headers, _ = api.request("OPTIONS", "/chat", headers={
        "Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "Content-Type",
    })
    assert status == 204 and headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
