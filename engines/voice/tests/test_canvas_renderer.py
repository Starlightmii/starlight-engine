"""Offline renderer, CSP/path security, viewers and report persistence tests."""
from __future__ import annotations

import base64
from datetime import datetime as real_datetime
import os
from pathlib import Path
import re
import stat
import sys

import pytest

from canvas import renderer


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    roots = tmp_path / "roots"
    roots.mkdir()
    reports = tmp_path / "reports"
    monkeypatch.setenv("STARLIGHT_CANVAS_REPORTS_DIR", str(reports))
    monkeypatch.setenv("STARLIGHT_CANVAS_ALLOWED_ROOTS", str(roots))
    monkeypatch.setenv("STARLIGHT_CANVAS_NO_SPAWN", "1")
    monkeypatch.setattr(renderer, "ALLOWED_ROOTS", [roots])
    yield


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


# ── Markdown ──────────────────────────────────────────────────────
def test_markdown_typography_tables_tasks_and_fences_with_fallback():
    source = """# Scan report

Intro **bold** and *italic* with `inline code`.

- [x] checked item
- [ ] open item

| Metric | Value |
| --- | --- |
| CPU | 12.5% |

```python
print("hello")
```
"""
    rendered = renderer.markdown_to_html(source)
    assert "<h1>Scan report</h1>" in rendered
    assert "<strong>bold</strong>" in rendered
    assert "<em>italic</em>" in rendered
    assert "<code>inline code</code>" in rendered
    assert "<table>" in rendered and "<th>Metric</th>" in rendered
    assert "<td>CPU</td>" in rendered and "<td>12.5%</td>" in rendered
    assert 'class="task-item"' in rendered
    assert "disabled checked" in rendered
    assert "language-python" in rendered and "print" in rendered

    original = renderer._markdown_module
    try:
        renderer._markdown_module = None
        fallback = renderer.markdown_to_html(source)
    finally:
        renderer._markdown_module = original
    assert "<h1>Scan report</h1>" in fallback
    assert "<table><thead><tr><th>Metric</th><th>Value</th></tr></thead>" in fallback
    assert "<td>12.5%</td>" in fallback
    assert 'class="task-item"' in fallback and "disabled checked" in fallback
    assert "language-python" in fallback and "print" in fallback


def test_markdown_strips_active_markup_and_blocks_remote_exfiltration():
    evil = (
        "# Safe heading\n\n"
        "<script>alert('x')</script>\n\n"
        '<iframe src="https://evil.example/frame"></iframe>\n\n'
        '<img src="x" onerror="alert(1)">\n\n'
        "[bad](javascript:alert(1))\n"
    )
    for module in (renderer._markdown_module, None):
        original = renderer._markdown_module
        try:
            renderer._markdown_module = module
            rendered = renderer.markdown_to_html(evil)
        finally:
            renderer._markdown_module = original
        lowered = rendered.lower()
        assert "Safe heading" in rendered
        assert "<script" not in lowered
        assert "<iframe" not in lowered
        assert "onerror=" not in lowered
        assert "javascript:" not in lowered


def test_markdown_page_uses_strict_local_csp_and_dark_glass_css():
    doc = renderer.render_document({
        "kind": "markdown",
        "title": "Glass",
        "content": "# Title\n\nBody text.",
        "persist": False,
    })
    page = doc["html"]
    assert 'http-equiv="Content-Security-Policy"' in page
    assert renderer.CSP_BASE in page
    assert "script-src 'none'" in page
    assert "connect-src 'none'" in page
    assert "https:" not in page.split("</style>")[0].split("Content-Security-Policy")[1]
    assert "--glass:" in page and "linear-gradient" in page
    assert doc["content_kind"] == "markdown"
    assert doc["sandbox"] == renderer.SANDBOX == "allow-scripts allow-same-origin"


# ── HTML/CSP ──────────────────────────────────────────────────────
def test_html_csp_is_strict_by_default_and_opt_in_flags_are_explicit():
    content = (
        "<html><head><title>Page</title></head><body>"
        "<script>fetch('https://evil.example')</script><p>Hello</p>"
        "</body></html>"
    )
    strict = renderer.render_document({"kind": "html", "title": "Page",
                                       "content": content, "persist": False})
    assert strict["csp"] == renderer.CSP_BASE
    assert "script-src 'none'" in strict["csp"]
    assert "connect-src 'none'" in strict["csp"]
    assert "https:" not in strict["csp"]
    assert strict["html"].count("Content-Security-Policy") == 1
    assert renderer.CSP_BASE in strict["html"]
    assert strict["metadata"]["scripts_enabled"] is False

    scripts = renderer.render_document({"kind": "html", "title": "S",
                                        "content": content, "allow_scripts": True,
                                        "persist": False})
    assert scripts["csp"] == renderer.CSP_SCRIPTS_ENABLED
    assert "script-src 'unsafe-inline'" in scripts["csp"]
    assert scripts["metadata"]["scripts_enabled"] is True

    trusted = renderer.render_document({"kind": "html", "title": "T",
                                        "content": content, "trusted": True,
                                        "persist": False})
    assert trusted["csp"] == renderer.CSP_SCRIPTS_ENABLED

    remote = renderer.render_document({"kind": "html", "title": "R",
                                       "content": content, "allow_remote": True,
                                       "persist": False})
    assert remote["csp"] == renderer.CSP_REMOTE_ENABLED
    assert "connect-src 'none'" in remote["csp"]


def test_fragment_html_is_wrapped_with_csp_and_escaped_title():
    doc = renderer.render_document({
        "kind": "html",
        "title": "<b>Title</b>",
        "content": "<p>Fragment</p><script>bad()</script>",
        "persist": False,
    })
    assert doc["html"].startswith("<!doctype html>")
    assert "Content-Security-Policy" in doc["html"]
    assert renderer.CSP_BASE in doc["html"]
    assert "<title>&lt;b&gt;Title&lt;/b&gt;</title>" in doc["html"]
    assert doc["sandbox"] == "allow-scripts allow-same-origin"


# ── text / JSON / code viewers ────────────────────────────────────
def test_text_and_json_viewers_include_metadata_and_zoom_controls():
    text = renderer.render_document({
        "kind": "text",
        "title": "Log",
        "content": "line one\n<script>bad()</script>",
        "persist": False,
    })
    html_text = text["html"]
    assert "text-frame" in html_text
    assert "&lt;script&gt;bad()&lt;/script&gt;" in html_text
    assert "<script>bad()" not in html_text
    assert 'type="radio"' in html_text
    for label in ("75%", "100%", "125%", "150%", "200%"):
        assert f">{label}</label>" in html_text
    assert text["metadata"]["lines"] == 2
    assert text["metadata"]["bytes"] == len("line one\n<script>bad()</script>".encode())

    payload = {"name": "starlight", "items": [1, 2, 3], "ok": True}
    rendered = renderer.render_document({
        "kind": "json",
        "title": "Config",
        "content": payload,
        "persist": False,
    })
    assert rendered["metadata"]["valid"] is True
    assert rendered["content_kind"] == "json"
    assert "code-frame" in rendered["html"]
    assert "items" in rendered["html"] and "starlight" in rendered["html"]
    assert "code-head" in rendered["html"] and "zoom" in rendered["html"]

    invalid = renderer.render_document({
        "kind": "json",
        "title": "Broken",
        "content": "{not valid json",
        "persist": False,
    })
    assert invalid["metadata"]["valid"] is False
    assert "Invalid JSON" in invalid["html"]
    plain = re.sub(r"<[^>]+>", "", invalid["html"])
    assert "not valid json" in plain


def test_code_file_has_language_metadata_syntax_framing_and_zoom(tmp_path):
    roots = tmp_path / "roots"
    code = write(roots / "hello.py", 'def greet():\n    return "hi"\n')
    doc = renderer.render_document({"kind": "file", "path": str(code), "persist": False})
    assert doc["kind"] == "file" and doc["content_kind"] == "code"
    assert doc["title"] == "hello.py"
    assert doc["filename"] == "hello.py"
    assert doc["metadata"]["language"] == "python"
    assert doc["metadata"]["filename"] == "hello.py"
    page = doc["html"]
    assert 'class="code-frame"' in page
    assert 'class="code-head"' in page
    assert "<span class=\"lang\">python</span>" in page
    assert "lines" in page and "chars" in page
    assert "greet" in page and "hello.py" in page
    assert "zoom-radio" in page and ">200%</label>" in page


# ── images, SVG and file kinds ────────────────────────────────────
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def test_png_and_svg_images_are_embedded_as_data_uris_with_dimensions(tmp_path):
    roots = tmp_path / "roots"
    png = write(roots / "pixel.png", PNG_1X1)
    doc = renderer.render_document({"kind": "file", "path": str(png), "persist": False})
    assert doc["content_kind"] == "image"
    assert doc["metadata"]["mime"] == "image/png"
    assert (doc["metadata"]["width"], doc["metadata"]["height"]) == (1, 1)
    assert "data:image/png;base64," in doc["html"]
    assert "Dimensions" in doc["html"] and "1 × 1" in doc["html"]
    assert renderer.CSP_BASE in doc["html"]

    svg_source = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" '
        'viewBox="0 0 120 80"><rect width="120" height="80" fill="#5fd0ff"/></svg>'
    )
    svg = write(roots / "shape.svg", svg_source)
    svg_doc = renderer.render_document({"kind": "file", "path": str(svg), "persist": False})
    assert svg_doc["content_kind"] == "image"
    assert svg_doc["metadata"]["mime"] == "image/svg+xml"
    assert (svg_doc["metadata"]["width"], svg_doc["metadata"]["height"]) == (120, 80)
    assert "data:image/svg+xml;base64," in svg_doc["html"]
    assert "allow-scripts allow-same-origin" == svg_doc["sandbox"]

    for ext, mime in ((".jpg", "image/jpeg"), (".jpeg", "image/jpeg"),
                      (".webp", "image/webp")):
        path = write(roots / ("dummy" + ext), b"not-a-real-image")
        rendered = renderer.render_document({"kind": "file", "path": str(path), "persist": False})
        assert rendered["metadata"]["mime"] == mime


def test_markdown_html_json_yaml_and_shell_files_render(tmp_path):
    roots = tmp_path / "roots"
    md = write(roots / "notes.md", "# Notes\n\n- [ ] task\n")
    md_doc = renderer.render_document({"kind": "file", "path": str(md), "persist": False})
    assert md_doc["content_kind"] == "markdown"
    assert "<h1>Notes</h1>" in md_doc["html"]
    assert 'class="task-item"' in md_doc["html"]
    assert md_doc["filename"] == "notes.md"

    page = write(roots / "page.html", "<html><body><p>local</p></body></html>")
    page_doc = renderer.render_document({"kind": "file", "path": str(page), "persist": False})
    assert page_doc["content_kind"] == "html"
    assert renderer.CSP_BASE in page_doc["html"]
    assert page_doc["filename"] == "page.html"

    config = write(roots / "config.json", '{"ok": true}')
    json_doc = renderer.render_document({"kind": "file", "path": str(config), "persist": False})
    assert json_doc["content_kind"] == "json" and json_doc["metadata"]["valid"] is True
    assert "config.json" in json_doc["html"]

    yaml_file = write(roots / "data.yaml", "service: starlight\nworkers: 2\n")
    yaml_doc = renderer.render_document({"kind": "file", "path": str(yaml_file), "persist": False})
    assert yaml_doc["content_kind"] == "yaml"
    assert yaml_doc["metadata"]["format"] == "yaml"
    assert "data.yaml" in yaml_doc["html"] and "YAML" in yaml_doc["html"]

    script = write(roots / "run.sh", "echo hello\n")
    script_doc = renderer.render_document({"kind": "file", "path": str(script), "persist": False})
    assert script_doc["content_kind"] == "code"
    assert script_doc["metadata"]["language"] == "bash"
    assert ">bash<" in script_doc["html"]

    binary = write(roots / "blob.bin", b"\x00\x01\x02\xff")
    with pytest.raises(renderer.CanvasFileError):
        renderer.render_document({"kind": "file", "path": str(binary), "persist": False})


# ── persistence and history ───────────────────────────────────────
def test_reports_persist_with_slug_and_newest_first_history(monkeypatch, tmp_path):
    class Clock:
        current = real_datetime(2026, 1, 1, 10, 0, 0)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(renderer, "datetime", Clock)
    Clock.current = real_datetime(2026, 1, 1, 10, 0, 0)
    first = renderer.render_document({
        "kind": "markdown", "title": "Scan <Report>", "content": "# First",
    })
    Clock.current = real_datetime(2026, 1, 2, 11, 30, 0)
    second = renderer.render_document({
        "kind": "markdown", "title": "Other Report", "content": "# Second",
    })
    reports_dir = renderer.reports_dir()
    assert first["report_name"] == "20260101_100000_scan-report.html"
    assert second["report_name"] == "20260102_113000_other-report.html"
    first_path = reports_dir / first["report_name"]
    assert first_path.is_file()
    assert stat.S_IMODE(first_path.stat().st_mode) == 0o600
    assert first["report_url"] == f"/canvas/history/{first['report_name']}"
    assert first["report_path"] == str(first_path)

    history = renderer.list_history()
    assert [item["name"] for item in history] == [second["report_name"], first["report_name"]]
    assert history[0]["title"] == "Other Report"
    assert history[1]["title"] == "Scan <Report>"
    assert history[0]["created_at"] == "20260102_113000"
    assert history[0]["bytes"] == first_path.stat().st_size or history[0]["bytes"] > 0
    assert history[0]["url"] == f"/canvas/history/{second['report_name']}"
    assert [item["name"] for item in renderer.list_history(limit=1)] == [second["report_name"]]

    # Same timestamp + same slug gets a counter instead of overwriting.
    Clock.current = real_datetime(2026, 1, 3, 12, 0, 0)
    one = renderer.render_document({"kind": "text", "title": "Same", "content": "one"})
    two = renderer.render_document({"kind": "text", "title": "Same", "content": "two"})
    assert one["report_name"] == "20260103_120000_same.html"
    assert two["report_name"] == "20260103_120000_same_2.html"
    assert len(list(reports_dir.glob("*.html"))) == 4

    html_text, csp, info = renderer.read_report(first["report_name"])
    assert "# First" in html_text or "First" in html_text
    assert csp == renderer.CSP_BASE
    assert info["title"] == "Scan <Report>"
    assert info["name"] == first["report_name"]
    assert info["url"] == f"/canvas/history/{first['report_name']}"


def test_render_without_persist_writes_nothing():
    doc = renderer.render_document({
        "kind": "markdown", "title": "Ephemeral", "content": "# Hi", "persist": False,
    })
    assert doc["report_name"] is None and doc["report_url"] is None
    assert not renderer.reports_dir().exists() or not list(renderer.reports_dir().glob("*.html"))


def test_history_names_are_validated_against_traversal():
    for bad in ("../secret.html", "sub/file.html", "..", "missing.txt", "",
                "evil\\file.html", ".hidden.html", "a" * 200 + ".html"):
        with pytest.raises(renderer.CanvasPathError):
            renderer.read_report(bad)
    with pytest.raises(renderer.CanvasPathError):
        renderer.read_report("20990101_000000_missing.html")


# ── validation and path allowlist ─────────────────────────────────
def test_render_document_rejects_invalid_requests_before_writing(monkeypatch):
    bad_payloads = [
        {"kind": "markdown", "content": "x", "extra": 1},
        {"kind": "video", "content": "x"},
        {"kind": "html"},
        {"kind": "markdown", "content": 12},
        {"kind": "file"},
        {"kind": "file", "path": "", "persist": False},
        {"kind": "file", "path": "/tmp/x", "content": "no"},
        {"kind": "html", "content": "<p>x</p>", "path": "/tmp/x"},
        {"kind": "markdown", "content": "x", "mode": "floating"},
        {"kind": "markdown", "content": "x", "dock": "left"},
        {"kind": "markdown", "content": "x", "persist": "yes"},
        {"kind": "markdown", "title": 5, "content": "x"},
        {"kind": "json"},
    ]
    for payload in bad_payloads:
        with pytest.raises(renderer.CanvasRenderError):
            renderer.render_document(payload)
    assert not renderer.reports_dir().exists() or not list(renderer.reports_dir().glob("*.html"))

    monkeypatch.setattr(renderer, "MAX_TEXT_BYTES", 32)
    with pytest.raises(renderer.CanvasRenderError):
        renderer.render_document({"kind": "markdown", "content": "x" * 100})
    with pytest.raises(renderer.CanvasRenderError):
        renderer.render_document({"kind": "text", "content": "x" * 100, "persist": False})


def test_path_allowlist_blocks_outside_traversal_symlinks_and_directories(tmp_path):
    roots = tmp_path / "roots"
    ok = write(roots / "ok.txt", "hello")
    outside_dir = tmp_path / "outside"
    secret = write(outside_dir / "secret.txt", "secret")

    assert renderer.validate_path(str(ok)) == ok.resolve()
    assert renderer.validate_path("ok.txt") == ok.resolve()

    with pytest.raises(renderer.CanvasPathError):
        renderer.validate_path(str(secret))
    with pytest.raises(renderer.CanvasPathError):
        renderer.render_document({"kind": "file", "path": str(secret), "persist": False})
    with pytest.raises(renderer.CanvasPathError):
        renderer.validate_path("../outside/secret.txt")

    link = roots / "escape.txt"
    link.symlink_to(secret)
    with pytest.raises(renderer.CanvasPathError):
        renderer.validate_path(str(link))

    with pytest.raises(renderer.CanvasPathError):
        renderer.validate_path(str(roots))
    for bad in ("", None, "x\x00y", "a" * 5000):
        with pytest.raises(renderer.CanvasPathError):
            renderer.validate_path(bad)

    # A symlink that resolves to a file inside the allowlist is fine.
    internal = roots / "alias.txt"
    internal.symlink_to(ok)
    assert renderer.validate_path(str(internal)) == ok.resolve()
