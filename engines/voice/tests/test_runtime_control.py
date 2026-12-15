"""Local control transport and migrated callers; no production endpoint traffic."""
import ast
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runtime_control as C


class Response(io.BytesIO):
    def __init__(self, value):
        super().__init__(value if isinstance(value, bytes) else json.dumps(value).encode())


class FakeOpener:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []
    def open(self, req, timeout):
        self.calls.append(req)
        return self.handler(req)


def success(**changed):
    return {"status": "ok", "ok": True, "changed": changed, "persisted": True}


def test_every_write_fetches_a_fresh_nonce_and_posts_once(monkeypatch):
    tokens = []
    def handler(req):
        if req.get_method() == "GET":
            token = "fresh-nonce-" + str(len(tokens))
            tokens.append(token)
            return Response({"control_token": token})
        assert req.get_header("X-starlight-control") == tokens[-1]
        assert json.loads(req.data) == {"chat_speak": False}
        return Response(success(chat_speak=False))
    op = FakeOpener(handler)
    monkeypatch.setattr(C, "_opener", lambda: op)
    C.post_config({"chat_speak": False})
    C.post_config({"chat_speak": False})
    assert len(set(tokens)) == 2
    assert [r.get_method() for r in op.calls] == ["GET", "POST", "GET", "POST"]


@pytest.mark.parametrize("base", [
    "http://example.com", "http://127.0.0.1.evil.test",
    "http://user:secret@localhost", "http://localhost/?key=secret",
    "http://localhost/#fragment", "http://localhost/loop",
    "file:///tmp/control", "http://localhost:0", "http://localhost:99999",
    "http://127.0.0.1\n", "http://localhost bad",
])
def test_bad_authority_never_fetches_permissions(monkeypatch, base):
    monkeypatch.setattr(C, "_opener", lambda: pytest.fail("Unexpected request"))
    with pytest.raises(C.ControlError) as error:
        C.post_config({"chat_speak": False}, base_url=base)
    assert error.value.uncertain is False
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("token", [None, "", "bad token", "bad\nheader", "x" * 513])
def test_bad_nonce_never_posts(monkeypatch, token):
    op = FakeOpener(lambda req: Response({"control_token": token}))
    monkeypatch.setattr(C, "_opener", lambda: op)
    with pytest.raises(C.ControlError) as error:
        C.post_config({"voice_loop": True})
    assert not error.value.uncertain
    assert [r.get_method() for r in op.calls] == ["GET"]
    assert error.value.response is None


@pytest.mark.parametrize("failure", [
    urllib.error.URLError("timeout"),
    http.client.IncompleteRead(b"partial"),
    ValueError("invalid JSON"),
])
def test_lost_post_response_is_uncertain_and_not_replayed(monkeypatch, failure):
    def handler(req):
        if req.get_method() == "GET":
            return Response({"control_token": "nonce-never-log"})
        raise failure
    op = FakeOpener(handler)
    monkeypatch.setattr(C, "_opener", lambda: op)
    with pytest.raises(C.ControlError) as error:
        C.post_config({"voice_loop": True})
    assert error.value.uncertain is True
    assert "nonce-never-log" not in str(error.value)
    assert [r.get_method() for r in op.calls] == ["GET", "POST"]


def test_permission_failure_and_403_are_not_retried(monkeypatch):
    op = FakeOpener(lambda req: (_ for _ in ()).throw(urllib.error.URLError("offline")))
    monkeypatch.setattr(C, "_opener", lambda: op)
    with pytest.raises(C.ControlError) as error:
        C.post_config({"voice_loop": True})
    assert not error.value.uncertain and len(op.calls) == 1

    def handler(req):
        if req.get_method() == "GET":
            return Response({"control_token": "first-generation"})
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {},
                                     io.BytesIO(b'{"error":"stale control"}'))
    op = FakeOpener(handler)
    monkeypatch.setattr(C, "_opener", lambda: op)
    with pytest.raises(C.ControlError) as error:
        C.post_config({"voice_loop": True})
    assert error.value.status == 403 and not error.value.uncertain
    assert [r.get_method() for r in op.calls] == ["GET", "POST"]


@pytest.mark.parametrize("reply", [
    {"status": "ok", "changed": {}},
    {"status": "ok", "changed": {"chat_speak": False}, "persisted": False},
    {"status": "partial", "changed": {"chat_speak": False}},
    {"status": "ok", "changed": {"tts_stream_error": "not applied"}},
    b"<html>lost JSON</html>", b"x" * (C.MAX_BYTES + 20),
])
def test_http_200_is_not_itself_a_success_receipt(monkeypatch, reply):
    op = FakeOpener(lambda req: Response(
        {"control_token": "nonce"} if req.get_method() == "GET" else reply))
    monkeypatch.setattr(C, "_opener", lambda: op)
    with pytest.raises(C.ControlError):
        C.post_config({"chat_speak": False})
    assert [r.get_method() for r in op.calls] == ["GET", "POST"]


def test_status_read_is_one_get_and_no_model_request(monkeypatch):
    op = FakeOpener(lambda req: Response({"mode": "cloud", "key_configured": True}))
    monkeypatch.setattr(C, "_opener", lambda: op)
    assert C.get_json("/providers", base_url="http://127.0.0.1:43210")["mode"] == "cloud"
    assert [(r.get_method(), r.full_url) for r in op.calls] == [
        ("GET", "http://127.0.0.1:43210/providers")]


def test_redirect_is_not_followed_and_environment_proxy_is_disabled(monkeypatch):
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            seen.append(("GET", self.path))
            data = json.dumps({"control_token": "local-only-nonce"}).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(data)
        def do_POST(self):
            seen.append(("POST", self.path))
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(302)
            self.send_header("Location", "/must-not-reach")
            self.end_headers()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("HTTP_PROXY", "http://unreachable.invalid:9")
    monkeypatch.setenv("http_proxy", "http://unreachable.invalid:9")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    try:
        with pytest.raises(C.ControlError) as error:
            C.post_config({"chat_speak": False},
                          base_url=f"http://127.0.0.1:{server.server_port}")
        assert error.value.status == 302
        assert seen == [("GET", "/permissions"), ("POST", "/config")]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def isolated_function(relative, name):
    path = Path(__file__).resolve().parents[1] / relative
    tree = ast.parse(path.read_text())
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    mod = ast.Module(body=[node], type_ignores=[])
    namespace = {"__name__": "isolated_callsite", "__package__": "",
                 "urllib": urllib, "json": json, "_FROZEN": False,
                 "ENGINE": C.DEFAULT_BASE, "_ENGINE": C.DEFAULT_BASE}
    exec(compile(ast.fix_missing_locations(mod), str(path), "exec"), namespace)
    return namespace[name]


def test_existing_internal_writers_use_shared_config_transport(monkeypatch):
    calls = []
    def post(payload, **kwargs):
        calls.append((payload, kwargs))
        changed = {k: v for k, v in payload.items() if k != "verify"}
        if "verify" in payload:
            changed["verify.enabled"] = payload["verify"]["enabled"]
        return success(**changed)
    monkeypatch.setattr(C, "post_config", post)
    assert isolated_function("moon/miclab.py", "_post")(
        C.DEFAULT_BASE + "/config", {"vad_gate": {"speech_on": 0.3}})["ok"]
    isolated_function("tui4/persona.py", "_push_engine")("zero_two")
    ok, data = isolated_function("tui4/persona_screen.py", "_post")(
        C.DEFAULT_BASE + "/config", {"wake_words": {"moonlight": ["hello"]}})
    assert ok and data["ok"]
    assert isolated_function("tui4/pages/setup.py", "_request")(
        None, 8760, "/config", {"listen_all": True, "verify": {"enabled": False}})
    assert len(calls) == 4
    assert calls[1][0] == {"persona": "zero_two"}


def test_persona_editor_preserves_uncertain_failure_facts(monkeypatch):
    def fail(*args, **kwargs):
        raise C.ControlError("Result unconfirmed", uncertain=True,
                             response={"changed": {"wake_words": {"moonlight": ["hello"]}}})
    monkeypatch.setattr(C, "post_config", fail)
    ok, response = isolated_function("tui4/persona_screen.py", "_post")(
        C.DEFAULT_BASE + "/config", {"wake_words": {"moonlight": ["hello"]}})
    assert not ok and response["uncertain"] is True
    assert "changed" in response
