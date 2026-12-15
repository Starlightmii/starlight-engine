"""Owner Full browser primitives with disposable pages, never user profiles."""
import hashlib
import json
import time
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from desktop import browser


@pytest.mark.parametrize("target", [
    "missing.html", "file://remote-host/not-local.html",
    "data:text/html,<p>inline</p>", "javascript:alert(1)", "http://localhost:99999/",
])
def test_full_bad_target_fails_before_browser_launch(tmp_path, monkeypatch, target):
    session = browser.FullManagedBrowser()
    monkeypatch.setattr(session, "start", lambda: pytest.fail("Preflight must not launch"))
    result = session.action("open", target, cwd=str(tmp_path))
    assert result["status"] == "error"
    assert result["stage"] == "preflight"
    assert result["execution_started"] is False
    assert result["verified"] is False
    assert result["environment"] == "host"
    assert result["separate_profile"] is True


def test_full_missing_cwd_and_directory_target_fail_preflight(tmp_path, monkeypatch):
    session = browser.FullManagedBrowser()
    monkeypatch.setattr(session, "start", lambda: pytest.fail("Preflight must not launch"))
    result = session.action("open", "missing.html", cwd=str(tmp_path / "absent"))
    assert result["execution_started"] is False
    directory = tmp_path / "directory.html"
    directory.mkdir()
    result = session.action("open", str(directory), cwd=str(tmp_path))
    assert result["status"] == "error"
    assert result["stage"] == "preflight"


def test_full_evaluate_validates_before_dispatch(tmp_path, monkeypatch):
    session = browser.FullManagedBrowser()
    monkeypatch.setattr(session, "evaluate", lambda _: pytest.fail("Preflight must not evaluate"))
    for expression in ("", "x" * (browser.EVALUATE_CHARS + 1)):
        result = session.action("evaluate", expression, cwd=str(tmp_path))
        assert result["stage"] == "preflight"
        assert result["execution_started"] is False
    result = session.action("evaluate", "document.title", cwd=str(tmp_path))
    assert "Open a page" in result["error"]
    assert result["execution_started"] is False


def test_public_mode_keeps_evaluate_and_local_targets_unavailable():
    with pytest.raises(ValueError, match="Unsupported"):
        browser.canonical_verb("evaluate")
    assert browser.canonical_verb("evaluate", full_system=True) == "evaluate"
    assert "error" in browser.execute_result("evaluate", "document.title")
    assert "error" in browser.execute_result("open", "file:///tmp/not-a-public-page.html")
    with pytest.raises(ValueError):
        browser.normalize_url("http://127.0.0.1:8000/")


def test_full_worker_busy_never_queues_or_replaces_action(monkeypatch, tmp_path):
    future = Future()
    monkeypatch.setattr(browser, "_inflight", future)
    monkeypatch.setattr(browser._full_session, "action",
                        lambda *a, **k: pytest.fail("A busy worker must not queue another action"))
    result = browser.execute_result("open", "http://localhost:8000/",
                                    full_system=True, cwd=str(tmp_path))
    assert result["error_code"] == "browser_busy"
    assert result["execution_started"] is False
    assert result["retry_original"] is False
    assert browser._inflight is future
    assert not future.done()
    future.cancel()


def test_full_policy_is_not_a_truthy_model_string(tmp_path):
    result = browser.execute_result("open", "http://localhost/", full_system="true", cwd=str(tmp_path))
    assert result["error_code"] == "browser_policy"
    assert result["execution_started"] is False


@pytest.fixture
def full_browser(monkeypatch, tmp_path):
    session = browser.FullManagedBrowser(headless=True)
    if not session.available():
        pytest.skip("Google Chrome and Playwright are required for the actual browser fixture")
    monkeypatch.setattr(browser, "_full_session", session)

    def call(action, value=""):
        return browser.execute_result(action, value, full_system=True, cwd=str(tmp_path))
    yield session, call
    result = call("close")
    assert result["status"] == "closed"


def test_full_actual_local_file_dom_async_result_exception_and_sandbox(full_browser, tmp_path):
    session, call = full_browser
    path = tmp_path / "fixture with spaces.html"
    path.write_text("<title>Owner Full fixture</title><p id='value'>initial</p>")
    result = call("open", path.name)
    assert result["status"] == "opened", result
    assert result["path"] == str(path)
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["browser"] == "chrome"
    assert result["environment"] == "host"
    assert result["separate_profile"] is True
    assert result["url"] == path.as_uri()

    result = call("evaluate", "({text: document.querySelector('#value').textContent, title:document.title})")
    assert result["result"] == {"text": "initial", "title": "Owner Full fixture"}
    assert result["status"] == "evaluated"
    assert result["execution_started"] is True

    result = call("evaluate", "async () => { await new Promise(resolve => setTimeout(resolve, 25)); return {ok:true}; }")
    assert result["result"] == {"ok": True}
    result = call("evaluate", "() => { document.querySelector('#value').textContent='changed'; return document.querySelector('#value').textContent; }")
    assert result["result"] == "changed"
    result = call("evaluate", "() => { throw new Error('fixture JavaScript error'); }")
    assert result["error_code"] == "javascript_exception"
    assert "fixture JavaScript error" in result["error"]
    assert result["execution_started"] is True
    assert result["verified"] is False
    assert result["stage"] == "evaluation"

    result = call("evaluate", "'x'.repeat(12000)")
    assert result["truncated"] is True
    assert result["result"]["original_characters"] == 12002
    assert len(json.dumps(result).encode()) < 18000

    def inspect_flags():
        cdp = session.context.new_cdp_session(session.page)
        try:
            return cdp.send("Browser.getBrowserCommandLine")["arguments"]
        finally:
            cdp.detach()
    args = browser._pool.submit(inspect_flags).result(timeout=10)
    assert not any(arg.split("=", 1)[0] in {
        "--no-sandbox", "--disable-setuid-sandbox",
        "--disable-seccomp-filter-sandbox", "--disable-namespace-sandbox",
    } for arg in args)
    profiles = [arg.split("=", 1)[1] for arg in args if arg.startswith("--user-data-dir=")]
    assert len(profiles) == 1 and "playwright" in profiles[0]
    assert call("open", path.as_uri())["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_full_actual_localhost_redirect_and_post_use_normal_browser_network(full_browser):
    _, call = full_browser
    posts = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/page")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<title>Local application fixture</title><p>ready</p>")
        def do_POST(self):
            posts.append(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"saved fixture")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        result = call("open", url + "/redirect")
        assert result["status"] == "opened", result
        assert result["url"] == url + "/page"
        result = call("evaluate", "async () => (await fetch('/echo', {method:'POST',body:'owned fixture'})).text()")
        assert result["result"] == "saved fixture", result
        assert posts == [b"owned fixture"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("expression,property_name", [
    ("() => { window.syncProbe=(window.syncProbe||0)+1; while(true){} }", "syncProbe"),
    ("() => { window.asyncProbe=(window.asyncProbe||0)+1; return new Promise(()=>{}); }", "asyncProbe"),
])
def test_full_actual_sync_and_promise_timeout_are_bounded_and_never_replayed(
        full_browser, tmp_path, monkeypatch, expression, property_name):
    session, call = full_browser
    path = tmp_path / "timeout-fixture.html"
    path.write_text("<title>Timeout fixture</title><p>owned disposable page</p>")
    assert call("open", str(path))["verified"] is True
    original_browser = session.browser
    monkeypatch.setattr(browser, "EVALUATE_TIMEOUT_MS", 400)
    begin = time.monotonic()
    with pytest.raises(browser.BrowserExecutionUncertain) as caught:
        call("evaluate", expression)
    assert time.monotonic() - begin < 8
    assert caught.value.execution_uncertain is True
    assert caught.value.execution_started is True
    assert caught.value.retry_original is False
    assert session.browser is original_browser
    # Read the aftermath, never rerun the expression that timed out.
    aftermath = call("evaluate", "window." + property_name)
    detail = {"cause":repr(caught.value.__cause__),"error_code":caught.value.error_code,
              "elapsed":round(time.monotonic()-begin,3),"aftermath":aftermath}
    print("DISPOSABLE_TIMEOUT_DETAIL", json.dumps(detail))
    assert aftermath["result"] == 1, detail
    assert caught.value.error_code == "browser_evaluation_timeout", detail


@pytest.mark.parametrize("error,elapsed,expected", [
    ("Protocol error (Runtime.evaluate): Internal error", 649, "browser_evaluation_transport"),
    ("Protocol error (Runtime.evaluate): Internal error", 650, "browser_evaluation_timeout"),
    ("Target closed", 900, "browser_evaluation_transport"),
])
def test_cdp_internal_error_is_timeout_only_after_observed_deadline(error, elapsed, expected):
    assert browser._evaluation_failure_code(error, elapsed, 650) == expected
