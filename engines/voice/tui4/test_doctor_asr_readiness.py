"""The Doctor must retain degraded HTTP readiness, not invent warmup."""
import io
import json
import urllib.error

import pytest

from .pages import doctor


def patch_service(monkeypatch, status, payload):
    def urlopen(url, **_kwargs):
        data = io.BytesIO(json.dumps(payload).encode())
        if url == "http://127.0.0.1:8780/health/ready" and status == 200:
            return data
        raise urllib.error.HTTPError(url, status, "test response", {}, data)

    monkeypatch.setattr(doctor.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(doctor, "_port_open", lambda *_: True)


@pytest.mark.parametrize(("body", "level", "label"), [
    ({"state": "waiting_vram"}, "warn", "waiting for GPU memory"),
    ({"state": "loading", "worker_alive": False}, "warn", "loading model"),
    ({"state": "error", "worker_alive": False}, "fail", "model or readiness check failed"),
    ({"state": "error", "worker_alive": False,
      "last_error": "ASR decoder worker is not running"}, "fail", "decoder worker stopped"),
])
def test_asr_service_503_preserves_coarse_state_without_metrics(monkeypatch, body, level, label):
    patch_service(monkeypatch, 503, body)
    for probe in (doctor._c_parakeet, doctor._c_asr_server):
        got_level, text, _source, _detail, unit = probe()
        assert got_level == level
        assert label in text
        assert unit == "starlight-asr"
    assert "p99 —/max —" in doctor._c_asr_server()[1]
    # Other consumers of the existing URL helper still require 2xx.
    assert doctor._url("/health/ready", 8780) is None


def test_granite_ready_labels_name_the_engine(monkeypatch):
    patch_service(monkeypatch, 200, {"state": "ready", "engine": "granite",
                                     "device": "cpu", "loop_lag": {}, "streams": {}})
    assert doctor._c_parakeet()[1] == "up · granite :8780"
    assert "granite · lag" in doctor._c_asr_server()[1]
    patch_service(monkeypatch, 200, {"state": "ready", "engine": "parakeet"})
    assert doctor._c_parakeet()[1] == "up · parakeet :8780"


def test_asr_port_open_with_no_readiness_is_not_reported_as_loading(monkeypatch):
    patch_service(monkeypatch, 404, {})
    assert doctor._c_asr_server()[:2] == ("warn", "listening · readiness unavailable")


def test_asr_ready_uses_real_zero_and_warns_on_measured_lag(monkeypatch):
    patch_service(monkeypatch, 200, {
        "state": "ready", "loop_lag": {"loop_lag_p99_ms": 210, "loop_lag_max_ms": 300},
        "streams": {"rx_frames": 5, "dropped_frames": 0, "active": 0},
    })
    level, text, *_ = doctor._c_asr_server()
    assert level == "warn"
    assert "p99 210/max 300ms" in text
    assert "rx 5 drop 0 active 0" in text
