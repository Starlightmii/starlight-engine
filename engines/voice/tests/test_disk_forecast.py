"""Disk alert consistency and forecast precision; all storage is test-owned."""
import json
from collections import deque, namedtuple
from pathlib import Path

import pytest

import crash_predict as cp
import system_monitor as sm

Usage = namedtuple("Usage", "total used free")
FORMAT = "user_available_percent_v1"


def predictor(monkeypatch, tmp_path, data=None):
    path = tmp_path / "predictor.json"
    if data is not None:
        path.write_text(json.dumps(data))
    monkeypatch.setattr(cp, "STATE_PATH", str(path))
    return cp.CrashPredictor(), path


def test_alert_percentage_counts_only_space_available_to_user(monkeypatch):
    gib = 1024 ** 3
    monkeypatch.setattr(sm.shutil, "disk_usage", lambda path: Usage(1000*gib, 900*gib, 50*gib))
    percent, free = sm.read_disk("/home")
    assert percent == pytest.approx(100 * 900 / 950)
    assert free == 50


def test_forecast_keeps_fractional_disk_usage_without_shell(monkeypatch):
    gib = 1024 ** 3
    monkeypatch.setattr(sm.shutil, "disk_usage", lambda path: Usage(1000*gib, 900*gib, 50*gib))
    shell_calls = []
    monkeypatch.setattr(cp, "_run", lambda command, *args, **kwargs: shell_calls.append(command) or "97%")
    value = cp.read_disk_pct("/home/Data Storage/literal;name")
    assert value == pytest.approx(sm.read_disk("/home")[0])
    assert value != round(value)
    assert shell_calls == []


def test_unreadable_forecast_sample_is_unknown(monkeypatch):
    def missing(path):
        raise FileNotFoundError(path)
    monkeypatch.setattr(sm.shutil, "disk_usage", missing)
    monkeypatch.setattr(cp, "_run", lambda *args, **kwargs: "")
    assert cp.read_disk_pct("/missing") == -1.0


def test_old_rounded_disk_history_does_not_mix_with_precise_samples(monkeypatch, tmp_path):
    p, path = predictor(monkeypatch, tmp_path, {
        "disk": [[10, 96.0], [30, 97.0]],
        "ram": [[10, 42.25]],
        "restart_baseline": {"test.service": 4},
        "restart_seen": {"test.service": {"n": 4, "changed": 10}},
    })
    assert list(p.samples["disk"]) == []
    assert list(p.samples["ram"]) == [(10, 42.25)]
    assert p.restart_baseline == {"test.service": 4}
    assert p.restart_seen["test.service"]["n"] == 4


def test_precise_disk_history_survives_save_reload(monkeypatch, tmp_path):
    p, path = predictor(monkeypatch, tmp_path)
    p.samples["disk"].extend([(10.0, 96.5273276), (30.0, 96.5273281)])
    p._save()
    saved = json.loads(path.read_text())
    assert saved.get("disk_sample_format") == FORMAT
    restored = cp.CrashPredictor()
    assert list(restored.samples["disk"]) == list(p.samples["disk"])


def test_forecast_says_learning_when_history_is_insufficient(monkeypatch, tmp_path):
    p, path = predictor(monkeypatch, tmp_path)
    p.samples["disk"].extend([(10, 96.5), (30, 96.51)])
    prediction = p.predict()[0]
    assert prediction.resource == "disk"
    assert prediction.risk == "unknown"
    assert "collecting trend data" in p.report()
    assert "stable" not in p.report()


def test_full_resource_is_critical_even_without_a_trend(monkeypatch, tmp_path):
    p, path = predictor(monkeypatch, tmp_path)
    p.samples["disk"].append((10, 100.0))
    prediction = p.predict()[0]
    assert prediction.risk == "critical"
    assert prediction.hours_to_limit == 0
    assert "already at the monitored limit" in p.report()
    assert "rising" not in p.report()


def test_flat_precise_history_is_stable(monkeypatch, tmp_path):
    p, path = predictor(monkeypatch, tmp_path)
    p.samples["disk"].extend((i*120.0, 96.5273276) for i in range(6))
    prediction = p.predict()[0]
    assert prediction.risk == "stable"
    assert prediction.rate_per_hour == pytest.approx(0.0, abs=1e-9)


def test_worsening_precise_history_retains_real_warning(monkeypatch, tmp_path):
    p, path = predictor(monkeypatch, tmp_path)
    p.samples["disk"].extend((i*120.0, 96.0 + i*0.01) for i in range(6))
    prediction = p.predict()[0]
    assert prediction.rate_per_hour == pytest.approx(0.3)
    assert prediction.hours_to_limit == pytest.approx((100.0 - 96.05) / 0.3)
    assert prediction.risk == "elevated"
