"""Synthetic current-session environment and launcher integration regressions."""
from collections import deque
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest
from desktop import applications as A, native, observer, session_environment as S

_REAL_READER = S._read_manager_environment


def clear_session(monkeypatch):
    for key in S._GUI_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_manager_parser_decodes_systemctl_quoting_without_shell_evaluation():
    raw = (
        "DISPLAY=:9\n"
        "WAYLAND_DISPLAY=$'wayland\\x2d9'\n"
        "XAUTHORITY=$'/tmp/a b/author\\'ity'\n"
        "DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/1000/bus'\n"
        "DESKTOP_SESSION=$'literal $(never-run)'\n"
        "SECRET_TEST_TOKEN=hidden\nPATH=/untrusted\nHOME=/other-owner\n"
    )
    assert S._parse_manager_environment(raw) == {
        "DISPLAY": ":9", "WAYLAND_DISPLAY": "wayland-9",
        "XAUTHORITY": "/tmp/a b/author'ity",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        "DESKTOP_SESSION": "literal $(never-run)",
    }


@pytest.mark.parametrize("raw", [
    "DISPLAY=$'unclosed", "DISPLAY=$'bad\\q'", "DISPLAY=$'bad\\nvalue'",
    "DISPLAY=$'bad\\x00value'", "DISPLAY=$'bad\\U00110000'",
    "DISPLAY=unquoted words",
])
def test_malformed_or_control_environment_value_is_ignored(raw):
    assert S._parse_manager_environment(raw + "\nWAYLAND_DISPLAY=wayland-ok") == {
        "WAYLAND_DISPLAY": "wayland-ok",
    }


def test_missing_startup_session_uses_current_manager_and_excludes_credentials(monkeypatch):
    clear_session(monkeypatch)
    monkeypatch.setenv("HOME", "/owner")
    monkeypatch.setenv("SECRET_TEST_TOKEN", "do-not-forward")
    monkeypatch.setattr(S, "_read_manager_environment", lambda: {
        "DISPLAY": ":9", "WAYLAND_DISPLAY": "wayland-9",
        "HYPRLAND_INSTANCE_SIGNATURE": "new-session",
        "XDG_RUNTIME_DIR": "/run/user/1000", "SECRET_TEST_TOKEN": "also-hidden",
    })
    env = A._env()
    assert env["DISPLAY"] == ":9" and env["WAYLAND_DISPLAY"] == "wayland-9"
    assert env["HYPRLAND_INSTANCE_SIGNATURE"] == "new-session"
    assert env["HOME"] == "/owner" and env["PATH"] == "/usr/bin:/bin"
    assert "SECRET_TEST_TOKEN" not in env


def test_new_session_replaces_old_display_and_authority_as_a_group(monkeypatch):
    clear_session(monkeypatch)
    monkeypatch.setenv("DISPLAY", ":old")
    monkeypatch.setenv("XAUTHORITY", "/old/authority")
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "old-session")
    monkeypatch.setattr(S, "_read_manager_environment", lambda: {
        "WAYLAND_DISPLAY": "wayland-new", "HYPRLAND_INSTANCE_SIGNATURE": "new-session",
    })
    env = S.environment()
    assert env["WAYLAND_DISPLAY"] == "wayland-new"
    assert env["HYPRLAND_INSTANCE_SIGNATURE"] == "new-session"
    assert "DISPLAY" not in env and "XAUTHORITY" not in env


def test_manager_cache_is_bounded_and_returns_independent_snapshots(monkeypatch):
    clear_session(monkeypatch)
    now, calls = [10.0], []
    monkeypatch.setattr(S.time, "monotonic", lambda: now[0])
    def read():
        calls.append(now[0])
        return {"WAYLAND_DISPLAY": "wayland-" + str(len(calls))}
    monkeypatch.setattr(S, "_read_manager_environment", read)
    first = S.environment()
    first["WAYLAND_DISPLAY"] = "tampered"
    assert S.environment()["WAYLAND_DISPLAY"] == "wayland-1"
    assert len(calls) == 1
    now[0] += S.CACHE_SECONDS + .01
    assert S.environment()["WAYLAND_DISPLAY"] == "wayland-2"
    assert len(calls) == 2


def test_failed_refresh_drops_cached_gui_and_falls_back_to_startup(monkeypatch):
    clear_session(monkeypatch)
    monkeypatch.setenv("DISPLAY", ":startup")
    now, responses = [10.0], iter([{"DISPLAY": ":manager"}, None])
    monkeypatch.setattr(S.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(S, "_read_manager_environment", lambda: next(responses))
    assert S.environment()["DISPLAY"] == ":manager"
    now[0] += S.CACHE_SECONDS + .01
    assert S.environment()["DISPLAY"] == ":startup"


def test_reader_uses_only_bounded_readonly_systemctl_and_safe_bootstrap(monkeypatch):
    monkeypatch.setenv("SECRET_TEST_TOKEN", "do-not-forward")
    monkeypatch.setattr(S, "_read_manager_environment", _REAL_READER)
    seen = []
    def run(argv, **options):
        seen.append((argv, options))
        return SimpleNamespace(returncode=0, stdout="DISPLAY=$':9'\nSECRET_TEST_TOKEN=hidden\n")
    monkeypatch.setattr(S.subprocess, "run", run)
    assert S._read_manager_environment() == {"DISPLAY": ":9"}
    argv, options = seen[0]
    assert argv == ["/usr/bin/systemctl", "--user", "show-environment"]
    assert options["timeout"] == S.QUERY_TIMEOUT
    assert options["stdin"] is subprocess.DEVNULL
    assert "shell" not in options and "SECRET_TEST_TOKEN" not in options["env"]


@pytest.mark.parametrize("failure", ["nonzero", "timeout", "missing", "oversized"])
def test_reader_failures_are_bounded_and_do_not_leak_manager_output(monkeypatch, failure):
    monkeypatch.setattr(S, "_read_manager_environment", _REAL_READER)
    def run(argv, **options):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, options["timeout"])
        if failure == "missing":
            raise FileNotFoundError("systemctl")
        return SimpleNamespace(returncode=1 if failure == "nonzero" else 0,
                               stdout="x" * (S.MAX_OUTPUT + 1))
    monkeypatch.setattr(S.subprocess, "run", run)
    assert S._read_manager_environment() is None


def test_windows_uses_refreshed_signature_and_same_environment(monkeypatch):
    clear_session(monkeypatch)
    monkeypatch.setattr(S, "_read_manager_environment", lambda: {
        "WAYLAND_DISPLAY": "wayland-new", "HYPRLAND_INSTANCE_SIGNATURE": "current",
    })
    monkeypatch.setattr(A.Path, "is_file", lambda self: True)
    seen = []
    def run(argv, **options):
        seen.append((argv, options))
        return SimpleNamespace(stdout='[{"mapped": true, "class": "test"}]')
    monkeypatch.setattr(A.subprocess, "run", run)
    assert A._windows() == [{"mapped": True, "class": "test"}]
    assert seen[0][0] == ["/usr/bin/hyprctl", "-j", "clients"]
    assert seen[0][1]["env"]["HYPRLAND_INSTANCE_SIGNATURE"] == "current"
    assert seen[0][1]["env"]["WAYLAND_DISPLAY"] == "wayland-new"


def test_application_launch_accepts_current_session_without_startup_display(monkeypatch):
    clear_session(monkeypatch)
    monkeypatch.setattr(S, "_read_manager_environment", lambda: {"WAYLAND_DISPLAY": "wayland-new"})
    app = A.App("fixture", "Fixture", "", Path("/usr/share/applications/fixture.desktop"),
                ("fixture",), ("fixture",))
    monkeypatch.setattr(A, "installed", lambda: [app])
    monkeypatch.setattr(A, "_trusted", lambda path: True)
    monkeypatch.setattr(A.Path, "is_file", lambda self: True)
    windows = iter([[], [{"mapped": True, "class": "fixture", "pid": 123}]])
    monkeypatch.setattr(A, "_windows", lambda: next(windows))
    seen = []
    def run(argv, **options):
        seen.append(options["env"])
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(A.subprocess, "run", run)
    assert A.launch("fixture")["window_verified"]
    assert seen[0]["WAYLAND_DISPLAY"] == "wayland-new"


def test_observer_reconnect_uses_current_session_without_opening_socket(monkeypatch):
    clear_session(monkeypatch)
    monkeypatch.setattr(S, "_read_manager_environment", lambda: {
        "XDG_RUNTIME_DIR": "/run/user/1000", "HYPRLAND_INSTANCE_SIGNATURE": "current",
    })
    stopped, paths = [False], []
    monkeypatch.setattr(observer, "_STOP", SimpleNamespace(
        is_set=lambda: stopped[0], wait=lambda delay: stopped.__setitem__(0, True)))
    monkeypatch.setattr(observer, "_EVENTS", deque(maxlen=16))
    monkeypatch.setattr(observer, "enabled_path", lambda: SimpleNamespace(is_file=lambda: True))
    class Socket:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def settimeout(self, seconds):
            assert seconds == .5
        def connect(self, path):
            paths.append(path)
            raise OSError("synthetic unavailable socket")
    monkeypatch.setattr(observer.socket, "socket", lambda *args: Socket())
    observer._serve()
    assert paths == ["/run/user/1000/hypr/current/.socket2.sock"]
    assert not observer._CONNECTED


def test_native_terminal_forwards_current_session_without_real_process(monkeypatch):
    clear_session(monkeypatch)
    monkeypatch.setattr(S, "_read_manager_environment", lambda: {"WAYLAND_DISPLAY": "wayland-new"})
    monkeypatch.setattr(native.shutil, "which", lambda name: "/usr/bin/" + name)
    seen = []
    def spawn(argv, **options):
        seen.append(options["env"])
        return SimpleNamespace(wait=lambda **kw: 0)
    monkeypatch.setattr(native.subprocess, "Popen", spawn)
    monkeypatch.setattr(A, "_windows", lambda: [{
        "mapped": True, "class": "starlight-terminal-clock",
    }])
    assert native.terminal_program("tty-clock")["window_verified"]
    assert seen[0]["WAYLAND_DISPLAY"] == "wayland-new"
