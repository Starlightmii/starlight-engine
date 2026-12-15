"""Selected endpoint health with mocked registries/transport; no model actions."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import threading
import urllib.error

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "engines/voice"))
from cli import backend_health as health
from cli.switchboard import Switchboard
import asr_watchdog
import live_asr
import tts_endpoints


@pytest.mark.parametrize("value,expected", [
    ({"ok": True}, True), ({"status": "ok"}, True), ({"state": "ready"}, True),
    ({"state": "loaded", "model_eval_ok": True}, True), ({}, False),
    ({"ok": False}, False), ({"status": "ok", "state": "loading"}, False),
    ({"ok": True, "error": "fixture"}, False), ({"ok": True, "status": "failed"}, False),
    ({"state": "ready", "model_eval_ok": False}, False), ("raw alive", False),
])
def test_explicit_health_contract(value, expected):
    assert health.health_ok(value) is expected


@pytest.fixture
def selected(monkeypatch):
    state = {"tts": {"backend": "gsv_lite", "base_url": "http://tts.fixture.invalid:9900"},
             "asr": ("http://asr.fixture.invalid:9901/health/ready", None), "calls": []}
    monkeypatch.setattr(tts_endpoints, "get_tts_config", lambda: dict(state["tts"]))
    monkeypatch.setattr(asr_watchdog, "asr_target", lambda: state["asr"])
    monkeypatch.setattr(health, "probe_json",
                        lambda url, **_kw: state["calls"].append(url) or {"ok": True})
    return state


def test_each_read_uses_current_selected_endpoints(selected):
    first = health.selected_backend_health()
    assert all(item["healthy"] for item in first)
    assert selected["calls"] == ["http://tts.fixture.invalid:9900/health",
                                 "http://asr.fixture.invalid:9901/health/ready"]
    selected["tts"]["base_url"] = "http://next-tts.fixture.invalid:9980"
    health.selected_backend_health()
    assert selected["calls"][2] == "http://next-tts.fixture.invalid:9980/health"


def test_invalid_settings_do_not_probe_defaults(selected, monkeypatch):
    def invalid():
        raise ValueError("fixture settings are malformed")
    monkeypatch.setattr(tts_endpoints, "get_tts_config", invalid)
    selected["asr"] = (None, None)
    entries = health.selected_backend_health()
    assert selected["calls"] == []
    assert all(not item["healthy"] and item["url"] is None for item in entries)
    assert all("no default endpoint" in item["error"] for item in entries)


def test_failed_selected_probe_never_falls_back(selected, monkeypatch):
    def unavailable(url, **_kwargs):
        selected["calls"].append(url)
        raise TimeoutError("fixture")
    monkeypatch.setattr(health, "probe_json", unavailable)
    entries = health.selected_backend_health()
    assert len(selected["calls"]) == 2
    assert all("fixture.invalid" in url for url in selected["calls"])
    assert all(not item["healthy"] for item in entries)


def test_pipeline_labels_real_selected_endpoints_and_handles_gpu_na(selected, monkeypatch):
    board = Switchboard()
    monkeypatch.setattr(board, "_run", lambda *_a, **_k: ("N/A", "", 0))
    text = board._pipeline_overview()
    assert "Selected TTS" in text and "http://tts.fixture.invalid:9900/health" in text
    assert "Selected ASR" in text and "http://asr.fixture.invalid:9901/health/ready" in text
    assert "current sample unavailable" in text
    assert "TTS unreachable" not in text


def test_health_exit_tracks_selected_backend_failure(selected, monkeypatch, capsys):
    from cli import provider_commands
    board = Switchboard()
    monkeypatch.setattr(board, "_run", lambda *_a, **_k: ("active", "", 0))
    monkeypatch.setattr(provider_commands, "snapshot", lambda: {})
    monkeypatch.setattr(provider_commands, "status_exit", lambda _value: 0)
    monkeypatch.setattr(provider_commands, "status_lines", lambda _value: ["fixture provider ready"])
    monkeypatch.setattr(health, "probe_json",
                        lambda url, **_kw: {"ok": False} if "asr.fixture" in url else {"ok": True})
    assert board.health() == 1
    output = capsys.readouterr().out
    assert "asr.fixture.invalid:9901" in output
    assert "start moonlight-tts" not in output


def test_asr_diagnostic_stops_before_audio_on_invalid_storage(monkeypatch):
    board = Switchboard()
    def invalid():
        raise ValueError("fixture malformed store")
    monkeypatch.setattr(live_asr, "get_asr_config", invalid)
    monkeypatch.setattr(board, "_run", lambda *_a, **_k: pytest.fail("Unexpected host command"))
    assert board.test_asr() == 1


@pytest.fixture
def server():
    state = {"body": b'{"ok":true}', "status": 200, "requests": []}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass
        def do_GET(self):
            state["requests"].append(self.path)
            self.send_response(state["status"])
            if state["status"] == 302:
                self.send_header("Location", "/redirect-target")
            self.end_headers()
            self.wfile.write(state["body"])
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield state, "http://127.0.0.1:" + str(httpd.server_port)
    httpd.shutdown(); httpd.server_close(); thread.join(timeout=1)


def test_health_transport_is_single_get(server):
    state, url = server
    assert health.probe_json(url + "/health") == {"ok": True}
    assert state["requests"] == ["/health"]


def test_health_redirect_is_not_followed(server):
    state, url = server
    state["status"] = 302
    with pytest.raises(urllib.error.HTTPError):
        health.probe_json(url + "/health")
    assert state["requests"] == ["/health"]


@pytest.mark.parametrize("body", [b"not json", b'["alive"]', b"x" * 65537])
def test_invalid_or_oversized_health_is_rejected(server, body):
    state, url = server
    state["body"] = body
    with pytest.raises(ValueError):
        health.probe_json(url + "/health")
    assert state["requests"] == ["/health"]
