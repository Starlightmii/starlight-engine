"""CPU-only system care: parsers, bounded scans, allowlisted cleanup, truth."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from desktop import system_care


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    data_root = tmp_path / "data"
    data_root.mkdir()
    monkeypatch.setattr(system_care, "DATA_ROOT", data_root)
    from canvas import handoff
    monkeypatch.setattr(
        handoff, "push_markdown",
        lambda *a, **k: {"status": "error", "verified": False,
                         "error": "Canvas unavailable (ConnectionRefusedError)"})
    yield


def proc(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def write_lock(tmp_path):
    root = tmp_path / "starlight"
    root.mkdir(parents=True, exist_ok=True)
    (root / "wake_lock.json").write_text(json.dumps({"locked": True}))


def make_file(path, content=b"x", mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_parse_size_journal_and_sensors_helpers():
    assert system_care.parse_size_bytes("23.2M") == int(round(23.2 * 1024 ** 2))
    assert system_care.parse_size_bytes("0B") == 0
    assert system_care.parse_size_bytes("1.5 GiB") == int(round(1.5 * 1024 ** 3))
    assert system_care.parse_size_bytes("512") == 512
    assert system_care.parse_size_bytes("2K") == 2048
    for bad in ("", None, "abc", "M"):
        assert system_care.parse_size_bytes(bad) is None

    assert system_care.parse_journal_usage(
        "Archived and active journals take up 23.2M in the file system.") == int(round(23.2 * 1024 ** 2))
    assert system_care.parse_journal_usage(
        "Archived and active journals take up 1.5G in the file system.") == int(round(1.5 * 1024 ** 3))
    assert system_care.parse_journal_usage(
        "Archived and active journals take up 0B in the file system.") == 0
    assert system_care.parse_journal_usage("unparseable") is None

    payload = json.dumps({
        "coretemp": {
            "Package id 0": {"temp1_input": 45.2, "temp1_max": 100.0},
            "Core 0": {"temp2_input": 43.1},
        },
        "nvme": {"Composite": {"temp1_input": 38.9}},
    })
    parsed = system_care.parse_sensors_json(payload)
    assert parsed["available"] is True
    assert len(parsed["readings"]) == 3
    assert parsed["hottest"]["celsius"] == 45.2
    assert any("coretemp" in r["sensor"] and "temp1_input" in r["sensor"]
               for r in parsed["readings"])
    assert any(r["sensor"].startswith("nvme") and r["celsius"] == 38.9
               for r in parsed["readings"])
    assert system_care.parse_sensors_json("")["available"] is False
    assert system_care.parse_sensors_json("not json")["available"] is False
    assert system_care.parse_sensors_json('{"core": {"temp1_input": 1}}')["available"] is True
    no_temps = system_care.parse_sensors_json('{"core": {"fan1_input": 1200}}')
    assert no_temps["available"] is False and "no temperature" in no_temps["error"]


def test_run_never_uses_shell_and_maps_failures(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return proc("ok")

    monkeypatch.setattr(system_care.subprocess, "run", fake_run)
    assert system_care._run(["journalctl", "--disk-usage"], timeout=2.5).stdout == "ok"
    assert seen["argv"] == ["journalctl", "--disk-usage"]
    assert "shell" not in seen["kwargs"] or seen["kwargs"]["shell"] is False
    assert seen["kwargs"]["timeout"] == 2.5

    for error, expected in [
        (FileNotFoundError(), "journalctl is not installed"),
        (PermissionError(), "Permission denied running journalctl"),
        (subprocess.TimeoutExpired("journalctl", 2.5), "journalctl timed out after 2.5s"),
    ]:
        def raise_error(*a, _error=error, **k):
            raise _error

        monkeypatch.setattr(system_care.subprocess, "run", raise_error)
        with pytest.raises(RuntimeError) as caught:
            system_care._run(["journalctl"], timeout=2.5)
        assert expected in str(caught.value)


def test_mocked_probes_report_real_measurements_and_errors(monkeypatch):
    monkeypatch.setattr(system_care.shutil, "which",
                        lambda name: f"/usr/bin/{name}" if name == "nvidia-smi" else None)
    monkeypatch.setattr(system_care, "_run", lambda argv, **k: proc(
        "NVIDIA GeForce RTX 4090, 37, 4100, 24564, 62\n"))
    gpu = system_care._probe_gpu()
    assert gpu["available"] is True
    card = gpu["gpus"][0]
    assert card["name"] == "NVIDIA GeForce RTX 4090"
    assert card["utilization_percent"] == 37.0
    assert card["memory_used_mib"] == 4100.0
    assert card["memory_percent"] == pytest.approx(16.7)
    assert card["temperature_c"] == 62.0

    monkeypatch.setattr(system_care.shutil, "which", lambda name: None)
    assert system_care._probe_gpu()["available"] is False
    assert system_care._probe_sensors()["available"] is False

    monkeypatch.setattr(system_care.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(system_care, "_run", lambda argv, **k: proc("", "driver error", 1))
    failed = system_care._probe_gpu()
    assert failed["available"] is False and "driver error" in failed["error"]

    # Logs probe: journal disk usage and dry-run pacman candidates.
    monkeypatch.setattr(system_care.shutil, "which",
                        lambda name: f"/usr/bin/{name}" if name in ("journalctl", "paccache") else None)

    def logs_run(argv, **k):
        if argv[0] == "journalctl":
            return proc("Archived and active journals take up 23.2M in the file system.")
        if argv[0] == "paccache":
            return proc("==> no candidate packages found for pruning\n")
        raise AssertionError(argv)

    monkeypatch.setattr(system_care, "_run", logs_run)
    logs = system_care._probe_logs()
    assert logs["available"] is True
    assert logs["journal_bytes"] == int(round(23.2 * 1024 ** 2))
    assert logs["pacman_candidates"] == 0 and logs["notes"] == []

    def candidate_run(argv, **k):
        if argv[0] == "journalctl":
            return proc("Archived and active journals take up 1.0M in the file system.")
        return proc("==> 2 packages will be removed\nlinux 1\nfirefox 2\n")

    monkeypatch.setattr(system_care, "_run", candidate_run)
    logs = system_care._probe_logs()
    assert logs["pacman_candidates"] == 2

    monkeypatch.setattr(system_care.shutil, "which", lambda name: None)
    missing = system_care._probe_logs()
    assert missing["available"] is False
    assert any("not installed" in note for note in missing["notes"])
    assert any("not available" in note for note in missing["notes"])

    # Sensors probe returns parsed data and captures errors.
    monkeypatch.setattr(system_care.shutil, "which", lambda name: "/usr/bin/sensors")
    monkeypatch.setattr(system_care, "_run", lambda argv, **k: proc(
        json.dumps({"coretemp": {"Package id 0": {"temp1_input": 61.0}}})))
    sensors = system_care._probe_sensors()
    assert sensors["available"] is True and sensors["hottest"]["celsius"] == 61.0
    monkeypatch.setattr(system_care, "_run", lambda argv, **k: proc("", "denied", 1))
    assert system_care._probe_sensors()["available"] is False


def test_system_deep_scan_scopes_reports_and_failures(monkeypatch):
    def good_cpu():
        return {"available": True, "percent": 12.5, "logical_cpus": 16}

    def good_mem():
        return {"available": True, "percent": 40.0, "used_bytes": 4 * 1024 ** 3,
                "total_bytes": 10 * 1024 ** 3}

    def good_disk():
        return {"available": True, "percent": 55.0, "free_bytes": 45 * 1024 ** 3}

    def good_gpu():
        return {"available": True, "gpus": [{
            "name": "RTX", "utilization_percent": 7.0, "memory_percent": 20.0,
            "temperature_c": 48.0}]}

    def good_logs():
        return {"available": True, "journal_bytes": 23 * 1024 ** 2,
                "pacman_candidates": 0, "notes": []}

    def good_sensors():
        return {"available": True, "readings": [], "hottest": {
            "sensor": "coretemp / Package id 0 / temp1_input", "celsius": 51.0}}

    monkeypatch.setattr(system_care, "_PROBES", {
        "cpu": good_cpu, "memory": good_mem, "disk": good_disk,
        "gpu": good_gpu, "logs": good_logs, "sensors": good_sensors,
    })
    quick = system_care.system_deep_scan("quick")
    assert quick["status"] == "completed" and quick["verified"] is True
    assert set(quick["data"]["probes"]) == {"cpu", "memory", "disk", "gpu"}
    assert quick["data"]["report_markdown"].startswith("# Starlight system care scan (quick)")
    assert "CPU: 12.5%" in quick["data"]["report_markdown"]
    assert "Memory: 40.0%" in quick["data"]["report_markdown"]
    assert "VRAM 20.0%" in quick["data"]["report_markdown"]
    assert "Journal:" not in quick["data"]["report_markdown"]
    assert "System scan:" in quick["message"] and "CPU 12.5%" in quick["spoken_summary"]
    assert len(quick["data"]["report_markdown"]) <= system_care.MAX_REPORT_CHARS

    full = system_care.system_deep_scan("full")
    assert full["status"] == "completed"
    assert set(full["data"]["probes"]) == {"cpu", "memory", "disk", "gpu", "logs", "sensors"}
    report = full["data"]["report_markdown"]
    assert "Scanned at" in report and "Journal:" in report
    assert "Pacman cache candidates" in report and "hottest coretemp" in report
    assert "journal" in full["spoken_summary"] and "hottest sensor 51.0 C" in full["spoken_summary"]

    for bad_scope in ("", "everything", None, 3):
        failed = system_care.system_deep_scan(bad_scope)
        assert failed["status"] == "error" and failed["verified"] is False

    # One probe exception is isolated; remaining telemetry still completes.
    def boom():
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(system_care, "_PROBES", {
        "cpu": boom, "memory": good_mem, "disk": good_disk, "gpu": good_gpu,
        "logs": good_logs, "sensors": good_sensors,
    })
    partial = system_care.system_deep_scan("quick")
    assert partial["status"] == "completed" and partial["verified"] is True
    assert partial["data"]["probes"]["cpu"]["available"] is False
    assert "RuntimeError: probe exploded" in partial["data"]["probes"]["cpu"]["error"]
    assert "CPU: unavailable" in partial["data"]["report_markdown"]

    # All probes unavailable is an error with no invented success.
    monkeypatch.setattr(system_care, "_PROBES", {
        name: (lambda: {"available": False, "error": "no data"})
        for name in ("cpu", "memory", "disk", "gpu", "logs", "sensors")
    })
    none = system_care.system_deep_scan("quick")
    assert none["status"] == "error" and none["verified"] is False
    assert "No scan probe succeeded" in none["error"]


def test_clean_temp_dry_run_allowlist_age_filtering_and_targets(tmp_path):
    now = 2_000_000_000
    data = system_care.DATA_ROOT
    old_log = make_file(data / "logs" / "old.log", b"0123456789", now - 10 * 86400)
    new_log = make_file(data / "logs" / "new.log", b"fresh", now - 86400)
    logs_sub_old = make_file(data / "logs" / "sub" / "old2.log", b"1234567", now - 9 * 86400)
    fresh_sub = make_file(data / "logs" / "sub" / "fresh.log", b"n", now - 60)
    gitkeep = make_file(data / "logs" / ".gitkeep", b"keep", now - 10 * 86400)
    outside = make_file(tmp_path / "outside.txt", b"outside", now - 10 * 86400)
    link = data / "logs" / "link.log"
    link.symlink_to(outside)
    cache_old = make_file(data / "cache" / "old.bin", b"12345", now - 2 * 86400)
    cache_new = make_file(data / "cache" / "fresh.bin", b"new", now - 60)
    audio_old = make_file(data / "audio_cache" / "old.wav", b"abc", now - 2 * 86400)
    audio_keep = make_file(data / "audio_cache" / ".gitkeep", b"", now - 2 * 86400)
    unrelated = make_file(data / "other" / "old.bin", b"not listed", now - 10 * 86400)

    preview = system_care.clean_temp(now=now)
    assert preview["status"] == "completed" and preview["verified"] is True
    assert preview["data"]["dry_run"] is True and preview["data"]["deleted"] is False
    assert preview["data"]["requires_confirmation"] is True
    assert preview["data"]["file_count"] == 4
    assert preview["data"]["total_bytes"] == 10 + 7 + 5 + 3
    assert preview["data"]["total_human"].endswith("B")
    categories = {c["category"]: c for c in preview["data"]["categories"]}
    assert list(categories) == ["starlight-logs", "starlight-cache", "starlight-audio-cache"]
    assert categories["starlight-logs"]["file_count"] == 2
    assert categories["starlight-logs"]["bytes"] == 17
    assert categories["starlight-logs"]["max_age_seconds"] == system_care.LOG_MAX_AGE
    assert categories["starlight-cache"]["file_count"] == 1
    assert categories["starlight-audio-cache"]["file_count"] == 1
    assert categories["starlight-audio-cache"]["examples"] == [str(audio_old)]
    assert all("files" not in c for c in preview["data"]["categories"])
    # Nothing is deleted by a dry run.
    for path in (old_log, new_log, logs_sub_old, fresh_sub, gitkeep,
                 cache_old, cache_new, audio_old, audio_keep, unrelated, outside):
        assert path.exists()
    assert link.is_symlink() and outside.exists()

    only_logs = system_care.clean_temp(dry_run=True, targets=["starlight-logs"], now=now)
    assert only_logs["data"]["file_count"] == 2 and only_logs["data"]["total_bytes"] == 17
    alias_string = system_care.clean_temp(dry_run=True, targets="logs", now=now)
    assert alias_string["data"]["file_count"] == 2
    deduped = system_care.clean_temp(dry_run=True, targets=["logs", "starlight-logs"], now=now)
    assert deduped["data"]["file_count"] == 2
    absolute = system_care.clean_temp(dry_run=True, targets=[str(data / "cache")], now=now)
    assert absolute["data"]["file_count"] == 1

    for bad_targets in ([], ["unknown"], [123], [" "], 42):
        failed = system_care.clean_temp(dry_run=True, targets=bad_targets, now=now)
        assert failed["status"] == "error" and failed["verified"] is False
    # A path outside the allowlist is refused even if it exists.
    outside_target = system_care.clean_temp(dry_run=True, targets=[str(tmp_path / "outside.txt")], now=now)
    assert outside_target["status"] == "error" and outside_target["data"].get("blocked") is True
    assert outside.exists()


@pytest.mark.parametrize("target", [
    "pacman -Scc", "pacman -Sc", "/tmp", "/tmp/", "/tmp/foo", "~/.cache",
    "/home/starlight/.cache", "/run/user/1000/bus", "a.sock", "huggingface",
    "hf_hub", "onnx", "torch", "pytorch", "shader", "mesa", "nvidia",
    "pip cache", "npm cache", "yarn cache", "uv cache", "docker", "podman",
])
def test_hard_blockers_are_refused(target):
    assert system_care.classify_blocker(target)
    result = system_care.clean_temp(dry_run=True, targets=[target])
    assert result["status"] == "error" and result["verified"] is False
    assert result["data"]["blocked"] is True
    assert result["error"]


def test_hard_blocker_details_and_allowlisted_classify_none():
    assert "pacman" in system_care.classify_blocker("pacman -Scc").lower()
    assert "/tmp" in system_care.classify_blocker("/tmp/foo")
    assert "cache" in system_care.classify_blocker("~/.cache").lower()
    assert system_care.classify_blocker("starlight-cache") is None
    assert system_care.classify_blocker("starlight-logs") is None
    assert system_care.classify_blocker("") == "Empty cleanup target."


def test_clean_temp_requires_approval_and_verifies_deletion(tmp_path):
    now = 2_000_000_000
    data = system_care.DATA_ROOT
    old_cache = make_file(data / "cache" / "old.bin", b"12345", now - 2 * 86400)
    fresh_cache = make_file(data / "cache" / "fresh.bin", b"abc", now - 60)
    old_log = make_file(data / "logs" / "old.log", b"keep", now - 30 * 86400)

    refused = system_care.clean_temp(dry_run=False, targets=["starlight-cache"],
                                     approved=False, now=now)
    assert refused["status"] == "error" and refused["verified"] is False
    assert refused["data"]["approval_required"] is True
    assert refused["data"]["deleted"] is False
    assert old_cache.exists()

    # A dry-run request with approval=True is still only a preview.
    preview = system_care.clean_temp(dry_run=True, targets=["starlight-cache"],
                                     approved=True, now=now)
    assert preview["status"] == "completed" and preview["data"]["deleted"] is False
    assert old_cache.exists()

    deleted = system_care.clean_temp(dry_run=False, targets=["starlight-cache"],
                                     approved=True, now=now)
    assert deleted["status"] == "completed" and deleted["verified"] is True
    assert deleted["data"]["deleted"] is True and deleted["data"]["approved"] is True
    assert deleted["data"]["deleted_files"] == 1
    assert deleted["data"]["deleted_bytes"] == 5
    assert deleted["data"]["deleted_examples"] == [str(old_cache)]
    assert deleted["data"]["failed"] == [] and deleted["data"]["failed_count"] == 0
    assert deleted["data"]["remaining_old_files"] == 0
    assert not old_cache.exists()
    assert fresh_cache.exists()
    assert old_log.exists()  # outside the selected target


def test_clean_temp_partial_failure_is_reported_truthfully(monkeypatch):
    now = 2_000_000_000
    data = system_care.DATA_ROOT
    good = make_file(data / "cache" / "good.bin", b"123456", now - 2 * 86400)
    bad = make_file(data / "cache" / "bad.bin", b"1234", now - 2 * 86400)

    original_unlink = Path.unlink

    def flaky_unlink(self, *args, **kwargs):
        if self.name == "bad.bin":
            raise PermissionError("cannot delete bad.bin")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    result = system_care.clean_temp(dry_run=False, targets=["starlight-cache"],
                                    approved=True, now=now)
    assert result["status"] == "error" and result["verified"] is False
    assert result["data"]["deleted"] is True
    assert result["data"]["deleted_files"] == 1
    assert result["data"]["deleted_bytes"] == 6
    assert result["data"]["failed_count"] == 1
    assert result["data"]["failed"][0]["path"] == str(bad)
    assert result["data"]["remaining_old_files"] == 1
    assert "failed" in result["error"].lower()
    assert not good.exists() and bad.exists()


def test_dispatch_scan_clean_unsupported_and_wake_lock(monkeypatch, tmp_path):
    calls = []

    def fake_scan(scope="quick", **kwargs):
        calls.append(scope)
        return {"status": "completed", "verified": True, "data": {"scope": scope}}

    monkeypatch.setattr(system_care, "system_deep_scan", fake_scan)
    assert system_care.dispatch({"action": "scan"})["data"]["scope"] == "quick"
    assert system_care.dispatch({"action": "scan", "scope": "full"})["data"]["scope"] == "full"
    assert calls == ["quick", "full"]

    assert system_care.dispatch("not-a-dict")["status"] == "error"
    assert system_care.dispatch({"action": "cleanup"})["status"] == "error"

    now = 2_000_000_000
    data = system_care.DATA_ROOT
    old = make_file(data / "cache" / "old.bin", b"123", now - 2 * 86400)
    preview = system_care.dispatch({"action": "clean"})
    assert preview["status"] == "completed" and preview["data"]["dry_run"] is True
    assert old.exists()

    unapproved = system_care.dispatch({"action": "clean", "confirm": True})
    assert unapproved["status"] == "error" and unapproved["data"]["approval_required"] is True
    assert old.exists()

    # Use a very old file so the real-clock dispatch path is deterministic.
    old2 = make_file(data / "cache" / "ancient.bin", b"abc", 1)
    approved = system_care.dispatch({"action": "clean", "confirm": True,
                                     "targets": ["starlight-cache"]}, approved=True)
    assert approved["status"] == "completed" and approved["verified"] is True
    assert approved["data"]["deleted"] is True and approved["data"]["deleted_files"] == 1
    assert not old2.exists()

    write_lock(tmp_path)
    never = []
    monkeypatch.setattr(system_care, "system_deep_scan",
                        lambda *a, **k: never.append(1) or {})
    locked = system_care.dispatch({"action": "scan"})
    assert locked["status"] == "skipped" and locked["verified"] is False
    assert "locked" in locked["message"].lower()
    assert never == []
