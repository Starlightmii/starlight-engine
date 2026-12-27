"""CLI service controls against an isolated unit manager; no live host actions."""
from pathlib import Path
from types import SimpleNamespace
import json
import os
import shlex
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cli.switchboard import Switchboard


class UnitManager:
    def __init__(self, board):
        self.units = {}
        self.actions = []
        self.commands = []
        self.failures = {}
        self.after = {}
        for name, info in board.services.items():
            self.add(board._service_unit(name))
            if info["type"] == "timer":
                self.add(name + ".service")

    def add(self, name, **updates):
        self.units[name] = {
            "LoadState": "loaded", "ActiveState": "inactive", "SubState": "dead",
            "UnitFileState": "disabled", "FragmentPath": "/fixture/" + name,
            "Type": "simple", "Result": "success", "ExecMainStatus": "0",
            **updates,
        }

    def run(self, command, timeout=10):
        self.commands.append(command)
        argv = shlex.split(command)
        assert argv[:2] == ["systemctl", "--user"], command
        action, unit = argv[2:4]
        if action == "show":
            state = self.units.get(unit, {"LoadState": "not-found", "ActiveState": "inactive"})
            return "\n".join(f"{k}={v}" for k, v in state.items()), "", 0
        if action == "is-active":
            state = self.units.get(unit, {}).get("ActiveState", "unknown")
            return state, "", 0 if state == "active" else 3
        self.actions.append((action, unit))
        if (action, unit) in self.failures:
            return self.failures[action, unit]
        state = self.units[unit]
        if action == "start":
            state.update(ActiveState="active", SubState="running")
        elif action == "stop":
            state.update(ActiveState="inactive", SubState="dead")
        elif action in ("enable", "disable"):
            state["UnitFileState"] = "enabled" if action == "enable" else "disabled"
        elif action == "reset-failed":
            state["ActiveState"] = "inactive"
        else:
            pytest.fail("Unexpected action " + action)
        state.update(self.after.get((action, unit), {}))
        return "", "", 0


@pytest.fixture
def manager(monkeypatch):
    board = Switchboard()
    manager = UnitManager(board)
    monkeypatch.setattr(board, "_run", manager.run)
    monkeypatch.setattr(board, "_write_tts_mode", lambda _mode: pytest.fail("Unmocked mode write"))
    monkeypatch.setattr(board, "_kill_stray_gpu_procs", lambda **_k: pytest.fail("Unmocked process cleanup"))
    return board, manager


def test_timer_status_uses_scheduler_unit(manager):
    board, fake = manager
    fake.units["moonlight-guardian.timer"]["ActiveState"] = "active"
    assert board._service_status("moonlight-guardian")["active"] == "active"
    assert ".timer" in fake.commands[0]


@pytest.mark.parametrize("method,action", [("start", "start"), ("stop", "stop"),
                                            ("enable", "enable"), ("disable", "disable")])
def test_control_rejection_is_not_success(manager, capsys, method, action):
    board, fake = manager
    unit = "starlight-ggml-tts.service"
    fake.units[unit]["ActiveState"] = "active" if method == "stop" else "inactive"
    fake.failures[action, unit] = ("", "Operation not permitted", 7)
    assert getattr(board, method)("starlight-ggml-tts") == 1
    assert "✓" not in capsys.readouterr().out
    assert fake.actions.count((action, unit)) == 1


@pytest.mark.parametrize("method", ["start", "stop", "enable", "disable"])
def test_control_timeout_is_uncertain_and_not_replayed(manager, method):
    board, fake = manager
    unit = "starlight-ggml-tts.service"
    fake.units[unit]["ActiveState"] = "active" if method == "stop" else "inactive"
    fake.failures[method, unit] = ("", "TIMEOUT", -1)
    assert getattr(board, method)("starlight-ggml-tts") == 4
    assert fake.actions == [(method, unit)]


def test_failed_stop_prevents_restart(manager):
    board, fake = manager
    fake.units["starlight-ggml-tts.service"]["ActiveState"] = "active"
    fake.failures["stop", "starlight-ggml-tts.service"] = ("", "rejected", 1)
    assert board.restart("starlight-ggml-tts") == 1
    assert fake.actions == [("stop", "starlight-ggml-tts.service")]


def test_dependency_failure_blocks_parent_and_is_not_repeated_in_all(manager):
    board, fake = manager
    fake.failures["start", "starlight-ggml-tts.service"] = ("", "failed", 1)
    assert board.start("all") == 1
    assert fake.actions.count(("start", "starlight-ggml-tts.service")) == 1
    assert ("start", "starlight-voice-loop.service") not in fake.actions
    assert ("start", "starlight-asr.service") not in fake.actions


def test_timer_stop_disarms_scheduler_before_running_job(manager):
    board, fake = manager
    for unit in ("moonlight-guardian.timer", "moonlight-guardian.service"):
        fake.units[unit]["ActiveState"] = "active"
    assert board.stop("moonlight-guardian") == 0
    assert fake.actions == [("stop", "moonlight-guardian.timer"), ("stop", "moonlight-guardian.service")]


def test_stop_all_stops_timers_before_models(manager):
    board, fake = manager
    board.services = {n: board.services[n] for n in ("starlight-ggml-tts", "moonlight-guardian")}
    for unit in fake.units.values():
        unit["ActiveState"] = "active"
    assert board.stop("all") == 0
    assert fake.actions == [("stop", "moonlight-guardian.timer"),
                            ("stop", "moonlight-guardian.service"), ("stop", "starlight-ggml-tts.service")]


def test_missing_optional_unit_is_skipped_but_manager_outage_is_not(manager):
    board, fake = manager
    assert board._stop_unit("missing.service") == 0
    fake.units["missing.service"] = {}
    assert board._stop_unit("missing.service") == 1


@pytest.mark.parametrize("after,code", [
    ({"ActiveState": "activating"}, 3),
    ({"ActiveState": "failed"}, 1),
    ({"ActiveState": "inactive", "Type": "oneshot", "Result": "success", "ExecMainStatus": "0"}, 0),
    ({"ActiveState": "inactive", "Type": "oneshot", "Result": "exit-code", "ExecMainStatus": "5"}, 1),
])
def test_start_checks_observed_outcome(manager, after, code):
    board, fake = manager
    fake.after["start", "starlight-ggml-tts.service"] = after
    assert board.start("starlight-ggml-tts") == code


@pytest.mark.parametrize("method", ["enable", "disable"])
def test_timer_enable_disable_targets_timer(manager, method):
    board, fake = manager
    assert getattr(board, method)("moonlight-guardian") == 0
    assert fake.actions == [(method, "moonlight-guardian.timer")]


def test_enable_static_unit_does_not_promise_boot_start(manager):
    board, fake = manager
    fake.after["enable", "starlight-ggml-tts.service"] = {"UnitFileState": "static"}
    assert board.enable("starlight-ggml-tts") == 3


def test_restart_failed_does_not_touch_loading_services(manager):
    board, fake = manager
    fake.units["starlight-asr.service"]["ActiveState"] = "activating"
    assert board.restart_failed() == 0
    assert fake.actions == []


def test_restart_failed_checks_timer_jobs_and_reports_failure(manager):
    board, fake = manager
    fake.units["moonlight-guardian.service"]["ActiveState"] = "failed"
    fake.failures["start", "moonlight-guardian.service"] = ("", "failed", 1)
    assert board.restart_failed() == 1
    assert fake.actions == [("reset-failed", "moonlight-guardian.service"),
                            ("start", "moonlight-guardian.service")]


def test_partial_local_off_reports_armed_restarter(manager):
    board, fake = manager
    fake.units["moonlight-guardian.timer"]["ActiveState"] = "active"
    assert board.power_off() == 3
    assert ("stop", "moonlight-guardian.timer") not in fake.actions


@pytest.mark.parametrize("flags,expected", [
    ([], dict(full=True, stop_pi_telegram=False)),
    (["--all"], dict(full=True, stop_pi_telegram=True)),
    (["--partial"], dict(full=False, stop_pi_telegram=False)),
])
def test_cli_off_disarms_restarters_by_default(monkeypatch, flags, expected):
    import cli.switchboard as module
    calls = []

    class FakeBoard:
        def power_off(self, **kwargs):
            calls.append(kwargs)
            return 0

    monkeypatch.setattr(module, "Switchboard", FakeBoard)
    monkeypatch.setattr(sys, "argv", ["starlight", "off", *flags])
    assert module.main() == 0
    assert calls == [expected]


def test_tts_off_only_cleans_tts_and_preserves_stop_failure(manager, monkeypatch, capsys):
    board, fake = manager
    modes, cleanups = [], []
    monkeypatch.setattr(board, "_write_tts_mode", modes.append)
    monkeypatch.setattr(board, "_kill_stray_gpu_procs",
        lambda **kw: cleanups.append(kw) or {"inventory_ok": True, "terminated": [], "unconfirmed": [], "skipped": 0})
    fake.units["starlight-ggml-tts.service"]["ActiveState"] = "active"
    fake.failures["stop", "starlight-ggml-tts.service"] = ("", "failed", 1)
    assert board.tts_power("off") == 1
    assert modes == ["off"] and cleanups == [{"tts_only": True}]
    assert "Pocket" not in capsys.readouterr().out


def test_tts_on_rejects_false_health_without_arming_guardians(manager, monkeypatch):
    import cli.switchboard as module
    board, fake = manager
    fake.units["starlight-ggml-tts.service"]["ActiveState"] = "active"
    real_run = board._run
    monkeypatch.setattr(board, "_run",
                        lambda cmd, timeout=10: ('{"ok":false}', "", 0) if cmd.startswith("curl ") else real_run(cmd, timeout))
    times = iter([0, 0, 60, 60])
    monkeypatch.setattr(module.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    assert board.tts_power("on") == 3
    assert fake.actions == []


@pytest.mark.parametrize("command", ["start", "stop", "restart", "enable", "disable"])
def test_installed_launcher_propagates_unit_manager_failure(tmp_path, command):
    launcher = Path.home() / ".local/bin/starlight"
    if not launcher.exists() or launcher.resolve() != (ROOT / "bin/starlight").resolve():
        launcher = ROOT / "bin/starlight"
    bindir = tmp_path / "bin"; bindir.mkdir()
    log = tmp_path / "calls.jsonl"
    helper = bindir / "systemctl"
    helper.write_text("#!" + sys.executable + "\n" + r'''
import json, os, sys
with open(os.environ["STARLIGHT_UNIT_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if "show" in sys.argv:
    print("LoadState=loaded\nActiveState=" + ("active" if os.environ["STARLIGHT_UNIT_COMMAND"] in ("stop", "restart") else "inactive"))
    print("UnitFileState=disabled\nFragmentPath=/fixture/unit\nType=simple\nResult=success\nExecMainStatus=0")
    raise SystemExit(0)
print("Operation not permitted", file=sys.stderr)
raise SystemExit(7)
''')
    helper.chmod(0o755)
    env = {"PATH": str(bindir) + os.pathsep + os.environ["PATH"], "HOME": str(tmp_path),
           "XDG_CONFIG_HOME": str(tmp_path / "config"), "STARLIGHT_PYTHON": sys.executable,
           "STARLIGHT_UNIT_LOG": str(log), "STARLIGHT_UNIT_COMMAND": command}
    result = subprocess.run([str(launcher), command, "starlight-ggml-tts"], cwd=tmp_path,
                            env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode == 1, result.stdout + result.stderr
    actions = [json.loads(line) for line in log.read_text().splitlines()]
    mutations = [a for a in actions if "show" not in a]
    assert len(mutations) == 1
    assert "Operation not permitted" in result.stdout
