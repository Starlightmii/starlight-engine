"""Exercise local permission controls without touching the production server."""
import copy
from email.message import Message
import http.client
from http.server import ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

from desktop import access, terminal

_MISSING = object()


@pytest.fixture
def api(monkeypatch, tmp_path):
    for key in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    source = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("_permission_http_test_main", source)
    engine = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, engine)
    spec.loader.exec_module(engine)
    monkeypatch.setattr(engine, "CONFIG", copy.deepcopy(engine.CONFIG))
    monkeypatch.setattr(engine, "PIPELINE", SimpleNamespace(
        running=True, last_wake_persona="moonlight", listen_all=False,
        vad_gate=SimpleNamespace(_backend_name="synthetic"),
        heartbeat=SimpleNamespace(enabled=False), verifier=SimpleNamespace(enabled=False)))
    monkeypatch.setattr(engine, "_asr_config_block", lambda: {})
    monkeypatch.setattr(engine, "_llm_config_block", lambda: {})
    monkeypatch.setattr(engine, "_get_llm_mode_safe", lambda: "local")
    monkeypatch.setattr(engine, "_asr_live_on", lambda: False)
    monkeypatch.setattr(engine, "_asr_stream_flags", lambda: {"vad_gate": True, "smart_endpoint": False})
    from brain import activity, provider, self_control
    from desktop import observer
    import voice_loop
    monkeypatch.setattr(activity, "snapshot", lambda: {"active": [], "recent": []})
    monkeypatch.setattr(provider, "status", lambda **kwargs: {})
    monkeypatch.setattr(self_control, "snapshot", lambda: {"sleeping": False})
    monkeypatch.setattr(observer, "snapshot", lambda: {})
    monkeypatch.setattr(voice_loop, "FAST_REPLY_ENABLED", voice_loop.FAST_REPLY_ENABLED)
    access.set_mode("ask")

    server = ThreadingHTTPServer(("127.0.0.1", 0), engine.DebugHandler)
    worker = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": .01}, daemon=True)
    worker.start()

    def request(method, path, *, body=_MISSING, raw=None, headers=None):
        headers = dict(headers or {})
        if body is not _MISSING:
            raw = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            connection.request(method, path, body=raw, headers=headers)
            response = connection.getresponse()
            payload = response.read()
            return response.status, dict(response.headers), json.loads(payload) if payload else None
        finally:
            connection.close()

    def token():
        status, _, payload = request("GET", "/permissions")
        assert status == 200
        return payload["control_token"]

    yield SimpleNamespace(request=request, token=token, engine=engine,
                          port=server.server_port, tmp_path=tmp_path)
    server.shutdown()
    server.server_close()
    worker.join(timeout=2)


def test_permissions_stable_token_local_cli_and_no_cache(api):
    status, headers, data = api.request("GET", "/permissions")
    assert status == 200 and data["mode"] == "ask" and data["approval_required"]
    assert len(data["control_token"]) >= 32
    assert api.token() == data["control_token"]
    assert headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in headers


@pytest.mark.parametrize("origin", [
    "http://evil.example", "null", "file:///", "http://localhost.evil",
    "http://user@localhost", "http://@localhost", "http://localhost/",
    "http://localhost#fragment", "http://localhost:99999",
])
def test_external_or_malformed_origin_cannot_obtain_control_token(api, origin):
    status, headers, data = api.request("GET", "/permissions", headers={"Origin": origin})
    assert status == 403 and "control_token" not in data
    assert headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in headers


@pytest.mark.parametrize("host", [
    "evil.example", "localhost.evil:8760", "127.0.0.1.evil",
    "user@localhost", "@localhost", "localhost/path", "localhost:99999",
])
def test_dns_rebinding_and_malformed_hosts_rejected(api, host):
    status, headers, data = api.request("GET", "/permissions", headers={"Host": host})
    assert status == 403 and "control_token" not in data
    assert headers.get("Access-Control-Allow-Origin") != "*"


@pytest.mark.parametrize("origin", [
    "http://localhost:3000", "https://127.0.0.1:8443", "http://[::1]:3000",
])
def test_loopback_browser_origins_are_reflected(api, origin):
    status, headers, data = api.request("GET", "/permissions", headers={"Origin": origin})
    assert status == 200 and data["control_token"]
    assert headers["Access-Control-Allow-Origin"] == origin
    assert headers["Vary"] == "Origin"


def test_non_loopback_peer_and_duplicate_host_are_rejected(api):
    handler = api.engine.DebugHandler.__new__(api.engine.DebugHandler)
    handler.headers = Message()
    handler.headers["Host"] = "127.0.0.1:8760"
    handler.client_address = ("192.0.2.2", 1234)
    replies = []
    handler._send_json = lambda code, data: replies.append((code, data))
    assert handler._allow_control(require_token=False) is False
    assert replies[-1][0] == 403
    handler.client_address = ("127.0.0.1", 1234)
    handler.headers["Host"] = "localhost:8760"
    assert handler._allow_control(require_token=False) is False


def test_approval_listing_requires_nonce_and_returns_exact_displayed_item(api):
    item = terminal.propose("printf 'synthetic approval'", shell_review=True, cwd=api.tmp_path)
    for headers in ({}, {"X-Starlight-Control": "wrong"}):
        status, _, data = api.request("GET", "/approvals", headers=headers)
        assert status == 403 and "pending" not in data
    status, headers, data = api.request("GET", "/approvals",
        headers={"X-Starlight-Control": api.token()})
    assert status == 200 and data == {"pending": [item]}
    assert headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("approve", [True, False])
def test_exact_item_decision_is_consumed_once_and_returns_recorded_receipt(api, monkeypatch, approve):
    calls = []
    def run(argv, cwd):
        calls.append((argv, cwd))
        return {"status": "completed", "returncode": 0}
    monkeypatch.setattr(terminal, "run_host", run)
    item = terminal.propose("printf 'synthetic approval'", shell_review=True, cwd=api.tmp_path)
    headers = {"X-Starlight-Control": api.token()}
    status, _, data = api.request("POST", "/approvals/decision",
                                 body={"item": item, "approve": approve}, headers=headers)
    assert status == 200 and data["ok"]
    assert data["receipt"]["status"] == ("completed" if approve else "cancelled")
    assert len(calls) == int(approve)
    assert terminal.pending() == []
    status, _, _ = api.request("POST", "/approvals/decision",
                              body={"item": item, "approve": approve}, headers=headers)
    assert status == 409 and len(calls) == int(approve)


def test_changed_displayed_item_never_executes(api, monkeypatch):
    monkeypatch.setattr(terminal, "run_host", lambda *a: pytest.fail("unexpected execution"))
    original = terminal.propose("printf 'original'", shell_review=True, cwd=api.tmp_path)
    altered = dict(original, command="printf 'changed'")
    status, _, data = api.request("POST", "/approvals/decision",
        body={"item": altered, "approve": True}, headers={"X-Starlight-Control": api.token()})
    assert status == 409 and data["ok"] is False
    assert terminal.pending() == [original]


@pytest.mark.parametrize("body", [
    None, [], {"item": {}, "approve": True},
    {"item": {"id": "abc"}, "approve": "false"},
    {"item": {"id": "abc"}, "approve": 1},
    {"item": {"id": "abc"}, "approve": True, "extra": True},
])
def test_invalid_decision_shapes_never_reach_executor(api, monkeypatch, body):
    monkeypatch.setattr(terminal, "decide", lambda *a: pytest.fail("unexpected decision"))
    status, _, _ = api.request("POST", "/approvals/decision", body=body,
        headers={"X-Starlight-Control": api.token()})
    assert status == 400


@pytest.mark.parametrize("raw", [
    b"{", b'{"approve":true,"approve":false,"item":{}}',
    b'{"item":{},"approve":NaN}', b'{"item":{},"approve":Infinity}',
])
def test_invalid_json_is_rejected_before_decision(api, monkeypatch, raw):
    monkeypatch.setattr(terminal, "decide", lambda *a: pytest.fail("unexpected decision"))
    status, headers, _ = api.request("POST", "/approvals/decision", raw=raw,
        headers={"X-Starlight-Control": api.token(), "Content-Type": "application/json"})
    assert status == 400 and headers["Cache-Control"] == "no-store"


def test_wrong_content_type_and_oversize_payload_are_rejected(api, monkeypatch):
    monkeypatch.setattr(terminal, "decide", lambda *a: pytest.fail("unexpected decision"))
    token = api.token()
    status, _, _ = api.request("POST", "/approvals/decision", raw=b"{}",
        headers={"X-Starlight-Control": token, "Content-Type": "text/plain"})
    assert status == 415
    for length in ("65537", "999999999999999999999999"):
        status, _, _ = api.request("POST", "/approvals/decision", raw=b"{}",
            headers={"X-Starlight-Control": token, "Content-Type": "application/json",
                     "Content-Length": length})
        assert status == 413


def test_config_access_change_requires_nonce_and_validates_before_other_mutation(api):
    before = api.engine.CONFIG.get("fast_reply")
    for headers in ({}, {"X-Starlight-Control": "expired"}):
        status, _, _ = api.request("POST", "/config",
            body={"execution_access": "system", "fast_reply": not before}, headers=headers)
        assert status == 403 and access.mode() == "ask"
        assert api.engine.CONFIG.get("fast_reply") == before
    headers = {"X-Starlight-Control": api.token()}
    for value in ("full", True, None, {}, ["system"]):
        status, _, _ = api.request("POST", "/config",
            body={"execution_access": value, "fast_reply": not before}, headers=headers)
        assert status == 400 and access.mode() == "ask"
        assert api.engine.CONFIG.get("fast_reply") == before


def test_config_access_round_trip_and_activity_status_have_no_token(api):
    origin = "http://localhost:3000"
    headers = {"X-Starlight-Control": api.token(), "Origin": origin}
    status, response_headers, data = api.request("POST", "/config",
        body={"execution_access": "system"}, headers=headers)
    assert status == 200 and data["changed"]["execution_access"] == "system"
    assert response_headers["Access-Control-Allow-Origin"] == origin
    assert response_headers["Cache-Control"] == "no-store"
    status, _, config = api.request("GET", "/config")
    assert status == 200 and config["execution_access"] == "system"
    assert "control_token" not in config
    status, _, activity = api.request("GET", "/activity")
    assert status == 200 and activity["permissions"]["full_system"] is True
    assert activity["permissions"]["pending_count"] == 0
    assert "control_token" not in activity["permissions"]
    status, _, data = api.request("POST", "/config",
        body={"execution_access": "ask"}, headers=headers)
    assert status == 200 and data["changed"]["execution_access"] == "ask"
    assert access.mode() == "ask"


def test_ordinary_config_change_requires_control_nonce(api):
    status, _, data = api.request("POST", "/config", body={"fast_reply": False})
    assert status == 403
    status, _, data = api.request("POST", "/config", body={"fast_reply": False},
                                  headers={"X-Starlight-Control": api.token()})
    assert status == 200 and data["changed"]["fast_reply"] is False
    assert data["ok"] and data["persisted"]
    assert access.mode() == "ask"


def test_external_origin_cannot_change_access_with_a_valid_token(api):
    status, _, _ = api.request("POST", "/config", body={"execution_access": "system"},
        headers={"X-Starlight-Control": api.token(), "Origin": "https://evil.example"})
    assert status == 403 and access.mode() == "ask"


def test_control_preflight_only_allows_local_origin_and_known_headers(api):
    headers = {"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST",
               "Access-Control-Request-Headers": "Content-Type, X-Starlight-Control"}
    status, response_headers, _ = api.request("OPTIONS", "/approvals/decision", headers=headers)
    assert status == 204
    assert response_headers["Access-Control-Allow-Origin"] == headers["Origin"]
    assert response_headers["Cache-Control"] == "no-store"
    assert "X-Starlight-Control" in response_headers["Access-Control-Allow-Headers"]
    for override in ({"Origin": "https://evil.example"},
                     {"Access-Control-Request-Headers": "X-Unknown"},
                     {"Access-Control-Request-Method": "DELETE"}):
        status, _, _ = api.request("OPTIONS", "/approvals/decision",
                                   headers={**headers, **override})
        assert status == 403


def test_power_loopback_nonce_lock_and_manual_recovery(api, monkeypatch):
    import wake_lock
    import power_modes
    gate = wake_lock.controller()
    def offline(*a):
        raise ImportError()
    monkeypatch.setattr(gate, "factory", offline)
    monkeypatch.setattr(power_modes, "status", lambda: {"ok": True, "mode": "balanced"})
    token={"X-Starlight-Control": api.token()}
    status, headers, data = api.request("GET", "/power/status")
    assert status == 200 and data["mode"] == "balanced" and headers["Cache-Control"] == "no-store"
    assert not data["wake_lock"]["locked"]
    assert api.request("GET", "/power/status", headers={"Origin":"https://example.invalid"})[0] == 403
    for route, body in (("lock",{"phrase":"north star"}), ("unlock",{}), ("mode",{"mode":"boost"})):
        assert api.request("POST", "/power/"+route, body=body)[0] == 403
        assert api.request("POST", "/power/"+route, body=body,
                           headers={**token,"Origin":"https://example.invalid"})[0] == 403
    assert api.request("POST", "/power/lock", body={"phrase":""}, headers=token)[0] == 400
    result = api.request("POST","/power/lock",body={"phrase":"north star"},headers=token)
    assert result[0] == 200 and result[-1]["locked"]
    assert "north star" not in json.dumps(result)
    assert api.request("POST", "/power/mode", body={"mode":"boost"}, headers=token)[0] == 423
    assert api.request("POST", "/chat", body={"text":"north star"})[0] == 423
    assert api.request("POST", "/wake/test", body={})[0] == 423
    for route in ("/canvas/window", "/canvas/render", "/canvas/history/open", "/mic", "/mic/record"):
        assert api.request("POST", route, body={}, headers=token)[0] == 423
    for action in ("acquire", "renew"):
        assert api.request("POST", "/stt/session", body={"action": action, "owner": "tui4:stt"})[0] == 423
    assert api.request("POST", "/stt/session", body={"action": "release", "owner": "tui4:stt"})[0] == 409
    assert "north star" not in json.dumps(api.request("GET", "/power/status"))
    assert api.request("POST", "/power/unlock", body={"restore":"false"}, headers=token)[0] == 400
    status, _, data = api.request("POST", "/power/unlock", body={}, headers=token)
    assert status == 200 and data["changed"] and not data["locked"]
    assert api.request("POST","/power/unlock",body={},headers=token)[2]["changed"] is False


def test_power_action_receipts_are_not_optimistic(api, monkeypatch):
    import power_modes
    from desktop import os_control
    called=[]
    def partial(component, value):
        called.append((component,value))
        return {"ok":False,"mode":"partial","errors":["stop failed"]}
    monkeypatch.setattr(power_modes,"set_component",partial)
    monkeypatch.setattr(os_control, "play_sound", lambda *a: pytest.fail("no success earcon"))
    token={"X-Starlight-Control":api.token()}
    for payload in ({"mode":"abc"}, {"mode":"boost","junk":True}, {"component":"stt","enabled":0}):
        assert api.request("POST", "/power/mode", body=payload, headers=token)[0] == 400
    status, _, data=api.request("POST","/power/mode",body={"component":"stt","enabled":False},headers=token)
    assert status == 503 and not data["ok"] and "stop failed" in data["message"]
    assert called == [("stt",False)]
