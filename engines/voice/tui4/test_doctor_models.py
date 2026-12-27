"""Doctor must distinguish selected routes, active streams, and measured models."""
import time
from types import SimpleNamespace

import pytest

from .pages import doctor
from . import store as store_module


def base_stats():
    return {
        "asr_backend": "service", "asr_endpoint": "ws://127.0.0.1:8780/v1/asr/stream",
        "tts_backend": "gsv_lite", "tts_endpoint": "http://127.0.0.1:9880",
        "tts_engine": "legacy-label-is-not-evidence",
        "resource_age_s": 0.2,
        "ports": {"8780": True, "9880": True, "8081": True},
        "gpu": {"vram_total_gb": 6, "vram_used_gb": 2, "vram_free_gb": 4},
        "activity": {"provider": {"provider": "cloud", "model": "cloud-selected",
            "local": {"model": "local-observed", "display_model": "Actual local model",
                      "base_url": "http://127.0.0.1:8081/v1", "state": "ready", "context": 12288}}},
    }


def rows(stats, parts=None, **kw):
    return {r[0]: r for r in doctor._model_roster_rows(stats, parts or {}, **kw)}


def test_missing_model_observations_do_not_invent_names_or_quantization():
    result = rows({})
    text = str(result)
    assert "Parakeet" not in text and "GSV-Lite" not in text and "fp16" not in text
    assert result["asr"][1] == "unknown ASR"
    assert "route unknown" in result["asr"][2]
    assert "model unreported" in result["tts"][2]
    assert result["llm"][1] == "Local model unverified"


def test_remote_configured_routes_have_no_bundled_gpu_attribution():
    stats = base_stats()
    stats.update(asr_backend="legacy", asr_endpoint="wss://asr.example/ws",
                 tts_backend="gpt_sovits", tts_endpoint="http://tts.example:9000")
    result = rows(stats, {"asr": 300, "tts": 500, "llm": 700})
    assert result["asr"][1] == "legacy ASR"
    assert "configured · asr.example" in result["asr"][2]
    assert "tts.example:9000" in result["tts"][2]
    assert result["asr"][3:] == ("—", "—")
    assert result["tts"][3:] == ("—", "—")
    assert result["other"][4] == "1348 M"  # remote-role buckets remain local/unattributed


def test_active_asr_uses_frozen_stream_endpoint_not_new_selection():
    stats = base_stats()
    stats.update(asr_backend="legacy", asr_endpoint="wss://next.example/ws")
    stats["live_asr"] = {"active": True, "connected": True, "backend": "service",
                         "active_stream_backend": "service",
                         "endpoint": "ws://127.0.0.1:8780/v1/asr/stream"}
    result = rows(stats, {"asr": 300})
    assert result["asr"][1] == "service ASR"
    assert "active · 127.0.0.1:8780" in result["asr"][2]
    assert "next.example" not in str(result["asr"])
    assert result["asr"][3:] == ("gpu", "300 M")


def test_inactive_prior_stream_does_not_override_next_start_selection():
    stats = base_stats()
    stats.update(asr_backend="legacy", asr_endpoint="wss://next.example/ws")
    stats["live_asr"] = {"active": False, "connected": False, "backend": "service",
                         "endpoint": "ws://127.0.0.1:8780/v1/asr/stream"}
    result = rows(stats, {"asr": 300})
    assert result["asr"][1] == "legacy ASR"
    assert "configured · next.example" in result["asr"][2]
    assert result["asr"][4] == "—"


def test_tts_runtime_constant_is_not_claimed_as_observed_server_model():
    stats = base_stats()
    stats.pop("tts_backend")
    stats.pop("tts_endpoint")
    result = rows(stats, {"tts": 500})
    assert result["tts"][1] == "unknown TTS"
    assert "legacy-label" not in str(result["tts"])
    assert result["tts"][3:] == ("—", "—")


def test_local_llm_row_preserves_observed_local_label_and_context_in_cloud_mode():
    result = rows(base_stats(), {"llm": 700})
    assert result["llm"][1] == "Actual local model"
    assert result["llm"][2] == "12,288 ctx"
    assert "cloud-selected" not in str(result["llm"])
    assert result["llm"][4] == "700 M"


def test_external_local_provider_does_not_claim_bundled_model_memory():
    stats = base_stats()
    stats["activity"]["provider"]["local"]["base_url"] = "https://llm.example/v1"
    result = rows(stats, {"llm": 700})
    assert result["llm"][3:] == ("online", "—")
    assert result["other"][4] == "2048 M"


@pytest.mark.parametrize("endpoint,local", [
    ("http://localhost:9880", True), ("http://[::1]:9880", True),
    ("http://localhost.evil:9880", False), ("http://127.0.0.1:9000", False),
])
def test_bundled_route_requires_exact_loopback_host_and_known_port(endpoint, local):
    stats = base_stats()
    stats["tts_endpoint"] = endpoint
    assert (rows(stats, {"tts": 500})["tts"][4] == "500 M") is local


def test_route_label_does_not_echo_credentials_or_query():
    stats = base_stats()
    stats["tts_endpoint"] = "https://name:secret@tts.example:9443/path?token=private"
    label = str(rows(stats)["tts"])
    assert "tts.example:9443" in label
    assert "secret" not in label and "private" not in label and "name:" not in label


def test_port_open_is_not_model_ready_evidence():
    result = rows(base_stats())
    assert result["asr"][3] == "port open"
    assert result["tts"][3] == "port open"
    assert "model unreported" in result["tts"][2]


class FakeRoster:
    def set_rows(self, rows, total):
        self.rows, self.total = rows, total
    def refresh(self):
        pass


class FakeStore:
    def __init__(self, stats, split, *, stats_age=0.1, split_age=0.1, core_up=True):
        self.values = {"stats": stats, "gpu_processes": split, "core_up": core_up}
        self.stats_age, self.split_age = stats_age, split_age
    def get(self, key):
        return self.values.get(key)
    def sample_age(self, key):
        return self.stats_age
    def age(self, key):
        return self.split_age


def paint(monkeypatch, store):
    roster = FakeRoster()
    monkeypatch.setattr(store_module, "STORE", store)
    fake_page = SimpleNamespace(query_one=lambda *_: roster)
    doctor.DoctorPage._paint_models(fake_page)
    return roster


@pytest.mark.parametrize("overrides", [
    {"stats_age": 7}, {"core_up": False}, {"resource_age_s": 7},
    {"resource_age_s": float("nan")}, {"resource_age_s": float("inf")},
])
def test_stale_or_disconnected_resources_are_not_live_gpu_values(monkeypatch, overrides):
    stats = base_stats()
    if "resource_age_s" in overrides:
        stats["resource_age_s"] = overrides.pop("resource_age_s")
    roster = paint(monkeypatch, FakeStore(stats, {"parts": [("tts", 500)]}, **overrides))
    assert roster.total == 0
    assert roster.measured_used_gb is None and roster.measured_free_gb is None
    assert all(r[4] == "—" for r in roster.rows)


@pytest.mark.parametrize("split,split_age", [
    ({"parts": [("tts", 500)], "sampled_at": time.time() - 30}, 0.1),
    ({"parts": [("tts", 500)], "sampled_at": float("nan")}, 0.1),
    ({"parts": [("tts", 500)], "sampled_at": time.time() + 300}, 0.1),
    ({"parts": [("tts", 500)], "sampled_at": time.time()}, 7),
])
def test_stale_process_split_cannot_relabel_fresh_aggregate(monkeypatch, split, split_age):
    roster = paint(monkeypatch, FakeStore(base_stats(), split, split_age=split_age))
    result = {r[0]: r for r in roster.rows}
    assert result["tts"][4] == "—"
    assert result["other"][4] == "2048 M"
    assert roster.measured_used_gb == 2


def test_fresh_process_split_and_aggregate_are_retained(monkeypatch):
    roster = paint(monkeypatch, FakeStore(base_stats(), {
        "parts": [("tts", 500)], "sampled_at": time.time()}))
    result = {r[0]: r for r in roster.rows}
    assert result["tts"][4] == "500 M"
    assert result["other"][4] == "1548 M"
    assert roster.measured_used_gb == 2 and roster.measured_free_gb == 4


def test_disconnected_last_route_is_labelled_historical():
    result = rows(base_stats(), live=False, resources=False)
    assert "last reported" in result["asr"][2]
    assert "telemetry stale" in result["llm"][2]
    assert result["llm"][3] == "—"


def test_roster_uses_voice_nvml_sample_and_accounts_for_driver(monkeypatch):
    stats = base_stats()
    stats["gpu"].update(parts=[["llm", 700], ["asr", 300], ["tts", 500]],
                        vram_reserved_gb=.25, sample_age_s=.2)
    roster = paint(monkeypatch, FakeStore(stats, {}))
    table = {r[0]: r[4] for r in roster.rows}
    assert table == {"llm": "700 M", "asr": "300 M", "tts": "500 M",
                     "other": "548 M", "driver": "256 M"}
    stats["gpu"]["sample_age_s"] = 5.8
    stale = paint(monkeypatch, FakeStore(stats, {}, stats_age=.3))
    assert stale.total == 0


def test_watcher_failure_and_full_disk_are_visible(monkeypatch):
    monkeypatch.setattr(doctor, "_url",
                        lambda *a: {"memory": {"running": True, "state": "backoff", "retry_s": 30}})
    assert doctor._c_memory_watcher()[:2] == ("warn", "retry in 30s")
    monkeypatch.setattr(doctor.shutil, "disk_usage",
                        lambda path: SimpleNamespace(used=180 * 1024**3, free=8 * 1024**3))
    assert doctor._c_storage()[0] == "warn"
    assert not doctor._c_storage()[-1]
    assert "other mounted drives" in doctor._c_storage()[3]


def test_workers_extract_runtime_warning_from_stdout():
    import json
    from .pages.workers import parse_journal
    record = {"PRIORITY": "6", "SYSLOG_IDENTIFIER": "run",
              "MESSAGE": "22:15:57 [moonlight.consolidator] WARNING: [CONSOLIDATOR] watcher error (UnboundLocalError)"}
    row, = parse_journal("null\n" + json.dumps(record))
    assert row[1:] == ("WARN", "consolidator", "[CONSOLIDATOR] watcher error (UnboundLocalError)")
