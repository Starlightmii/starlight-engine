"""Synthetic terminal startup failures; no real desktop process is opened."""
import io
from pathlib import Path
from types import SimpleNamespace
import pytest
from desktop import programs as P


@pytest.fixture
def desktop(monkeypatch):
    clock, calls = [0.0], []
    monkeypatch.setattr(P.access, "mode", lambda: "system")
    monkeypatch.setattr(P.shutil, "which", lambda name: "/usr/bin/kitty")
    monkeypatch.setattr(P.applications, "_env",
                        lambda: {"PATH": "/usr/bin:/bin", "WAYLAND_DISPLAY": "wayland-test"})
    monkeypatch.setattr(P.applications, "_windows", lambda: [])
    monkeypatch.setattr(P.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(P.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(P, "WINDOW_WAIT_SECONDS", .4)

    def install(returncode=1, stderr=b""):
        process = SimpleNamespace(pid=4567, returncode=returncode, stderr=io.BytesIO(stderr),
                                  poll=lambda: returncode, wait=lambda: returncode,
                                  terminate=lambda: None)
        def spawn(argv, **options):
            calls.append((argv, options))
            # Emulate the child observer: it writes "started" to the
            # status file named after the starlight-child-observer token.
            if "starlight-child-observer" in argv:
                status = Path(argv[argv.index("starlight-child-observer") + 1])
                status.write_text("started\n", encoding="ascii")
            return process
        monkeypatch.setattr(P.subprocess, "Popen", spawn)
        return process
    return {"clock": clock, "calls": calls, "install": install}


def test_missing_current_display_is_preflight_failure(monkeypatch, tmp_path, desktop):
    monkeypatch.setattr(P.applications, "_env", lambda: {"PATH": "/usr/bin:/bin"})
    monkeypatch.setattr(P.subprocess, "Popen", lambda *a, **k: pytest.fail("no display must not spawn"))
    result = P.launch("python3 custom.py", owner=True, cwd=str(tmp_path))
    assert result["stage"] == "preflight"
    assert result["error_code"] == "desktop_session_unavailable"
    assert result["execution_started"] is False and result["launched"] is False


def test_wayland_failure_exposes_actual_bounded_stderr(tmp_path, desktop):
    failure = b"[glfw error 65544]: Wayland: Failed to connect to display\nGLFW initialization failed\n"
    desktop["install"](returncode=1, stderr=failure)
    result = P.launch("python3 custom.py", owner=True, cwd=str(tmp_path))
    assert result["status"] == "failed" and result["returncode"] == 1
    assert result["stage"] == "startup" and result["error_code"] == "terminal_startup_failed"
    assert "Wayland: Failed to connect to display" in result["stderr"]
    assert "GLFW initialization failed" in result["error"]
    assert result["execution_started"] and not result["verified"]
    assert result["retry_original"] is False and len(desktop["calls"]) == 1


def test_zero_exit_handoff_waits_for_its_own_window(monkeypatch, tmp_path, desktop):
    monkeypatch.setattr(P, "STARTUP_GRACE_SECONDS", .1)
    desktop["install"](returncode=0)
    def windows():
        if desktop["clock"][0] < .2:
            return []
        argv = desktop["calls"][0][0]
        return [{"mapped": True, "class": argv[argv.index("--class") + 1],
                 "address": "0x123", "pid": 4570}]
    monkeypatch.setattr(P.applications, "_windows", windows)
    result = P.launch("python3 custom.py", owner=True, cwd=str(tmp_path))
    assert result["status"] == "opened" and result["window_verified"]
    assert result["command_finished"] is False
    assert desktop["clock"][0] >= .2 and len(desktop["calls"]) == 1


def test_zero_exit_without_window_is_unconfirmed_not_success(tmp_path, desktop):
    desktop["install"](returncode=0)
    result = P.launch("python3 custom.py", owner=True, cwd=str(tmp_path))
    assert result["status"] == "launch_unconfirmed" and result["returncode"] == 0
    assert not result["verified"] and result["command_finished"] is False
    assert len(desktop["calls"]) == 1


def test_stderr_tail_does_not_grow_without_bound(tmp_path, desktop):
    desktop["install"](returncode=1, stderr=b"x" * (P.STDERR_LIMIT * 4) + b"END")
    result = P.launch("python3 custom.py", owner=True, cwd=str(tmp_path))
    assert len(result["stderr"]) == P.STDERR_LIMIT
    assert result["stderr"].endswith("END") and result["stderr_truncated"]
    assert len(desktop["calls"]) == 1


def test_spawn_error_is_distinct_from_launched_failure(monkeypatch, tmp_path, desktop):
    def fail(*args, **kwargs):
        raise PermissionError("test-only spawn denial")
    monkeypatch.setattr(P.subprocess, "Popen", fail)
    result = P.launch("python3 custom.py", owner=True, cwd=str(tmp_path))
    assert result["stage"] == "spawn" and result["error_type"] == "PermissionError"
    assert result["error_code"] == "terminal_spawn_failed"
    assert not result["launched"] and not result["execution_started"]
