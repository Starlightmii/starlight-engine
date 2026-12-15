"""Regression coverage for real desktop HTML launch and truthful evidence."""
from pathlib import Path
from types import SimpleNamespace
import pytest
from brain import workspace
from desktop import artifacts as A, native, browser

# Preserve the real policy while the ordinary fixture accelerates negative cases.
PRODUCTION_WINDOW_WAIT_SECONDS = A.WINDOW_WAIT_SECONDS


@pytest.fixture
def artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    workspace.write("clock.html", "<!doctype html><title>New Clock</title><p>12:34</p>")
    return workspace.path("clock.html")


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    monkeypatch.setenv("SECRET_TEST_TOKEN", "do-not-forward")
    monkeypatch.setattr(A.shutil, "which",
                        lambda name, **kw: "/usr/bin/" + name)
    now = [0.]
    monkeypatch.setattr(A.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(A.time, "sleep", lambda value: now.__setitem__(0, now[0] + value))
    monkeypatch.setattr(A, "WINDOW_WAIT_SECONDS", .5)
    calls = []
    def launch(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(wait=lambda **kw: 0)
    monkeypatch.setattr(A.subprocess, "Popen", launch)
    return calls


def window(address="0x22", title="New Clock - Google Chrome", cls="google-chrome"):
    return {"mapped": True, "address": address, "title": title,
            "class": cls, "initialClass": cls, "pid": 22}


def test_relative_file_uri_and_legacy_mount_resolve_same_file(artifact):
    assert A.resolve_file("clock.html") == artifact
    assert A.resolve_file(artifact.as_uri()) == artifact
    assert A.resolve_file("/workspace/clock.html") == artifact
    assert A.resolve_file("file:///workspace/clock.html") == artifact


def test_encoded_spaces_and_title_entities(artifact):
    renamed = artifact.with_name("new clock.html")
    artifact.rename(renamed)
    assert A.resolve_file(renamed.as_uri()) == renamed
    assert A._title(b"<title> New &amp; Real Clock </title>") == "New & Real Clock"


@pytest.mark.parametrize("value", ["file://other/clock.html", "file:///tmp/a%00.html",
                                   "https://example.com/clock.html", "clock.html\x00",
                                   "file:///tmp/clock.html?other=1"])
def test_nonlocal_or_invalid_file_values_are_rejected(value, artifact):
    with pytest.raises((ValueError, OSError)):
        A.resolve_file(value)


def test_missing_and_non_html_files_do_not_launch(artifact, desktop):
    missing = A.open_file("missing.html", "chrome")
    assert missing["error_code"] == "file_not_found"
    workspace.write("notes.txt", "hello")
    invalid = A.open_file(str(workspace.path("notes.txt")), "chrome")
    for result in (missing, invalid):
        assert result["status"] == "error" and result["stage"] == "preflight"
        assert not result["launched"] and not result["execution_started"]
        assert not result["verified"] and result["error_type"]
    assert desktop == []


@pytest.mark.parametrize("browser_name,launcher,window_class", [
    ("chrome", "google-chrome-stable", "google-chrome"),
    ("chromium", "chromium", "chromium"),
    ("firefox", "firefox", "firefox"),
])
def test_html_launch_uses_requested_browser_and_fresh_page_evidence(
        artifact, desktop, monkeypatch, browser_name, launcher, window_class):
    existing = window("0x11", cls=window_class)
    fresh = window(cls=window_class)
    snapshots = iter([[existing], [existing, fresh]])
    monkeypatch.setattr(A.applications, "_windows", lambda: next(snapshots))
    result = native.open_web("open", "clock.html", browser_name)
    assert result["status"] == "opened" and result["verified"]
    assert result["window_verified"] and result["page_title_verified"]
    assert result["path"] == str(artifact) and result["url"] == artifact.as_uri()
    assert result["window_address"] == "0x22"
    argv, kwargs = desktop[0]
    assert argv[:4] == ["/usr/bin/systemd-run", "--user", "--scope", "--quiet"]
    browser_args = ["/usr/bin/" + launcher, "--new-window"]
    if browser_name in ("chrome", "chromium"):
        browser_args += ["--no-first-run", "--no-default-browser-check"]
    browser_args.append(artifact.as_uri())
    assert argv[5:] == browser_args
    assert kwargs["start_new_session"] is True and "shell" not in kwargs
    assert "SECRET_TEST_TOKEN" not in kwargs["env"]


def test_existing_page_title_never_proves_new_launch(artifact, desktop, monkeypatch):
    monkeypatch.setattr(A.applications, "_windows", lambda: [window()])
    result = A.open_file("clock.html", "chrome")
    assert result["launched"] and not result["verified"]
    assert result["status"] == "launch_unconfirmed"
    assert len(desktop) == 1


@pytest.mark.parametrize("candidate", [window(title="Wrong Page - Google Chrome"),
                                       window(cls="firefox"), window(title=""),
                                       {**window(), "mapped": False}])
def test_wrong_page_or_browser_does_not_verify(candidate, artifact, desktop, monkeypatch):
    # Explicitly override the mapped value after constructing the fixture.
    if candidate.get("mapped") is False:
        candidate = dict(candidate, mapped=False)
    snapshots = [[], [candidate]]
    monkeypatch.setattr(A.applications, "_windows",
                        lambda: snapshots.pop(0) if len(snapshots) > 1 else snapshots[0])
    result = A.open_file("clock.html", "chrome")
    if candidate.get("mapped") and candidate.get("title") == "New Clock - Google Chrome" and candidate.get("class") == "google-chrome":
        pytest.fail("Invalid negative fixture")
    assert not result["verified"]


def test_titleless_artifact_uses_new_window_filename(artifact, desktop, monkeypatch):
    artifact.write_text("<p>Plain document</p>")
    snapshots = iter([[], [window(title="clock.html - Google Chrome")]])
    monkeypatch.setattr(A.applications, "_windows", lambda: next(snapshots))
    assert A.open_file("clock.html", "chrome")["verified"]


def test_new_window_without_baseline_cannot_verify(artifact, desktop, monkeypatch):
    monkeypatch.setattr(A.applications, "_windows", lambda: None)
    result = A.open_file("clock.html", "chrome")
    assert result["launched"] and not result["verified"]
    assert len(desktop) == 1


def test_file_change_during_launch_invalidates_evidence(artifact, desktop, monkeypatch):
    snapshots = [[], [window()]]
    def windows():
        if len(snapshots) == 1:
            artifact.write_text("<title>Different File</title>")
        return snapshots.pop(0)
    monkeypatch.setattr(A.applications, "_windows", windows)
    result = A.open_file("clock.html", "chrome")
    assert not result["verified"] and "changed" in result["message"]


def test_absent_gui_does_not_start_browser(artifact, desktop, monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    result = A.open_file("clock.html", "chrome")
    assert "No graphical" in result["error"] and not result["launched"]
    assert not desktop


def test_chrome_request_never_silently_uses_chromium(artifact, desktop, monkeypatch, tmp_path):
    monkeypatch.setattr(A.Path, "home", lambda: tmp_path / "empty-home")
    monkeypatch.setattr(A.shutil, "which",
                        lambda name, **kw: "/usr/bin/chromium" if name == "chromium" else None)
    result = A.open_file("clock.html", "chrome")
    assert result["error_code"] == "browser_not_found"
    assert result["stage"] == "preflight" and not result["launched"]
    assert not result["execution_started"] and not desktop


def test_launcher_error_is_not_opened(artifact, desktop, monkeypatch):
    monkeypatch.setattr(A.applications, "_windows", lambda: [])
    monkeypatch.setattr(A.subprocess, "Popen",
                        lambda *a, **kw: SimpleNamespace(wait=lambda **kw: 7))
    result = A.open_file("clock.html", "chrome")
    assert result["status"] == "failed" and result["returncode"] == 7
    assert not result["verified"] and result["launched"]
    assert result["execution_started"] and result["retry_original"] is False


def test_public_browser_still_rejects_files_and_private_urls(artifact):
    for value in (artifact.as_uri(), "http://127.0.0.1", "http://localhost"):
        with pytest.raises(ValueError):
            browser.normalize_url(value)
    assert not A.is_local_file("https://example.com/clock.html")
    assert not A.is_local_file("example.com/clock.html")
    assert A.is_local_file("clock.html")


def test_official_owner_local_chrome_is_discovered_without_system_install(monkeypatch, tmp_path):
    monkeypatch.setattr(A.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(A.shutil, "which", lambda *a, **kw: None)
    base = tmp_path / ".local/opt/google-chrome"
    version = base / "159.0.8154.58-1"
    version.mkdir(parents=True)
    launcher = version / "google-chrome"
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    (base / "current").symlink_to(version.name, target_is_directory=True)
    assert A._launcher("chrome") == str(base / "current/google-chrome")
    launcher.chmod(0o777)
    with pytest.raises(ValueError, match="not installed"):
        A._launcher("chrome")


@pytest.mark.parametrize("value,code", [
    ("data:text/html,<title>Clock</title>", "unsupported_target"),
    ("<html><title>Clock</title></html>", "unsupported_target"),
    ("javascript:alert(1)", "unsupported_target"),
    ("http://localhost:8000/clock.html", "invalid_url"),
    ("https://user:password@example.com", "invalid_url"),
    ("file://remote/clock.html", "invalid_file"),
    ("file:///tmp/a%00.html", "invalid_file"),
    ("", "invalid_target"),
    (None, "invalid_target"),
])
def test_native_preflight_returns_repairable_error_without_launch(value, code, artifact, desktop):
    result = native.open_web("open", value, "chrome")
    assert result["error_code"] == code, result
    assert result["stage"] == "preflight" and result["status"] == "error"
    assert not result["launched"] and not result["execution_started"] and not result["verified"]
    assert not desktop


def test_invalid_browser_returns_preflight_error_without_launch(artifact, desktop):
    result = native.open_web("open", "https://example.com", "not-a-browser")
    assert result["error_code"] == "invalid_browser" and not result["launched"]
    assert not desktop


def test_file_read_error_is_preflight_and_does_not_launch(artifact, desktop, monkeypatch):
    def denied(_path):
        raise PermissionError("file unreadable")
    monkeypatch.setattr(A, "_read_html", denied)
    result = A.open_file("clock.html", "chrome")
    assert result["stage"] == "preflight" and result["error_code"] == "file_unreadable"
    assert not result["launched"] and not desktop


def test_public_chrome_never_falls_back_to_chromium(desktop, monkeypatch, tmp_path):
    monkeypatch.setattr(A.Path, "home", lambda: tmp_path / "empty-home")
    monkeypatch.setattr(A.shutil, "which",
                        lambda name, **kw: "/usr/bin/chromium" if name == "chromium" else None)
    result = native.open_web("open", "https://example.com", "chrome")
    assert result["error_code"] == "browser_not_found" and not result["launched"]
    assert not desktop


def test_public_url_uses_official_owner_local_chrome(desktop, monkeypatch, tmp_path):
    monkeypatch.setattr(A.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(A.shutil, "which",
                        lambda name, **kw: "/usr/bin/chromium" if name == "chromium" else None)
    base = tmp_path / ".local/opt/google-chrome"
    version = base / "test-version"
    version.mkdir(parents=True)
    launcher = version / "google-chrome"
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    (base / "current").symlink_to(version.name, target_is_directory=True)
    result = native.open_web("open", "https://example.com", "Google Chrome")
    assert result["status"] == "opened_request" and result["launched"]
    assert result["execution_started"] and not result["verified"]
    assert desktop[0][0] == [str(base / "current/google-chrome"),
                             "--no-first-run", "--no-default-browser-check",
                             "https://example.com/"]


def test_post_launch_observation_error_remains_uncertain(artifact, desktop, monkeypatch):
    reads = []
    def windows():
        reads.append(True)
        if len(reads) > 1:
            raise RuntimeError("unexpected window observation failure")
        return []
    monkeypatch.setattr(A.applications, "_windows", windows)
    with pytest.raises(RuntimeError, match="unexpected window"):
        A.open_file("clock.html", "chrome")
    assert len(desktop) == 1


@pytest.mark.parametrize("target", ["artifact", "public"])
def test_post_launch_wait_error_is_not_classified_as_preflight(target, artifact, desktop, monkeypatch):
    monkeypatch.setattr(A.applications, "_windows", lambda: [])
    def broken_wait(**kwargs):
        raise OSError("unexpected wait failure after spawn")
    def started(argv, **kwargs):
        desktop.append((argv, kwargs))
        return SimpleNamespace(wait=broken_wait)
    monkeypatch.setattr(A.subprocess, "Popen", started)
    with pytest.raises(OSError, match="after spawn"):
        if target == "artifact":
            A.open_file("clock.html", "chrome")
        else:
            native.open_web("open", "https://example.com", "chrome")
    assert len(desktop) == 1



@pytest.mark.parametrize("delayed", ["window", "page-title"])
def test_slow_cold_browser_verifies_after_ten_seconds_without_relaunch(
        artifact, desktop, monkeypatch, delayed):
    monkeypatch.setattr(A, "WINDOW_WAIT_SECONDS", PRODUCTION_WINDOW_WAIT_SECONDS)
    existing = window("0x11", title="An earlier page - Google Chrome")
    observed_times = []

    def windows():
        elapsed = A.time.monotonic()
        observed_times.append(elapsed)
        if not desktop:
            return [existing]
        if elapsed < 12.0:
            if delayed == "window":
                return [existing]
            return [existing, window(title="Loading - Google Chrome")]
        return [existing, window()]

    monkeypatch.setattr(A.applications, "_windows", windows)
    result = A.open_file("clock.html", "chrome")
    assert result["status"] == "opened" and result["verified"]
    assert result["window_verified"] and result["page_title_verified"]
    assert result["window_address"] == "0x22" and result["pid"] == 22
    assert 10.0 < observed_times[-1] < PRODUCTION_WINDOW_WAIT_SECONDS
    assert len(desktop) == 1


def test_cold_browser_appearance_after_deadline_stays_unconfirmed(
        artifact, desktop, monkeypatch):
    monkeypatch.setattr(A, "WINDOW_WAIT_SECONDS", PRODUCTION_WINDOW_WAIT_SECONDS)
    observed_times = []

    def windows():
        elapsed = A.time.monotonic()
        observed_times.append(elapsed)
        return [window()] if elapsed > PRODUCTION_WINDOW_WAIT_SECONDS + 1 else []

    monkeypatch.setattr(A.applications, "_windows", windows)
    result = A.open_file("clock.html", "chrome")
    assert result["status"] == "launch_unconfirmed"
    assert result["launched"] and result["execution_started"]
    assert not result["verified"] and not result["window_verified"]
    assert not result["page_title_verified"]
    assert "duplicate" in result["message"].lower()
    assert observed_times[-1] < PRODUCTION_WINDOW_WAIT_SECONDS
    assert A.time.monotonic() >= PRODUCTION_WINDOW_WAIT_SECONDS
    assert len(desktop) == 1
