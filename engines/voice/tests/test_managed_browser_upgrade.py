"""Managed Chromium integration with disposable, deterministic pages only."""
from html import escape

import pytest
from desktop import actions, browser
from brain import universal


@pytest.mark.parametrize("alias,canonical,value", [
    ("navigate", "open", "https://example.com/A"),
    ("go_back", "back", ""),
    ("history forward", "forward", ""),
    ("new_tab", "new tab", "https://example.com/A"),
    ("switch tabs", "tab", "2"),
    ("close_tab", "close tab", "2"),
])
def test_direct_and_model_route_browser_aliases(alias, canonical, value):
    cmd = f"browser {alias} {value}".strip()
    assert actions.parse_request(cmd) == ("browser", canonical, value)
    args = universal.canonical_args("browser", {"action": alias, "value": value})
    assert args == {"action": canonical, **({"value": value} if value else {})}


def test_unknown_browser_tool_stays_unsupported(tmp_path):
    with pytest.raises(ValueError, match="Unsupported tool action"):
        universal.execute("browser", {"action": "evaluate JavaScript"}, tmp_path, "moonlight", approved=True)


def test_structured_failure_never_returns_browser_success(tmp_path, monkeypatch):
    monkeypatch.setattr(universal._TLS, "meta", {}, raising=False)
    assert "error" in universal.execute(
        "browser", {"action": "navigate", "value": "file:///etc/passwd"},
        tmp_path, "moonlight", approved=True)
    assert "error" in browser.execute_result("search", "a" * 301)


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_nonread_requests_are_blocked(method):
    from types import SimpleNamespace
    class Route:
        request = SimpleNamespace(method=method, url="https://example.com/")
        blocked = False
        def abort(self):
            self.blocked = True
        def continue_(self):
            pytest.fail("Non-read network requests are not allowed")
    r = Route()
    browser.ManagedBrowser()._route(r)
    assert r.blocked


def test_voice_tool_history_and_tabs_in_real_disposable_chromium(monkeypatch, tmp_path):
    from urllib.parse import parse_qs, urlsplit

    session = browser.ManagedBrowser(headless=True)
    if not session.available():
        pytest.skip("Chromium and Playwright required for browser entry point test")
    body_long = "Alpha " * 155 + "Second text part marker " + "Omega " * 160
    def fixture_route(route):
        u = urlsplit(route.request.url)
        assert route.request.method in ("GET", "HEAD")
        if u.hostname == "duckduckgo.com":
            query = parse_qs(u.query).get("q", [""])[0]
            page = "<title>Search fixture</title><p>"+escape(query)+"</p>"
            page += '<a href="https://example.com/start">Open test result</a>'
            status = 200
        elif u.hostname == "example.com":
            pages = {
                "/start": ("First page", '<a href="/second">Go second</a>'
                           '<a href="/missing">Missing page</a><p>'+body_long+'</p>'),
                "/second": ("Second page", "<h1>Second page marker</h1>"),
            }
            status = 200 if u.path in pages else 404
            title, body = pages.get(u.path, ("Missing", "Not found"))
            page = f"<title>{title}</title>{body}"
        else:
            route.abort()
            return
        route.fulfill(status=status, content_type="text/html", body=page)
    monkeypatch.setattr(browser, "_session", session)
    monkeypatch.setattr(session, "_route", fixture_route)
    monkeypatch.setattr(browser, "_public_host",
                        lambda host, _:host in {"example.com", "duckduckgo.com"})
    monkeypatch.setattr(universal._TLS, "meta", {}, raising=False)

    def tool(action, value=""):
        return universal.execute("browser", {"action": action, "value": value},
                                 tmp_path, "moonlight", approved=True)

    def ok(action, value=""):
        reply = tool(action, value)
        assert "error" not in reply, reply
        return reply["result"]

    try:
        assert "Search fixture" in ok("search", "Arch Linux & audio")
        assert "Arch Linux & audio" in ok("read")
        assert "1. Open test result" in ok("links")
        assert "First page" in ok("click", "1")
        assert "Second text part marker" in ok("read", "2")
        assert "error" in tool("click", "1")
        assert "1. Go second" in ok("links")
        assert "Second page" in ok("click", "1")
        assert "First page" in ok("go_back")
        assert "Second page" in ok("history forward")
        assert "First page" in ok("new_tab", "https://example.com/start")
        assert "2. First page (current)" in ok("tabs")
        assert "Second page" in ok("switch tabs", "1")
        assert "Closed tab" in ok("close_tab", "2")
        assert "2." not in ok("tabs")
        assert "HTTP 404" in tool("navigate", "https://example.com/missing")["error"]
    finally:
        browser.execute("close")


def test_chromium_does_not_follow_http_redirects_to_private_endpoint(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    session = browser.ManagedBrowser(headless=True)
    if not session.available():
        pytest.skip("Chromium and Playwright required for redirect guard test")
    calls = []
    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            return
        def do_GET(self):
            calls.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/private")
            else:
                self.send_response(200)
            self.end_headers()
            self.wfile.write(b"HTTP fixture")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    t = Thread(target=server.serve_forever, daemon=True)
    t.start()
    # Permit precisely the fixture entry URL so the test exercises real browser
    # fetch and an actual HTTP 302. The destination is never exempted.
    entry=f"http://127.0.0.1:{server.server_port}/redirect"
    real_public = browser.public_url
    monkeypatch.setattr(browser, "public_url", lambda url: url if url==entry else real_public(url))
    try:
        session.start()
        with pytest.raises(ValueError, match="tried to redirect"):
            session.goto(entry)
        assert calls == ["/redirect"]
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        t.join(timeout=2)

