"""Signals are mocked and /proc is synthetic for project-owned GPU cleanup."""
from pathlib import Path
from types import SimpleNamespace
import os
import signal
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli import process_cleanup as cleanup


@pytest.fixture
def workers(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    proc = tmp_path / "proc"
    proc.mkdir()
    state = {"root": root, "proc": proc, "signals": [], "polls": [False, True], "pids": [], "inventory_code": 0}
    monkeypatch.setattr(cleanup, "PROC_ROOT", proc)
    monkeypatch.setattr(cleanup.subprocess, "run",
                        lambda *_a, **_k: SimpleNamespace(returncode=state["inventory_code"],
                            stdout="\n".join(map(str, state["pids"])), stderr=""))
    monkeypatch.setattr(cleanup.os, "pidfd_open", lambda pid, flags=0: 10000 + pid)
    real_close = os.close
    monkeypatch.setattr(cleanup.os, "close", lambda fd: None if fd >= 10000 else real_close(fd))
    monkeypatch.setattr(cleanup.select, "select",
                        lambda read, write, error, timeout: (read if state["polls"].pop(0) else [], [], []))
    monkeypatch.setattr(cleanup.signal, "pidfd_send_signal",
                        lambda fd, sig: state["signals"].append((fd - 10000, sig)))

    def add(pid=123, program="engines/tts/lite_server.py", *, executable="/usr/bin/python3.13",
            argv=None, cgroup="0::/user.slice/app.slice/fixture.scope", cwd=None):
        path = proc / str(pid); path.mkdir()
        (path / "exe").symlink_to(executable)
        (path / "cwd").symlink_to(cwd or root)
        (path / "cgroup").write_text(cgroup)
        arguments = argv or ["/usr/bin/python3.13", "-u", str(root / program)]
        (path / "cmdline").write_bytes(b"\0".join(x.encode() for x in arguments) + b"\0")
        state["pids"].append(pid)
        return path
    state["add"] = add
    return state


def test_owned_tts_worker_exit_is_verified(workers):
    workers["add"]()
    result = cleanup.cleanup_project_gpu_processes(workers["root"], tts_only=True)
    assert result["terminated"] == [{"pid": 123, "program": "engines/tts/lite_server.py"}]
    assert workers["signals"] == [(123, signal.SIGTERM)]
    assert result["unconfirmed"] == []


@pytest.mark.parametrize("kwargs", [
    {"program": "other/app.py"},
    {"executable": "/usr/bin/blender"},
    {"cgroup": "0::/user.slice/gsv-lite-tts.service"},
    {"program": "engines/asr/parakeet_asr_server.py"},
])
def test_tts_cleanup_leaves_unrelated_systemd_and_asr_workers(workers, kwargs):
    workers["add"](**kwargs)
    result = cleanup.cleanup_project_gpu_processes(workers["root"], tts_only=True)
    assert workers["signals"] == []
    assert result["terminated"] == [] and result["skipped"] == 1


def test_project_filename_as_an_argument_does_not_establish_ownership(workers):
    root = workers["root"]
    workers["add"](argv=["python3", "/other/consumer.py", str(root / "engines/tts/lite_server.py")])
    assert cleanup.cleanup_project_gpu_processes(root)["skipped"] == 1
    assert workers["signals"] == []


def test_inline_python_is_never_mistaken_for_project_entrypoint(workers):
    root = workers["root"]
    workers["add"](argv=["python3", "-c", str(root / "engines/tts/lite_server.py")])
    assert cleanup.cleanup_project_gpu_processes(root)["skipped"] == 1
    assert workers["signals"] == []


def test_relative_owned_script_is_resolved_against_process_cwd(workers):
    workers["add"](argv=["python3", "-u", "engines/tts/lite_server.py"])
    result = cleanup.cleanup_project_gpu_processes(workers["root"])
    assert len(result["terminated"]) == 1


def test_bundled_asr_module_requires_its_expected_working_directory(workers):
    root = workers["root"]
    (root / "engines").mkdir()
    workers["add"](argv=["python3", "-m", "asr_service.run"], cwd=root / "engines")
    result = cleanup.cleanup_project_gpu_processes(root)
    assert result["terminated"][0]["program"] == "engines/asr_service/run.py"


def test_arbitrary_asr_module_does_not_establish_project_ownership(workers):
    workers["add"](argv=["python3", "-m", "asr_service.run"])
    assert cleanup.cleanup_project_gpu_processes(workers["root"])["skipped"] == 1
    assert workers["signals"] == []


def test_escalation_uses_same_stable_handle_only_after_ownership_recheck(workers):
    workers["add"]()
    workers["polls"] = [False, False, True]
    result = cleanup.cleanup_project_gpu_processes(workers["root"])
    assert workers["signals"] == [(123, signal.SIGTERM), (123, signal.SIGKILL)]
    assert len(result["terminated"]) == 1


def test_exec_change_revokes_escalation_authority(workers, monkeypatch):
    process = workers["add"]()
    workers["polls"] = [False, False]
    def send(fd, sig):
        workers["signals"].append((fd - 10000, sig))
        (process / "cmdline").write_bytes(b"python3\0/other/application.py\0")
    monkeypatch.setattr(cleanup.signal, "pidfd_send_signal", send)
    result = cleanup.cleanup_project_gpu_processes(workers["root"])
    assert workers["signals"] == [(123, signal.SIGTERM)]
    assert result["unconfirmed"][0]["reason"] == "identity_changed"
    assert result["terminated"] == []


def test_unobserved_exit_is_not_claimed_as_killed(workers):
    workers["add"]()
    workers["polls"] = [False, False, False]
    result = cleanup.cleanup_project_gpu_processes(workers["root"])
    assert result["terminated"] == []
    assert result["unconfirmed"][0]["reason"] == "exit_unconfirmed"


def test_missing_pidfd_support_never_falls_back_to_pid_signal(workers, monkeypatch):
    workers["add"]()
    def unavailable(*_args):
        raise OSError("fixture pidfd unavailable")
    monkeypatch.setattr(cleanup.os, "pidfd_open", unavailable)
    monkeypatch.setattr(cleanup.os, "kill", lambda *_a: pytest.fail("PID-only signal"))
    result = cleanup.cleanup_project_gpu_processes(workers["root"])
    assert result["terminated"] == [] and workers["signals"] == []


def test_inventory_failure_is_reported_without_any_signals(workers):
    workers["inventory_code"] = 9
    result = cleanup.cleanup_project_gpu_processes(workers["root"])
    assert result["inventory_ok"] is False and workers["signals"] == []
