"""ASR health observation never grants authority over an unrelated local unit."""
import ast
import io
from pathlib import Path
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest
import requests

import asr_watchdog as watchdog
import live_asr

REAL_GET_ASR_CONFIG = live_asr.get_asr_config


@pytest.fixture
def config(monkeypatch):
    cfg = dict(live_asr.DEFAULTS)
    monkeypatch.setattr(live_asr, "get_asr_config", lambda: dict(cfg))
    monkeypatch.setattr(watchdog.subprocess, "run",
                        lambda *_a, **_k: pytest.fail("Unexpected systemd command"))
    monkeypatch.setattr(watchdog.requests, "get",
                        lambda *_a, **_k: pytest.fail("Unexpected health request"))
    return cfg


@pytest.mark.parametrize("backend,host,url,unit", [
    ("service", "127.0.0.1", "http://127.0.0.1:8780/health/ready", "starlight-asr.service"),
    ("service", "[::1]", "http://[::1]:8780/health/ready", "starlight-asr.service"),
    ("legacy", "localhost", "http://localhost:8766/health", "parakeet-asr.service"),
    ("legacy", "[::1]", "http://[::1]:8766/health", "parakeet-asr.service"),
])
def test_exact_builtin_endpoints_retain_managed_authority(config, backend, host, url, unit):
    config.update(backend=backend, service_http=f"http://{host}:8780",
                  service_ws=f"ws://{host}:8780/v1/asr/stream",
                  legacy_ws=f"ws://{host}:8765/ws")
    assert watchdog.asr_target() == (url, unit)


@pytest.mark.parametrize("change", [
    {"service_http": "https://remote.fixture.invalid/asr", "service_ws": "wss://remote.fixture.invalid/stream"},
    {"service_http": "http://127.0.0.1:9900", "service_ws": "ws://127.0.0.1:9900/v1/asr/stream"},
    {"service_http": "http://127.0.0.1:8780/proxy"},
    {"service_ws": "ws://other.fixture.invalid:8780/v1/asr/stream"},
    {"service_ws": "ws://127.0.0.1:8780/custom"},
    {"backend": "legacy", "legacy_ws": "ws://127.0.0.1:9900/ws"},
    {"backend": "legacy", "legacy_ws": "wss://[2001:db8::2]:8765/ws"},
    {"backend": "legacy", "legacy_ws": "ws://127.0.0.1:8765/custom"},
])
def test_custom_or_remote_endpoints_never_authorize_service_commands(config, change):
    config.update(change)
    url, unit = watchdog.asr_target()
    assert url and unit is None
    assert watchdog.restart_asr_service() is False
    assert watchdog.asr_service_recovering() is False
    assert watchdog.asr_swap_kb() == 0
    assert watchdog.asr_swap_excessive() is False
    assert watchdog._asr_process_busy_alive() is False
    assert watchdog.ASRServiceWatchdog()._systemd_restarted_recently() is False


def test_legacy_remote_ipv6_health_has_valid_authority(config):
    config.update(backend="legacy", legacy_ws="wss://[2001:db8::2]:9443/ws")
    assert watchdog.asr_target() == ("https://[2001:db8::2]:8766/health", None)


def test_corrupt_preference_storage_does_not_select_default_local_service(config, monkeypatch, tmp_path, caplog):
    path = tmp_path / "asr.json"
    path.write_text("{broken")
    monkeypatch.setattr(live_asr, "STATE_FILE", path)
    monkeypatch.setattr(live_asr, "get_asr_config", REAL_GET_ASR_CONFIG)
    assert watchdog.asr_target() == (None, None)
    assert watchdog.asr_is_healthy() is False
    assert watchdog.restart_asr_service() is False
    assert "no local restart authority" in caplog.text


@pytest.mark.parametrize("exit_code,accepted", [(0, True), (5, False)])
def test_restart_receipt_uses_actual_systemctl_result(config, monkeypatch, exit_code, accepted):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(stdout="active\nrunning\n", returncode=exit_code if "restart" in argv else 0)
    monkeypatch.setattr(watchdog.subprocess, "run", run)
    assert watchdog.restart_asr_service() is accepted
    assert calls == [
        ["systemctl", "--user", "show", "starlight-asr.service", "-p", "ActiveState", "-p", "SubState", "--value"],
        ["systemctl", "--user", "restart", "starlight-asr.service"],
    ]


def test_config_change_during_status_check_aborts_restart(config, monkeypatch):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        config["backend"] = "legacy"
        return SimpleNamespace(stdout="active\nrunning\n", returncode=0)
    monkeypatch.setattr(watchdog.subprocess, "run", run)
    assert watchdog.restart_asr_service() is False
    assert len(calls) == 1 and "restart" not in calls[0]


def test_health_timeout_keeps_busy_probe_on_same_observed_target(config, monkeypatch):
    first = watchdog.asr_target()
    busy_targets = []
    def timeout(url, **kwargs):
        assert url == first[0]
        config["backend"] = "legacy"
        raise requests.exceptions.Timeout()
    monkeypatch.setattr(watchdog.requests, "get", timeout)
    monkeypatch.setattr(watchdog, "_asr_process_busy_alive",
                        lambda *, target=None: busy_targets.append(target) or False)
    assert watchdog.asr_is_healthy() is False
    assert busy_targets == [first]


@pytest.mark.parametrize("status,payload", [(200, {"state": "ready", "model_eval_ok": True}),
                                            (503, {"state": "loading"})])
def test_existing_ready_and_loading_health_contract_is_preserved(config, monkeypatch, status, payload):
    monkeypatch.setattr(watchdog.requests, "get",
                        lambda *_a, **_k: SimpleNamespace(status_code=status, json=lambda: payload))
    assert watchdog.asr_is_healthy() is True


def test_wait_for_recovery_stops_when_selected_target_changes(config, monkeypatch):
    old = watchdog.asr_target()
    config["backend"] = "legacy"
    assert watchdog.wait_asr_green(timeout=1, target=old) is False


class OneIteration:
    def __init__(self):
        self.done = False
    def is_set(self):
        return self.done
    def wait(self, _timeout):
        self.done = True
        return True


def test_unmanaged_watchdog_never_restarts_or_waits_for_local_recovery(config, monkeypatch):
    config.update(service_http="https://remote.fixture.invalid", service_ws="wss://remote.fixture.invalid/stream")
    monkeypatch.setattr(watchdog, "asr_is_healthy", lambda **_: False)
    monkeypatch.setattr(watchdog, "wait_asr_green",
                        lambda **_: pytest.fail("Unmanaged endpoint triggered recovery wait"))
    monitor = watchdog.ASRServiceWatchdog(max_misses=1)
    monitor._stop = OneIteration()
    monitor._loop()
    assert monitor.restarts == 0 and monitor.last_healthy is False


def test_changed_endpoint_cannot_inherit_old_health_failure(config, monkeypatch):
    monitor = watchdog.ASRServiceWatchdog(max_misses=1)
    monitor._stop = OneIteration()
    monkeypatch.setattr(monitor, "_systemd_restarted_recently", lambda **_: False)
    def health(**_kwargs):
        config["backend"] = "legacy"
        return False
    monkeypatch.setattr(watchdog, "asr_is_healthy", health)
    monitor._loop()
    assert monitor.restarts == 0 and monitor.misses == 0


def test_failed_restart_has_no_success_event_or_recovery_wait(config, monkeypatch):
    events = []
    monitor = watchdog.ASRServiceWatchdog(max_misses=1, grace_after_restart=0,
                                          on_event=lambda name, data: events.append(name))
    monitor._stop = OneIteration()
    monkeypatch.setattr(monitor, "_systemd_restarted_recently", lambda **_: False)
    monkeypatch.setattr(watchdog, "asr_is_healthy", lambda **_: False)
    monkeypatch.setattr(watchdog, "cpu_alt_running", lambda: False)
    monkeypatch.setattr(watchdog, "restart_asr_service", lambda **_: False)
    monkeypatch.setattr(watchdog, "wait_asr_green",
                        lambda **_: pytest.fail("Failed restart was treated as accepted"))
    monitor._loop()
    assert "ASRHealthMiss" in events
    assert "ASRWatchdogRestart" not in events and monitor.restarts == 0


def budget_probe():
    # Exercise the real source function without importing the separate budget
    # process, which has unrelated runtime/configuration setup.
    path = Path(watchdog.__file__).with_name("vram_budget.py")
    tree = ast.parse(path.read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "asr_up")
    namespace = {"urllib": __import__("urllib")}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["asr_up"]


@pytest.mark.parametrize("target", [(None, None), ("https://remote.fixture.invalid/health", None)])
def test_vram_budget_does_not_treat_unknown_remote_health_as_local_residency(config, monkeypatch, target):
    monkeypatch.setattr(watchdog, "asr_target", lambda: target)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *_a, **_k: pytest.fail("Unmanaged target was probed as local GPU residency"))
    assert budget_probe()() is False


def test_vram_budget_retains_loading_local_service_residency(config, monkeypatch):
    calls = []
    def loading(url, **kwargs):
        calls.append(url)
        raise urllib.error.HTTPError(url, 503, "loading", {}, io.BytesIO())
    monkeypatch.setattr(urllib.request, "urlopen", loading)
    assert budget_probe()() is True
    assert calls == ["http://127.0.0.1:8780/health/ready"]
