"""Loopback Canvas report handoff shared by scans, briefings and CLI reports.

The voice service owns Canvas state.  Producers that run inside the service
(``system_care``, ``briefing``) therefore POST their Markdown to the loopback
``/canvas/render`` control route instead of mutating the in-process Canvas
directly.  That keeps one authoritative state machine, exercises the same
validation path as the agent tool, and lets an auto-spawned window show the
report.  Every failure is reported truthfully; nothing is silently retried.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit
import urllib.request

CANVAS_RENDER_URL = "http://127.0.0.1:8760/canvas/render"
CANVAS_TIMEOUT = 4.0

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def _clean(value, limit=300):
    text = _ANSI.sub("", str(value if value is not None else ""))
    text = _CONTROL.sub(" ", text)
    text = " ".join(text.split())
    if limit is not None and len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


def _loopback(url):
    """Refuse a non-loopback render target so a report never leaves the host."""
    try:
        parsed = urlsplit(str(url or ""))
        return (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
                and parsed.port is not None and parsed.path == "/canvas/render"
                and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment)
    except (TypeError, ValueError):
        return False


def push_markdown(title, report, timeout=CANVAS_TIMEOUT, *, url=None, urlopen=None):
    """POST one Markdown report to the local Canvas and return its receipt.

    ``urlopen`` is injectable so callers keep their own test seams; the URL is
    still validated as loopback before any request is made.
    """
    target = url or CANVAS_RENDER_URL
    if not _loopback(target):
        return {"status": "error", "verified": False,
                "error": "Canvas render target must be loopback."}
    opener = urlopen or urllib.request.urlopen
    try:
        parsed = urlsplit(target)
        host = parsed.netloc
        origin = f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        host, origin = "127.0.0.1:8760", "http://127.0.0.1:8760"
    body = json.dumps(
        {"kind": "markdown", "title": str(title), "content": str(report)},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        target, data=body, method="POST",
        headers={
            "Content-Type": "application/json",
            "Host": host,
            "Origin": origin,
            "Accept": "application/json",
        },
    )
    try:
        response = opener(request, timeout=timeout)
        try:
            raw = response.read(262144)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        try:
            receipt = json.loads(raw.decode("utf-8", errors="replace"))
        except (ValueError, TypeError):
            receipt = None
        if not isinstance(receipt, dict):
            return {"status": "error", "verified": False,
                    "error": "Canvas returned an invalid receipt."}
        result = {
            "status": receipt.get("status", "error"),
            "verified": bool(receipt.get("verified")),
        }
        data = receipt.get("data") if isinstance(receipt.get("data"), dict) else {}
        for key in ("id", "title", "kind", "doc_url", "report_url",
                    "report_name", "report_path"):
            if data.get(key) is not None:
                result[key] = data[key]
        message = receipt.get("message")
        if isinstance(message, str) and message:
            result["message"] = _clean(message, 200)
        if receipt.get("error"):
            result["error"] = _clean(receipt["error"], 200)
        return result
    except Exception as exc:
        code = getattr(exc, "code", None)
        detail = f"Canvas unavailable ({type(exc).__name__}"
        detail += f" HTTP {code})" if isinstance(code, int) else ")"
        return {"status": "error", "verified": False, "error": detail}
