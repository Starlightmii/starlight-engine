"""Persistence, truthful acknowledgements and measured resource freshness."""
import copy
from datetime import datetime, timezone
from types import MethodType, SimpleNamespace

import pytest

from . import app as A, cadence, cockpit_themes, gpu_split, themes
from .pages import settings as S, dash
from .store import STORE, Metric


def test_refresh_preference_survives_restore_and_failed_save_preserves_value(monkeypatch, tmp_path):
    monkeypatch.delenv("TUI4_FROZEN", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(cadence, "MS", 500)
    cadence.save_ms(1000)
    cadence.MS = 250
    assert cadence.restore() == 1000
    assert (tmp_path / "starlight/tui/preferences.json").stat().st_mode & 0o777 == 0o600
    import importlib
    atomic_preferences = importlib.import_module("..atomic_preferences", cadence.__package__)
    def fail(*args):
        raise OSError("disk unavailable")
    monkeypatch.setattr(atomic_preferences, "update_json", fail)
    with pytest.raises(OSError):
        cadence.save_ms(2000)
    assert cadence.MS == 1000


def test_invalid_refresh_preference_is_not_applied(monkeypatch, tmp_path):
    monkeypatch.delenv("TUI4_FROZEN", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(cadence, "MS", 500)
    with pytest.raises(ValueError):
        cadence.save_ms(1)
    assert cadence.MS == 500
    assert not (tmp_path / "starlight/tui/preferences.json").exists()


def test_theme_row_does_not_apply_or_claim_success_after_save_failure(monkeypatch):
    monkeypatch.setattr(S, "actions", lambda **kw: [("UI", "Theme", "textual-dark", "cycle", "ui_theme")])
    monkeypatch.setattr(cockpit_themes, "remember", lambda name: False)
    applied = []
    app = SimpleNamespace(theme="textual-dark", call_from_thread=lambda *args: applied.append(args))
    result = S.run("ui_theme", app)
    assert "save failed" in result and "✓" not in result and not applied


def test_theme_preview_remains_open_after_save_failure(monkeypatch):
    monkeypatch.setattr(themes, "remember", lambda name: False)
    popped, messages = [], []
    app = SimpleNamespace(theme="preview", pop_screen=lambda: popped.append(1), flash=messages.append)
    screen = SimpleNamespace(names=["preview"], sel=0, app=app)
    themes.ThemeScreen.action_apply(screen)
    assert not popped and "Could not save" in messages[-1]


@pytest.mark.parametrize("key", ["asr_device", "llm_device"])
def test_device_commands_report_request_not_completed_switch(monkeypatch, key):
    monkeypatch.setattr(S, "actions", lambda **kw: [("PIPELINE", "Device", "cpu", "cycle", key)])
    calls = []
    monkeypatch.setattr(S.subprocess, "Popen", lambda args, **kwargs: calls.append(args))
    result = S.run(key)
    assert calls and "requested" in result and "unconfirmed" in result
    assert "✓" not in result and "VRAM freed" not in result


def test_universal_ignores_legacy_feature_toggles_visibly(monkeypatch):
    data = copy.deepcopy(S._FROZEN_CONFIG)
    data["/config"]["llm"] = {"agent_mode": "universal"}
    monkeypatch.setattr(S, "_FROZEN_CONFIG", data)
    monkeypatch.setattr(S, "_FROZEN", True)
    rows = {row[-1]: row for row in S.actions(force=True)}
    for key in ("predict", "fast_reply"):
        assert rows[key][2:4] == ("Legacy runtime only", "live")


def test_local_only_row_uses_saved_provider_selection_not_old_activity(monkeypatch):
    data = copy.deepcopy(S._FROZEN_CONFIG)
    data["/providers"] = {"mode": "omni", "config": {}, "providers": {}, "active": {"model": "cloud"}}
    monkeypatch.setattr(S, "_FROZEN_CONFIG", data)
    monkeypatch.setattr(S, "_FROZEN", True)
    monkeypatch.setattr(STORE, "_m", {})
    STORE._set("stats", {"llm_mode": "local"}, "/stats")
    row = next(row for row in S.actions(force=True) if row[-1] == "llm_local_only")
    assert row[2] == "off"


@pytest.mark.parametrize("confirmed", [False, True])
def test_manual_microphone_toggle_changes_preference_only_after_ack(monkeypatch, confirmed):
    monkeypatch.delenv("TUI4_FROZEN", raising=False)
    targets, messages, writes = [], [], []
    class Thread:
        def __init__(self, target, **kw):
            targets.append(target)
        def start(self):
            pass
    monkeypatch.setattr(A.threading, "Thread", Thread)
    monkeypatch.setattr(A, "_post", lambda path, payload: writes.append((path, payload)) or confirmed)
    monkeypatch.setattr(STORE, "refresh_capture", lambda: None)
    app = SimpleNamespace(_mic_muted=False, flash=messages.append,
                          call_from_thread=lambda fn, *args: fn(*args))
    app._finish_mic_mute = MethodType(A.StarlightApp._finish_mic_mute, app)
    app._push_mic_mute = MethodType(A.StarlightApp._push_mic_mute, app)
    A.StarlightApp.action_mute_mic(app)
    assert app._mic_muted is False and app._mic_push_active is True
    assert "confirmed" not in messages[-1]
    A.StarlightApp.action_mute_mic(app)
    assert len(targets) == 1, "A pending write must not spawn another mutation."
    targets[0]()
    assert app._mic_muted is confirmed
    assert app._mic_push_active is False
    assert writes == [("/config", {"mic_muted": True, "owner": "tui4"})]
    assert messages[-1] == ("Microphone mute confirmed." if confirmed else "Mic change unconfirmed. Voice service unavailable or no fresh status.")


def tick(timestamp):
    return [{"ts": timestamp, "kind": "llm", "used_mib": "2048", "gpu_total_mib": "6144",
             "gpu_used_mib": "3072", "gpu_free_mib": "3072"}]


@pytest.mark.parametrize("stamp", ["not-a-date", "2000-01-01T00:00:00+00:00"])
def test_invalid_or_old_gpu_sample_is_not_live(monkeypatch, stamp):
    monkeypatch.setattr(gpu_split, "_tail", lambda path: tick(stamp))
    assert gpu_split.read_tick(now=1800000000) is None


def test_recent_gpu_fallback_carries_exact_sample_age(monkeypatch):
    stamp = datetime.fromtimestamp(1800000000 - 20, timezone.utc).isoformat()
    monkeypatch.setattr(gpu_split, "_tail", lambda path: tick(stamp))
    value = gpu_split.read_tick(now=1800000000)
    assert value["age_s"] == 20 and value["sampled_at"] == 1799999980


def test_stale_process_split_cannot_override_fresh_gpu_aggregate(monkeypatch):
    monkeypatch.setattr(STORE, "_m", {})
    monkeypatch.setattr(dash, "_frozen", lambda: False)
    monkeypatch.setattr(gpu_split, "split", lambda: pytest.fail("A historical file must not override the fresh aggregate"))
    stats = {"gpu": {"vram_used_gb": 3, "vram_total_gb": 6}, "resource_age_s": 1}
    STORE._set("stats", stats, "/stats")
    STORE._set("core_up", True, "/health")
    STORE._set("gpu_processes", {"parts": [("llm", 5000)]}, "nvidia-smi")
    metric = STORE.metric("gpu_processes")
    STORE._m["gpu_processes"] = Metric(metric.value, metric.source, metric.t - 30)
    bar = SimpleNamespace(parts=[], total=0, refresh=lambda: None)
    card, spark = SimpleNamespace(border_subtitle=""), SimpleNamespace(data=[])
    widgets = {"#gpu-card": card, "#vram-bar": bar, "#gpu-spark": spark}
    page = SimpleNamespace(query_one=lambda ident, *args: widgets[ident], _gpu_hist=[])
    dash.DashPage._render_gpu(page, stats)
    assert bar.parts == [("used", 3072, "pink")]
    metric = STORE.metric("stats")
    STORE._m["stats"] = Metric(metric.value, metric.source, metric.t - 20)
    dash.DashPage._render_gpu(page, stats)
    assert bar.parts == [] and card.border_subtitle == "Telemetry stale"


def test_shared_gpu_age_includes_transfer_time_and_monitor_age(monkeypatch):
    monkeypatch.delenv("TUI4_FROZEN",raising=False)
    monkeypatch.setattr(STORE,"_m",{})
    STORE._set("core_up",True,"/health")
    value={"resource_age_s":0,"gpu":{"sample_age_s":5.5}}
    STORE._set("stats",value,"/stats")
    assert 5.5<=STORE.gpu_age()<6
    metric=STORE.metric("stats")
    STORE._m["stats"]=Metric(value,metric.source,metric.t-1)
    assert STORE.gpu_age()>6
    value["gpu"]["sample_age_s"]=float("nan")
    assert STORE.gpu_age()>6
    value["gpu"]["sample_age_s"]=0.0
    STORE._set("core_up",False,"/health")
    assert STORE.gpu_age()>6
