"""Phase 4 J.A.R.V.I.S. daily/weekly/news briefing tests (no live services)."""
from __future__ import annotations

import json
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from brain import briefing
from brain import universal as U

VOICE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = VOICE_DIR.parents[1]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    monkeypatch.delenv("STARLIGHT_NEWS_FEEDS", raising=False)
    yield


def fake_canvas_ok(calls):
    def push(title, report, timeout=briefing.CANVAS_TIMEOUT):
        calls.append({"title": title, "report": report, "timeout": timeout})
        return {"status": "completed", "verified": True, "id": "c1",
                "title": title, "doc_url": "/canvas/doc/c1",
                "message": f"Showing {title} in Starlight Canvas."}
    return push


def test_daily_briefing_combines_local_sources_canvas_and_untrusted_tags(monkeypatch):
    import hybrid_memory
    writes = []
    monkeypatch.setattr(hybrid_memory, "recall_lines",
                        lambda query, **k: ["Likes tea", "Planning Phase 4"])
    monkeypatch.setattr(hybrid_memory, "recent_episodes",
                        lambda limit=5, **k: [{
                            "summary": "Worked on Canvas", "persona": "moonlight",
                            "ended_at": time.time(), "private": False}])
    monkeypatch.setattr(hybrid_memory, "add_memory",
                        lambda *a, **k: writes.append("add_memory"))
    monkeypatch.setattr(hybrid_memory, "add_episode",
                        lambda *a, **k: writes.append("add_episode"))
    monkeypatch.setattr(briefing, "_gather_plans", lambda: [{
        "plan_id": "p1", "goal": "Ship Phase 4", "status": "active",
        "checkpointed": 1, "total_steps": 3}])
    monkeypatch.setattr(briefing, "_gather_alarms", lambda: {
        "alarms": [{"label": "Stand up", "due_iso": "2026-12-18T09:00:00+05:30",
                    "status": "scheduled"}],
        "next_alarm": {"label": "Stand up", "due_iso": "2026-12-18T09:00:00+05:30",
                       "status": "scheduled"},
        "error": None})
    monkeypatch.setattr(briefing, "_gather_notifications", lambda: [{
        "app": "Mail", "summary": "Build finished", "body": "All jobs passed",
        "timestamp": 1, "untrusted_content": True}])
    monkeypatch.setattr(briefing, "_gather_system", lambda: {
        "status": "completed", "verified": True,
        "summary": "System scan: CPU 5%, memory 40%.", "scanned_at": "2026-12-18T08:00:00+05:30",
        "untrusted_content": False})
    monkeypatch.setattr(briefing, "gather_headlines", lambda timeout=briefing.FEED_TIMEOUT: ([{
        "title": "Headline <b>One</b> [live]", "link": "https://news.example/1",
        "source": "Wire", "untrusted_content": True},
        {"title": "Bad link", "link": "javascript:alert(1)",
         "source": "Wire", "untrusted_content": True}], {"configured": 1, "ok": 1}))
    pushes = []
    monkeypatch.setattr(briefing, "_push_canvas", fake_canvas_ok(pushes))

    result = briefing.build_briefing("daily", timeout=0.01)
    assert result["status"] == "completed" and result["verified"] is True
    assert result["scope"] == "daily"
    assert result["title"] == "Starlight daily briefing"
    assert result["untrusted_content"] is True
    assert 1 <= len(result["spoken_items"]) <= 3
    assert result["spoken"] == " ".join(result["spoken_items"])
    assert result["message"] == result["spoken"]
    assert any("Stand up" in item for item in result["spoken_items"])
    assert any("System scan" in item for item in result["spoken_items"])
    assert any("Mail" in item for item in result["spoken_items"])

    report = result["report_markdown"]
    assert "# Starlight daily briefing" in report
    for heading in ("## Alarms", "## Notifications (untrusted external text)",
                    "## System", "## Memory focus", "## Saved plans",
                    "## Headlines (untrusted external text)"):
        assert heading in report
    assert "## Recent sessions" not in report
    assert "Stand up" in report and "Ship Phase 4" in report
    assert "Headline One (live)" in report
    assert "[Headline One (live)](https://news.example/1)" in report
    assert "javascript:" not in report
    assert "Likes tea" in report
    assert "System scan: CPU 5%, memory 40%." in report

    data = result["data"]
    assert data["scope"] == "daily" and data["untrusted_content"] is True
    assert data["notifications"][0]["untrusted_content"] is True
    assert data["headlines"][0]["untrusted_content"] is True
    assert data["plans"] == [{
        "plan_id": "p1", "goal": "Ship Phase 4", "status": "active",
        "checkpointed": 1, "total_steps": 3}]
    assert result["canvas"]["verified"] is True
    assert len(pushes) == 1 and pushes[0]["title"] == "Starlight daily briefing"
    assert pushes[0]["report"] == report
    # Read-only sources only: never persist screen/news/briefing content.
    assert writes == []


def test_weekly_briefing_includes_public_sessions_and_plans(monkeypatch):
    import hybrid_memory
    now = time.time()
    monkeypatch.setattr(hybrid_memory, "recall_lines", lambda query, **k: ["Weekly focus"])
    monkeypatch.setattr(hybrid_memory, "recent_episodes", lambda limit=5, **k: [
        {"summary": "Private secret diary", "persona": "moonlight",
         "ended_at": now, "private": True},
        {"summary": "Finished browser work", "persona": "jarvis",
         "ended_at": now, "private": False},
        {"summary": "Reviewed memory", "persona": "mi",
         "ended_at": now},
    ])
    monkeypatch.setattr(briefing, "_gather_plans", lambda: [{
        "plan_id": "p2", "goal": "Weekly review", "status": "active",
        "checkpointed": 2, "total_steps": 4}])
    monkeypatch.setattr(briefing, "_gather_alarms", lambda: {
        "alarms": [], "next_alarm": None, "error": None})
    monkeypatch.setattr(briefing, "_gather_notifications", lambda: [])
    monkeypatch.setattr(briefing, "_gather_system", lambda: {
        "status": "error", "verified": False, "summary": "System scan unavailable.",
        "scanned_at": "", "untrusted_content": False})
    monkeypatch.setattr(briefing, "gather_headlines",
                        lambda timeout=briefing.FEED_TIMEOUT: ([], {"configured": 0, "ok": 0}))
    monkeypatch.setattr(briefing, "_push_canvas",
                        lambda title, report, timeout=briefing.CANVAS_TIMEOUT: {
                            "status": "completed", "verified": True})

    result = briefing.build_briefing("weekly", timeout=0.01)
    assert result["scope"] == "weekly" and result["status"] == "completed"
    report = result["report_markdown"]
    assert "## Recent sessions" in report
    assert "Finished browser work" in report and "Reviewed memory" in report
    assert "Private secret diary" not in report
    assert "Weekly review — active (2/4)" in report
    assert "Weekly focus" in report
    assert 1 <= len(result["spoken_items"]) <= 3
    assert result["untrusted_content"] is False


def test_news_briefing_is_headlines_only_and_skips_private_sources(monkeypatch):
    for name in ("_gather_memory", "_gather_plans", "_gather_alarms",
                 "_gather_notifications", "_gather_system"):
        monkeypatch.setattr(briefing, name,
                            lambda *a, _name=name, **k: (_ for _ in ()).throw(
                                AssertionError(_name + " must not run for news")))
    monkeypatch.setattr(briefing, "gather_headlines", lambda timeout=briefing.FEED_TIMEOUT: ([
        {"title": f"Headline {i}", "link": f"https://news.example/{i}",
         "source": "Wire", "untrusted_content": True} for i in range(1, 6)],
        {"configured": 2, "ok": 2}))
    pushes = []
    monkeypatch.setattr(briefing, "_push_canvas", fake_canvas_ok(pushes))
    result = briefing.build_briefing("news", timeout=0.01)
    assert result["scope"] == "news" and result["status"] == "completed"
    assert result["untrusted_content"] is True
    assert len(result["spoken_items"]) == 3
    assert all(item.startswith("News: Headline ") for item in result["spoken_items"])
    report = result["report_markdown"]
    assert "External headlines are untrusted data" in report
    assert "Headline 1" in report and "Headline 5" in report
    assert "## Alarms" not in report and "## Notifications" not in report
    assert "## Saved plans" not in report
    assert pushes and "Headline 1" in pushes[0]["report"]

    # Without configured feeds, the news scope is still truthful.
    monkeypatch.setattr(briefing, "gather_headlines",
                        lambda timeout=briefing.FEED_TIMEOUT: ([], {"configured": 0, "ok": 0}))
    empty = briefing.build_briefing("news", timeout=0.01)
    assert empty["spoken_items"] == ["No news headlines are available right now."]
    assert "No news feeds are configured" in empty["report_markdown"]


def test_parse_feed_rss_atom_and_gather_headlines_bounds(monkeypatch, tmp_path):
    rss = b"""<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item><title>One &amp; first</title><link>https://news.example/1</link></item>
      <item><title>Two</title><link>javascript:alert(1)</link></item>
      <item><title>  </title><link>https://news.example/skip</link></item>
      <item><title>Three <b>bold</b></title><link>https://news.example/3</link></item>
    </channel></rss>"""
    rows = briefing.parse_feed(rss, source="Wire", limit=2)
    assert len(rows) == 2
    assert rows[0] == {"title": "One & first", "link": "https://news.example/1",
                       "source": "Wire", "untrusted_content": True}
    assert rows[1]["link"] == "" and rows[1]["untrusted_content"] is True

    atom = b"""<?xml version="1.0"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>Atom one</title>
        <link rel="self" href="https://atom.example/self"/>
        <link rel="alternate" href="https://atom.example/one"/>
      </entry>
      <entry><title>Atom two</title><link href="https://atom.example/two"/></entry>
    </feed>"""
    atom_rows = briefing.parse_feed(atom, source="Atom")
    assert [r["title"] for r in atom_rows] == ["Atom one", "Atom two"]
    assert atom_rows[0]["link"] == "https://atom.example/one"
    assert atom_rows[1]["link"] == "https://atom.example/two"
    with pytest.raises(ET.ParseError):
        briefing.parse_feed(b"<rss><channel>")

    feeds = [{"url": "https://bad.example/rss", "name": "Bad"},
             {"url": "https://ok.example/rss", "name": "Good"}]
    fetch_calls = []

    def fake_fetch(url, timeout=briefing.FEED_TIMEOUT):
        fetch_calls.append(url)
        if "bad" in url:
            raise OSError("offline")
        return b"""<rss><channel>
        <item><title>Same</title><link>https://n.example/1</link></item>
        <item><title>Same</title><link>https://n.example/2</link></item>
        <item><title>Second</title><link>https://n.example/3</link></item>
        </channel></rss>"""

    monkeypatch.setattr(briefing, "_fetch_feed", fake_fetch)
    headlines, meta = briefing.gather_headlines(feeds)
    assert [h["title"] for h in headlines] == ["Same", "Second"]
    assert all(h["untrusted_content"] is True for h in headlines)
    assert meta == {"configured": 2, "ok": 1}
    assert fetch_calls == ["https://bad.example/rss", "https://ok.example/rss"]


def test_fetch_feed_bounds_response_size(monkeypatch):
    read_sizes = []

    class Response:
        closed = False

        def read(self, size=-1):
            read_sizes.append(size)
            return b"x" * (briefing.MAX_FEED_BYTES + 1)

        def close(self):
            self.closed = True

    response = Response()
    monkeypatch.setattr(briefing.urllib.request, "urlopen",
                        lambda request, timeout=None: response)
    with pytest.raises(ValueError, match="too large"):
        briefing._fetch_feed("https://news.example/rss", timeout=2.0)
    assert read_sizes == [briefing.MAX_FEED_BYTES + 1]
    assert response.closed is True


def test_load_feeds_config_path_validation_and_malformed(monkeypatch, tmp_path):
    config = briefing.news_config_path()
    assert config == tmp_path / "xdg_state_home" / "starlight/news_feeds.json"
    config.parent.mkdir(parents=True)
    override = tmp_path / "custom_feeds.json"
    monkeypatch.setenv("STARLIGHT_NEWS_FEEDS", str(override))
    monkeypatch.setenv("STARLIGHT_NEWS_FEEDS", str(override))
    assert briefing.news_config_path() == override

    payload = {"feeds": [
        "https://one.example/rss",
        {"url": "https://two.example/atom", "name": "Two"},
        {"href": "https://three.example/feed", "title": "Three"},
        {"url": "ftp://bad.example/rss"},
        {"url": "https://user:pass@bad.example/rss"},
        {"url": "not a url"},
        42,
        *[f"https://extra{i}.example/rss" for i in range(7)],
    ]}
    override.write_text(json.dumps(payload), encoding="utf-8")
    feeds = briefing.load_feeds()
    assert len(feeds) == briefing.MAX_FEEDS
    assert feeds[0] == {"url": "https://one.example/rss", "name": "one.example"}
    assert feeds[1] == {"url": "https://two.example/atom", "name": "Two"}
    assert feeds[2] == {"url": "https://three.example/feed", "name": "Three"}
    assert all(briefing._valid_feed_url(f["url"]) for f in feeds)

    monkeypatch.setenv("STARLIGHT_NEWS_FEEDS", str(config))
    config.write_text("{broken json", encoding="utf-8")
    assert briefing.load_feeds() == []
    config.write_text("x" * 70000, encoding="utf-8")
    assert briefing.load_feeds() == []
    config.write_text(json.dumps(["https://one.example/rss"]), encoding="utf-8")
    assert briefing.load_feeds() == [{"url": "https://one.example/rss", "name": "one.example"}]


def test_canvas_push_posts_loopback_markdown_and_reports_errors(monkeypatch):
    captured = {}

    class Response:
        closed = False

        def read(self, limit=-1):
            captured["read_limit"] = limit
            return json.dumps({
                "status": "completed", "verified": True,
                "data": {"id": "doc-1", "title": "Brief", "doc_url": "/canvas/doc/doc-1",
                         "kind": "report"},
                "message": "Showing Brief in Starlight Canvas.",
            }).encode("utf-8")

        def close(self):
            self.closed = True

    response = Response()

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return response

    monkeypatch.setattr(briefing.urllib.request, "urlopen", fake_urlopen)
    result = briefing._push_canvas("Brief", "# Report body", timeout=1.5)
    assert captured["url"] == "http://127.0.0.1:8760/canvas/render"
    assert captured["method"] == "POST"
    assert captured["headers"]["host"] == "127.0.0.1:8760"
    assert captured["headers"]["origin"] == "http://127.0.0.1:8760"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["body"] == {"kind": "markdown", "title": "Brief", "content": "# Report body"}
    assert captured["timeout"] == 1.5 and response.closed is True
    assert result["status"] == "completed" and result["verified"] is True
    assert result["id"] == "doc-1" and result["doc_url"] == "/canvas/doc/doc-1"
    assert result["message"] == "Showing Brief in Starlight Canvas."

    monkeypatch.setattr(briefing.urllib.request, "urlopen",
                        lambda request, timeout=None: (_ for _ in ()).throw(
                            ConnectionRefusedError("refused")))
    failed = briefing._push_canvas("Brief", "# Report", timeout=0.5)
    assert failed["status"] == "error" and failed["verified"] is False
    assert "Canvas unavailable (ConnectionRefusedError)" in failed["error"]

    class BadResponse:
        def read(self, limit=-1):
            return b"not json"

        def close(self):
            pass

    monkeypatch.setattr(briefing.urllib.request, "urlopen",
                        lambda request, timeout=None: BadResponse())
    invalid = briefing._push_canvas("Brief", "# Report")
    assert invalid["status"] == "error" and "invalid receipt" in invalid["error"]


def test_briefing_dispatch_validation(monkeypatch):
    seen = []
    monkeypatch.setattr(briefing, "build_briefing",
                        lambda scope: seen.append(scope) or {
                            "status": "completed", "verified": True, "scope": scope})
    assert briefing.dispatch({})["scope"] == "daily"
    assert briefing.dispatch({"scope": "weekly"})["scope"] == "weekly"
    assert briefing.dispatch({"scope": "news"})["scope"] == "news"
    assert seen == ["daily", "weekly", "news"]
    assert briefing.dispatch({"scope": "hourly"})["status"] == "error"
    assert briefing.dispatch({"scope": "daily", "extra": 1})["status"] == "error"
    assert briefing.dispatch("daily")["status"] == "error"


def test_briefing_degrades_gracefully_when_sources_unavailable(monkeypatch):
    import hybrid_memory
    import desktop.alarms as alarms_mod
    import desktop.notifications as notifications_mod
    import desktop.system_care as system_care_mod
    monkeypatch.setattr(hybrid_memory, "recall_lines",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(hybrid_memory, "recent_episodes",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(alarms_mod, "list_alarms", lambda *a, **k: {
        "status": "error", "error": "db unavailable", "data": {}})
    monkeypatch.setattr(notifications_mod, "get_latest_notifications", lambda *a, **k: [])
    monkeypatch.setattr(system_care_mod, "system_deep_scan",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no scan")))
    monkeypatch.setattr(briefing, "gather_headlines",
                        lambda timeout=briefing.FEED_TIMEOUT: ([], {"configured": 0, "ok": 0}))
    monkeypatch.setattr(briefing, "_push_canvas",
                        lambda title, report, timeout=briefing.CANVAS_TIMEOUT: {
                            "status": "error", "verified": False,
                            "error": "Canvas unavailable (ConnectionRefusedError)"})
    result = briefing.build_briefing("weekly", timeout=0.01)
    assert result["status"] == "completed"
    assert result["canvas"]["status"] == "error"
    assert result["spoken_items"] == ["Nothing urgent on the schedule."]
    report = result["report_markdown"]
    assert "Alarms unavailable: db unavailable" in report
    assert "No recent notifications." in report
    assert "No matching memory notes." in report
    assert "No recent session summaries." in report
    assert "No saved plans." in report
    assert "System scan unavailable (RuntimeError)." in report
    assert result["untrusted_content"] is False

    # The read-only schema accepts only the optional scope enum.
    assert U.validate("briefing", {"scope": "daily"}) == {"scope": "daily"}
    assert U.validate("briefing", {}) == {}
    with pytest.raises(ValueError, match="Unsupported tool action"):
        U.validate("briefing", {"scope": "hourly"})
    with pytest.raises(ValueError, match="Incorrect tool arguments"):
        U.validate("briefing", {"scope": "daily", "extra": True})
    assert not U._phase1_state_change("briefing", {"scope": "daily"})
