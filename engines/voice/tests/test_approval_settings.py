"""Persistent owner choices and real host approval semantics."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from desktop import access, terminal


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(access, "local_override", lambda: tmp_path / "old-override.json")


def test_choice_persists_for_a_fresh_process():
    access.set_mode("system")
    assert access.status()["full_system"]
    target = access.path()
    assert target.stat().st_mode & 0o077 == 0
    out = subprocess.run([sys.executable, "-c",
        "from desktop.access import mode; print(mode())"],
        env=os.environ.copy(), capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "system"
    access.set_mode("ask")
    assert access.status()["approval_required"]
    out = subprocess.run([sys.executable, "-c",
        "from desktop.access import mode; print(mode())"],
        env=os.environ.copy(), capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "ask"


def test_missing_or_legacy_preference_never_grants_host_execution():
    assert access.mode() == "full"
    assert not access.status()["full_system"]
    access.set_mode("full")
    assert access.mode() == "full"
    assert terminal.owner_script("printf legacy", local_owner=True)["kind"] == "approval"


def test_invalid_or_shared_preference_requires_approval(tmp_path):
    access.set_mode("system")
    access.path().chmod(0o644)
    assert access.mode() == "ask"
    access.set_mode("system")
    access.path().write_text("{invalid")
    assert access.mode() == "ask"
    access.path().unlink()
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"mode": "system"}))
    other.chmod(0o600)
    access.path().symlink_to(other)
    assert access.mode() == "ask"


def test_new_choice_retires_old_inode_bound_override():
    access.set_mode("full")
    target = access.path()
    info = target.stat()
    override = access.local_override()
    override.write_text(json.dumps({"mode": "system", "preference": str(target),
        "inode": info.st_ino, "mtime_ns": info.st_mtime_ns}))
    override.chmod(0o600)
    assert access.mode() == "system"
    access.set_mode("ask")
    assert access.mode() == "ask"
    access.set_mode("full")
    assert access.mode() == "full"


def test_full_selection_does_not_execute_existing_pending(monkeypatch):
    item = terminal.propose("printf pending", shell_review=True)
    monkeypatch.setattr(terminal, "run_host", lambda *a, **kw: pytest.fail("old request ran"))
    access.set_mode("system")
    assert terminal.pending() == [item]
    assert terminal.result_status(item["id"])["status"] == "awaiting_approval"


def test_host_script_uses_requested_real_directory(tmp_path):
    directory = tmp_path / "ordinary project"
    directory.mkdir()
    access.set_mode("system")
    result = terminal.owner_script("pwd; printf ordinary > marker.txt",
        local_owner=True, cwd=directory)
    assert result["status"] == "completed" and result["verified"]
    assert str(directory) in result["stdout"]
    assert (directory / "marker.txt").read_text() == "ordinary"
    assert not terminal.pending()


def test_ask_reviews_exact_cwd_and_rejects_replaced_directory(tmp_path):
    directory = tmp_path / "project"
    directory.mkdir()
    access.set_mode("ask")
    receipt = terminal.owner_script("printf hello > written.txt",
        local_owner=True, cwd=directory)
    assert receipt["kind"] == "approval" and receipt["cwd"] == str(directory)
    item, = terminal.pending()
    assert item["cwd_identity"]["inode"] == directory.stat().st_ino
    assert not (directory / "written.txt").exists()
    directory.rename(tmp_path / "original")
    directory.mkdir()
    with pytest.raises(ValueError, match="Working directory changed"):
        terminal.decide(item, True)
    assert not (directory / "written.txt").exists()


def test_approve_reports_real_failure_and_in_progress_receipt(monkeypatch):
    item = terminal.propose("exit 7", shell_review=True)
    run = terminal.run_host
    def observed(*args, **kwargs):
        assert terminal.result_status(item["id"])["status"] == "running"
        return run(*args, **kwargs)
    monkeypatch.setattr(terminal, "run_host", observed)
    receipt = terminal.decide(item, True)
    assert receipt["status"] == "failed" and receipt["returncode"] == 7
    assert terminal.result_status(item["id"])["status"] == "failed"
    with pytest.raises(FileNotFoundError):
        terminal.decide(item, True)
