"""Offline checks for the bounded no-key Wikimedia discovery path."""
from email.message import Message
import json

import pytest
from desktop import actions, browser, public_discovery as wiki


class Response:
    status = 200

    def __init__(self, status=200, data=None, content_type="application/json"):
        self.status = status
        self.data = data if data is not None else b'{"pages":[]}'
        self.headers = Message()
        self.headers["Content-Type"] = content_type

    def read(self, limit):
        assert limit == wiki.MAX_BODY + 1
        return self.data


class Connection:
    def __init__(self, response):
        self.response = response
        self.sent = []
        self.closed = False

    def request(self, method, path, headers):
        self.sent.append((method, path, headers))

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


def sample():
    return json.dumps({"pages": [
        {"title": "Arch Linux", "key": "Arch_Linux", "description": "Linux distribution"},
        {"title": "AC/DC", "key": "AC/DC", "excerpt": 'A <span class="searchmatch">band</span> &amp; example'},
        {"title": "Bad URL", "key": ".."},
        {"title": "Duplicate", "key": "Arch_Linux"},
        {"title": "Namespace", "key": "File:secret"},
        {"title": "Too far", "key": "Sixth"},
    ]}).encode()


def test_response_is_bounded_labeled_and_urls_are_fixed():
    rows = wiki.parse_results(sample())
    assert [r.title for r in rows] == ["Arch Linux", "AC/DC"]
    assert rows[0].url == "https://en.wikipedia.org/wiki/Arch_Linux"
    assert rows[1].url == "https://en.wikipedia.org/wiki/AC%2FDC"
    assert rows[1].excerpt == "A band & example"
    with pytest.raises(ValueError, match="size limit"):
        wiki.parse_results(b"x"*(wiki.MAX_BODY+1))


def test_one_request_uses_only_literal_query_and_fixed_path(monkeypatch):
    conn = Connection(Response(data=sample()))
    monkeypatch.setattr(wiki, "_WikipediaConnection", lambda: conn)
    assert len(wiki.search_wikipedia("Arch Linux & audio")) == 2
    [(method,path,headers)] = conn.sent
    assert method == "GET"
    assert path == wiki.SEARCH_PATH+"?q=Arch+Linux+%26+audio&limit=5"
    assert set(headers) == {"Accept","Accept-Encoding","User-Agent","Connection"}
    assert conn.closed


@pytest.mark.parametrize("status, pattern", [(302,"was not followed"),(429,"rate-limited"),(503,"HTTP 503")])
def test_redirects_rate_limits_and_failures_have_no_retry(monkeypatch, status, pattern):
    conn = Connection(Response(status))
    conn.response.headers["Location"] = "http://127.0.0.1/"
    monkeypatch.setattr(wiki,"_WikipediaConnection",lambda: conn)
    with pytest.raises(ValueError, match=pattern):
        wiki.search_wikipedia("test")
    assert len(conn.sent) == 1 and conn.closed


def test_dns_rejects_nonpublic_answers(monkeypatch):
    monkeypatch.setattr(wiki.socket,"getaddrinfo",lambda *a,**k:[(None,None,None,None,("127.0.0.1",443))])
    with pytest.raises(ValueError,match="not resolve to a public"):
        wiki._public_ips()


def test_voice_dispatcher_returns_entries_and_opens_the_selected_public_article(monkeypatch):
    session=browser.ManagedBrowser(headless=True)
    conn=Connection(Response(data=sample()))
    monkeypatch.setattr(browser,"_session",session)
    monkeypatch.setattr(wiki,"_WikipediaConnection",lambda:conn)
    opened=[]
    monkeypatch.setattr(session,"start",lambda:None)
    monkeypatch.setattr(session,"goto",lambda url:opened.append(url) or "Opened article")
    assert "1. Arch Linux" in actions.dispatch("browser search wiki: Arch Linux")
    assert "https://en.wikipedia.org/wiki/Arch_Linux" in actions.dispatch("browser links")
    assert "Linux distribution" in actions.dispatch("browser read")
    assert "Choose a number" in actions.dispatch("browser click 3")
    assert actions.dispatch("browser click 1") == "Opened article"
    assert opened == ["https://en.wikipedia.org/wiki/Arch_Linux"]
    assert session.discovery is None


def test_generic_browser_search_is_not_silently_redirected_to_wikipedia(monkeypatch):
    session=browser.ManagedBrowser(headless=True)
    monkeypatch.setattr(session,"start",lambda:None)
    monkeypatch.setattr(session,"goto",lambda url:url)
    assert session.action("search","Arch Linux") == "https://duckduckgo.com/?q=Arch+Linux"

