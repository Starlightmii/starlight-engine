"""Small, process-local inference windows. No keys, message text or tool arguments."""
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
import os
import re
import threading
import time

_LOCK = threading.Lock()
_ROUTES = OrderedDict()
_FAILURE_WINDOW = 90
_COOLDOWN = 45
_METRIC_WINDOW = 600


@dataclass
class Window:
    samples: deque = field(default_factory=lambda: deque(maxlen=32))
    failures: int = 0
    last_failure: float = 0
    until: float = 0
    batch_until: float = 0


def identity(name, base, model, key):
    return sha256(json.dumps([name, base, model, key]).encode()).digest()


def route(p):
    return identity(p.name, p.base, p.model, p.key)


def classify(error):
    if error is None:
        return "ok"
    text = str(error).lower()
    if "cancelled" in text or "cancelled" in type(error).__name__.lower():
        return "cancelled"
    if "content filtered" in text:
        return "filtered"
    if ("exhausted the output budget" in text or "incomplete streamed tool" in text
            or "no usable answer or tool call" in text or "missing streamed tool calls" in text):
        return "incomplete"
    if "timeout" in text or "timed out" in text or isinstance(error, TimeoutError):
        return "timeout"
    match = re.search(r"http (\d{3})\b", text)
    if match:
        status = int(match[1])
        if status == 429:
            return "rate_limited"
        if status in (401, 403):
            return "authentication_failed"
        if status == 408 or status >= 500:
            return "upstream_error"
        if 400 <= status < 500:
            return "request_rejected"
    if "stream" in text and ("did not return" in text or "unsupported" in text):
        return "stream_unsupported"
    if "busy" in text or "priority" in text:
        return "busy"
    return "unavailable"


def record(p, error, elapsed_ms, *, clock=time.monotonic, batch_only=False, incomplete=False):
    key, reason = route(p), classify(error)
    if incomplete and reason=="ok":
        reason="incomplete"
    with _LOCK:
        now = clock()
        window = _ROUTES.setdefault(key, Window())
        _ROUTES.move_to_end(key)
        if len(_ROUTES) > 16:
            _ROUTES.popitem(last=False)
        if reason in ("cancelled", "busy"):
            return
        window.samples.append((now, reason, round(elapsed_ms, 1)))
        if batch_only:
            window.batch_until = now + _METRIC_WINDOW
        if reason == "ok":
            window.failures = 0
            window.until = 0
        elif reason == "stream_unsupported":
            window.batch_until = now + _METRIC_WINDOW
        elif reason in ("timeout", "upstream_error", "unavailable", "rate_limited", "incomplete"):
            if now - window.last_failure > _FAILURE_WINDOW:
                window.failures = 0
            window.last_failure = now
            window.failures += 1
            if window.failures >= 2 or reason == "rate_limited":
                window.until = now + _COOLDOWN


def summary(key, *, clock=time.monotonic):
    with _LOCK:
        now = clock()
        window = _ROUTES.get(key)
        if not window:
            return {}
        samples = [s for s in window.samples if now - s[0] <= _METRIC_WINDOW]
        if not samples:
            return {}
        durations = sorted(s[2] for s in samples if s[1] == "ok")
        def percentile(q):
            return durations[math.ceil(len(durations)*q)-1] if durations else None
        return {"samples": len(samples), "successes": len(durations),
                "success_p50_ms": percentile(.5), "success_p95_ms": percentile(.95),
                "age_s": round(max(0, now - samples[-1][0]), 2),
                "last_outcome": samples[-1][1],
                "cooldown_s": max(0, math.ceil(window.until-now)),
                "batch_only_s": max(0, math.ceil(window.batch_until-now))}


def seconds(key, default):
    try:
        value = int(os.getenv("STARLIGHT_" + key + "_TIMEOUT_S", ""))
        return value if 2 <= value <= 120 else default
    except ValueError:
        return default
