"""Use a real isolated HTTP endpoint to catch ignored TTS settings and wrong routing."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from types import SimpleNamespace

import pytest
import tts_runtime


@pytest.fixture
def backend(monkeypatch):
    import tts_endpoints
    import voice_loop
    state = SimpleNamespace(engine="gpt_sovits", streaming=False, posts=[], ignored=False,
                            acknowledge_without_apply=False)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def reply(self, value):
            raw = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_GET(self):
            assert self.path == "/config"
            self.reply({"engine": state.engine, "streaming_mode": state.streaming})
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.posts.append(body)
            if state.ignored:
                self.reply({"ok": True, "applied": {}, "ignored": body})
            else:
                if not state.acknowledge_without_apply:
                    state.streaming = body["streaming_mode"]
                self.reply({"ok": True})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
    worker.start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(tts_endpoints, "get_tts_config", lambda: {
        "base_url": state.url, "backend": state.engine, "host": "127.0.0.1",
        "port": str(server.server_port)})
    monkeypatch.setattr(voice_loop, "TTS_ENGINE", "gsv_lite")
    monkeypatch.setattr(voice_loop, "TTS_STREAM_ENABLED", False)
    monkeypatch.setattr(tts_runtime, "_OBSERVED", {})
    yield state
    server.shutdown()
    server.server_close()
    worker.join(timeout=2)


def test_selected_nondefault_endpoint_is_used_and_read_back(backend):
    import voice_loop
    assert voice_loop.tts_base() == backend.url
    assert tts_runtime.set_streaming(True) is True
    assert backend.posts == [{"streaming_mode": True}]
    assert voice_loop.TTS_STREAM_ENABLED is True
    assert tts_runtime.capabilities()["streaming_mode"] is True


def test_lite_capability_never_becomes_fake_switch_success(backend):
    import voice_loop
    backend.engine = "gsv_lite"
    with pytest.raises(RuntimeError, match="no global"):
        tts_runtime.set_streaming(True)
    assert not backend.posts and voice_loop.TTS_STREAM_ENABLED is False
    assert tts_runtime.capabilities()["streaming_supported"] is False
    assert tts_runtime.set_streaming(False) is False


@pytest.mark.parametrize("failure", ["ignored", "acknowledge_without_apply"])
def test_http200_without_application_is_an_error(backend, failure):
    import voice_loop
    setattr(backend, failure, True)
    with pytest.raises(RuntimeError):
        tts_runtime.set_streaming(True)
    assert voice_loop.TTS_STREAM_ENABLED is False


def test_saved_preference_is_applied_after_observing_startup(backend):
    import voice_loop
    assert tts_runtime.sync_streaming(True) is True
    assert voice_loop.TTS_STREAM_ENABLED is True
    assert backend.posts == [{"streaming_mode": True}]
