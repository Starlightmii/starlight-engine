"""Open generated HTML in the owner's real desktop browser.

The caller owns approval. This helper does not change profiles, security flags,
or the separate public-only managed browser. A successful launcher is not proof
that the page opened: page evidence comes from a new compositor window.
"""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
from urllib.parse import unquote, urlsplit
import uuid

from . import applications

MAX_HTML_BYTES = 16 * 1024 * 1024
BROWSERS = {
    "chrome": ("google-chrome-stable", "google-chrome"),
    "chromium": ("chromium",),
    "firefox": ("firefox",),
}
BROWSER_ALIASES = {"google chrome": "chrome", "google-chrome": "chrome",
                   "google-chrome-stable": "chrome", "default": ""}
WINDOW_WAIT_SECONDS = 30.0


def is_local_file(value):
    if not isinstance(value, str):
        return False
    value = value.strip()
    if value.lower().startswith("file:"):
        return True
    if "://" in value:
        return False
    if value.startswith(("/", "~/", "./", "../")):
        return True
    # A generated workspace-relative HTML filename is not a public hostname.
    if Path(value).suffix.lower() not in (".html", ".htm"):
        return False
    if "/" not in value or "." not in value.split("/", 1)[0]:
        return True
    try:
        from brain import workspace
        return workspace.path(value).is_file()
    except (OSError, ValueError):
        return False


def resolve_file(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError("Provide an existing local HTML path or file URL")
    value = value.strip()
    if any(ord(char) < 32 for char in value):
        raise ValueError("Control characters are not allowed in a file path")
    if value.lower().startswith("file:"):
        parsed = urlsplit(value)
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise ValueError("Only a local file URL is supported")
        if parsed.query:
            raise ValueError("A local HTML file URL cannot have a query")
        value = unquote(parsed.path)
    elif "://" in value:
        raise ValueError("Provide a local HTML path, not a remote URL")
    if "\x00" in value or any(ord(char) < 32 for char in value):
        raise ValueError("Invalid local file path")
    from brain import workspace
    if value == "/workspace" or value.startswith("/workspace/"):
        # /workspace was the model-facing alias, never a host mount point.
        selected = workspace.path(value.removeprefix("/workspace/"), missing=True)
    else:
        candidate = Path(value).expanduser()
        selected = candidate if candidate.is_absolute() else workspace.path(value, missing=True)
    selected = selected.resolve(strict=True)
    info = selected.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("The browser target must be a regular HTML file")
    if selected.suffix.lower() not in (".html", ".htm"):
        raise ValueError("This artifact opener supports HTML files (.html or .htm)")
    if info.st_size > MAX_HTML_BYTES:
        raise ValueError("The HTML file exceeds the 16 MiB artifact limit")
    return selected


class _Title(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag.casefold() == "title":
            self.inside = True

    def handle_endtag(self, tag):
        if tag.casefold() == "title":
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.parts.append(data[:512])


def _title(data):
    parser = _Title()
    parser.feed(data[:262144].decode("utf-8", "replace"))
    return " ".join("".join(parser.parts).split())[:240]


def _browser_name(name):
    value = " ".join(str(name).strip().lower().split())
    value = BROWSER_ALIASES.get(value, value)
    if value and value not in BROWSERS:
        raise ValueError("Choose chrome, chromium, firefox, or the default browser")
    return value


def _launcher(browser):
    candidates = BROWSERS.get(browser, ("xdg-open",))
    for candidate in candidates:
        executable = shutil.which(candidate, path="/usr/bin:/bin")
        if executable:
            return executable
    if browser == "chrome":
        # Official Google package may be installed for the owner without sudo.
        # Use only the known app directory, never a model-supplied executable.
        base = Path.home() / ".local/opt/google-chrome"
        candidate = base / "current/google-chrome"
        try:
            resolved = candidate.resolve(strict=True)
            info = resolved.stat()
            if (base.resolve() in resolved.parents and stat.S_ISREG(info.st_mode)
                    and info.st_uid == os.getuid() and not info.st_mode & 0o022
                    and os.access(resolved, os.X_OK)):
                return str(candidate)
        except OSError:
            pass
    raise ValueError("The requested desktop browser is not installed" if browser
                     else "No default desktop browser launcher is installed")


def _matches_browser(window, browser):
    classes = {str(window.get(key, "")).lower()
               for key in ("class", "initialClass")}
    if browser == "chrome":
        return any(name == "google-chrome" or name.startswith("google-chrome-")
                   for name in classes)
    if browser == "chromium":
        return any(name == "chromium" or name.startswith("chromium-")
                   for name in classes)
    if browser == "firefox":
        return any(name == "firefox" or name.startswith("firefox-")
                   for name in classes)
    return any(_matches_browser(window, choice) for choice in BROWSERS)


def _page_window(windows, before_addresses, expected_title, filename, browser):
    if windows is None:
        return None
    targets = [expected_title] if expected_title else [filename]
    for window in windows:
        if not isinstance(window, dict) or not window.get("mapped"):
            continue
        address = window.get("address")
        if not address or address in before_addresses or not _matches_browser(window, browser):
            continue
        observed = " ".join(str(window.get("title", "")).split())
        # Chrome/Firefox append a browser name; don't accept a substring from
        # some unrelated pre-existing tab or a generic browser window.
        if any(observed == target or observed.startswith(target + " - ")
               or observed.startswith(target + " — ") for target in targets):
            return window
    return None


def _read_html(path):
    with path.open("rb") as source:
        data = source.read(MAX_HTML_BYTES + 1)
    if len(data) > MAX_HTML_BYTES:
        raise ValueError("The HTML file changed and exceeds the artifact limit")
    return data


def _preflight_error(error, code, **details):
    return {"status": "error", "error": str(error)[:240],
            "error_type": type(error).__name__, "error_code": code,
            "stage": "preflight", "launched": False, "execution_started": False,
            "verified": False, **details}


def open_file(value, browser=""):
    """Launch one existing local HTML file; return bounded observed evidence."""
    try:
        path = resolve_file(value)
    except (ValueError, OSError) as exc:
        code = "file_not_found" if isinstance(exc, FileNotFoundError) else "invalid_file"
        return _preflight_error(exc, code, artifact=True)
    try:
        browser = _browser_name(browser)
    except ValueError as exc:
        return _preflight_error(exc, "invalid_browser", artifact=True, path=str(path))
    try:
        executable = _launcher(browser)
    except ValueError as exc:
        return _preflight_error(exc, "browser_not_found", artifact=True,
                                path=str(path), browser=browser or "default")
    env = applications._env()
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return _preflight_error(ValueError("No graphical desktop session is available"),
                                "desktop_unavailable", artifact=True, path=str(path))
    try:
        data = _read_html(path)
    except (ValueError, OSError) as exc:
        return _preflight_error(exc, "file_unreadable", artifact=True, path=str(path))
    digest = hashlib.sha256(data).hexdigest()
    title = _title(data)
    url = path.as_uri()
    before = applications._windows()
    before_addresses = {row.get("address") for row in before or []
                        if isinstance(row, dict)}
    argv = [executable]
    if browser in ("chrome", "chromium", "firefox"):
        argv.append("--new-window")
    if browser in ("chrome", "chromium"):
        argv.extend(("--no-first-run", "--no-default-browser-check"))
    argv.append(url)
    runner = shutil.which("systemd-run", path="/usr/bin:/bin")
    if runner:
        argv = [runner, "--user", "--scope", "--quiet",
                "--unit=starlight-artifact-" + uuid.uuid4().hex[:12], *argv]
    result = {"path": str(path), "url": url, "sha256": digest,
              "browser": browser or "default", "application":
                  {"chrome": "Google Chrome", "chromium": "Chromium",
                   "firefox": "Firefox"}.get(browser, "Desktop browser"),
              "artifact": True, "launched": False, "execution_started": False,
              "window_verified": False, "page_title_verified": False, "verified": False}
    try:
        process = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
    except OSError as exc:
        return {**result, "error": "Could not start the desktop browser (" +
                type(exc).__name__ + ")", "error_type": type(exc).__name__,
                "error_code": "browser_start_failed", "stage": "dispatch", "status": "failed"}
    result.update(launched=True, execution_started=True)
    # Only launch creation is a known no-execution failure. Any unexpected
    # wait/window-observation error after this point must remain uncertain.
    try:
        code = process.wait(timeout=.35)
        if code:
            return {**result, "error": "The desktop browser rejected the file request; inspect the desktop before another launch",
                    "returncode": code, "stage": "launch", "retry_original": False,
                    "error_code": "browser_launch_failed", "status": "failed"}
    except subprocess.TimeoutExpired:
        pass
    # A missing baseline cannot establish which window is new.
    until = time.monotonic() + WINDOW_WAIT_SECONDS if before is not None else 0
    while time.monotonic() < until:
        window = _page_window(applications._windows(), before_addresses,
                              title, path.name, browser)
        if window is not None:
            try:
                unchanged = hashlib.sha256(_read_html(path)).hexdigest() == digest
            except (OSError, ValueError):
                unchanged = False
            if not unchanged:
                return {**result, "status": "launch_unconfirmed",
                        "message": "The HTML file changed during launch; the displayed version is unverified. Do not launch a duplicate."}
            return {**result, "status": "opened", "verified": True,
                    "window_verified": True, "page_title_verified": True,
                    "pid": window.get("pid"), "window_address": window.get("address"),
                    "evidence": "new_browser_window_with_artifact_title",
                    "message": "The HTML artifact is open in a new desktop browser window with its matching page title. Page functionality was not tested; do not open a duplicate."}
        time.sleep(.15)
    return {**result, "status": "launch_unconfirmed",
            "message": "The browser launch was requested, but the artifact's new page window could not be verified. Do not claim it opened or launch a duplicate."}
