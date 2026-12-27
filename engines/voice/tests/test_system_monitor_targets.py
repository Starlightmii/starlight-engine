"""Service auto-healing follows configured endpoints; no live service actions."""
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import asr_watchdog
import live_asr
import system_monitor as sm
import tts_endpoints


@pytest.fixture
def target(monkeypatch):
    state = {
        "asr": dict(live_asr.DEFAULTS),
        "tts": {"backend": "gsv_lite", "base_url": "http://127.0.0.1:9880"},
        "commands": [],
    }
    monkeypatch.setattr(live_asr, "get_asr_config", lambda: dict(state["asr"]))
    monkeypatch.setattr(tts_endpoints, "get_tts_config", lambda: dict(state["tts"]))
    monkeypatch.setattr(sm, "tts_mode_off", lambda: False)
    monkeypatch.setattr(sm.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sm, "service_state", lambda _name: "inactive")
    monkeypatch.setattr(sm.subprocess, "run",
                        lambda *_a, **_k: pytest.fail("Unexpected systemd action"))
    return state


def test_builtin_units_are_the_only_critical_targets(target):
    assert sm.critical_services() == ["starlight-voice-loop", "starlight-asr", "starlight-ggml-tts"]
    target["asr"]["backend"] = "legacy"
    assert sm.active_asr_unit() == "parakeet-asr"


@pytest.mark.parametrize("change", [
    {"service_http": "http://remote.fixture.invalid:8780", "service_ws": "ws://remote.fixture.invalid:8780/v1/asr/stream"},
    {"service_http": "http://127.0.0.1:9900"},
    {"service_ws": "ws://127.0.0.1:8780/custom"},
    {"backend": "legacy", "legacy_ws": "ws://remote.fixture.invalid:8765/ws"},
    {"backend": "unknown"},
])
def test_custom_asr_never_heals_a_local_unit(target, change):
    target["asr"].update(change)
    assert sm.active_asr_unit() is None
    assert "starlight-asr" not in sm.critical_services()
    assert sm.try_heal_service("starlight-asr") is False
    assert sm.try_heal_service("parakeet-asr") is False


@pytest.mark.parametrize("change", [
    {"base_url": "http://remote.fixture.invalid:9880"},
    {"base_url": "http://127.0.0.1:9900"},
    {"base_url": "http://127.0.0.1:9880/proxy"},
    {"base_url": "https://127.0.0.1:9880"},
    {"base_url": "http://user@127.0.0.1:9880"},
    {"base_url": "http://127.0.0.1:9880?x=1"},
    {"base_url": "http://127.0.0.1:invalid"},
    {"backend": "gpt_sovits"},
    {"backend": "omnivoice"},
])
def test_custom_or_unprovisioned_tts_has_no_restart_authority(target, change):
    target["tts"].update(change)
    assert sm.active_tts_unit() is None
    assert sm.try_heal_service("starlight-ggml-tts") is False
    assert sm.try_heal_service("starlight-omnivoice-tts") is False


@pytest.mark.parametrize("base", ["http://localhost:9880", "http://[::1]:9880", "http://127.0.0.1:9880/"])
def test_builtin_loopback_spellings_are_recognized(target, base):
    target["tts"]["base_url"] = base
    assert sm.active_tts_unit() == "starlight-ggml-tts"


@pytest.mark.parametrize("component", ["asr", "tts"])
def test_unreadable_registry_never_falls_back(target, monkeypatch, component):
    def unavailable():
        raise ValueError("fixture invalid settings")
    if component == "asr":
        monkeypatch.setattr(live_asr, "get_asr_config", unavailable)
        assert sm.active_asr_unit() is None
    else:
        monkeypatch.setattr(tts_endpoints, "get_tts_config", unavailable)
        assert sm.active_tts_unit() is None


def test_tts_off_preserves_owner_shutdown(target, monkeypatch):
    monkeypatch.setattr(sm, "tts_mode_off", lambda: True)
    assert sm.critical_services() == ["starlight-voice-loop", "starlight-asr"]
    assert sm.try_heal_service("starlight-ggml-tts") is False


@pytest.mark.parametrize("state", ["active", "activating", "reloading", "deactivating"])
def test_transition_or_active_units_are_not_restarted(target, monkeypatch, state):
    monkeypatch.setattr(sm, "service_state", lambda _name: state)
    assert sm.try_heal_service("starlight-ggml-tts") is False


def test_selection_change_during_probe_aborts_restart(target, monkeypatch):
    def state(_name):
        target["tts"]["base_url"] = "http://remote.fixture.invalid:9880"
        return "failed"
    monkeypatch.setattr(sm, "service_state", state)
    assert sm.try_heal_service("starlight-ggml-tts") is False


@pytest.mark.parametrize("result,expected", [(0, True), (5, False), ("timeout", False)])
def test_restart_uses_real_receipt_without_replay(target, monkeypatch, result, expected):
    probes = iter(["failed", "active"])
    monkeypatch.setattr(sm, "service_state", lambda _name: next(probes))
    def run(argv, **kwargs):
        target["commands"].append(argv)
        if result == "timeout":
            raise subprocess.TimeoutExpired(argv, 15)
        return SimpleNamespace(returncode=result, stdout="", stderr="")
    monkeypatch.setattr(sm.subprocess, "run", run)
    assert sm.try_heal_service("starlight-ggml-tts") is expected
    assert target["commands"] == [["systemctl", "--user", "restart", "starlight-ggml-tts"]]


def test_sysmon_never_reads_the_retired_engine_selector(target, monkeypatch):
    monkeypatch.setattr(sm, "open", lambda *_a, **_k: pytest.fail("Retired selector read"), raising=False)
    assert sm.active_tts_unit() == "starlight-ggml-tts"
