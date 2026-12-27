"""Small trusted-local control client; fresh nonce per write, never replay."""
from __future__ import annotations

import ipaddress
import http.client
import json
import math
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

DEFAULT_BASE = "http://127.0.0.1:8760"
MAX_BYTES = 65536


class ControlError(RuntimeError):
    def __init__(self, message, *, status=None, uncertain=False, response=None):
        super().__init__(message)
        self.status = status
        self.uncertain = bool(uncertain)
        self.response = response


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _base(value):
    if type(value) is not str or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise ControlError("Control API URL must be a loopback HTTP(S) origin")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        local = host == "localhost"
        if host and not local:
            try:
                local = ipaddress.ip_address(host).is_loopback
            except ValueError:
                local = False
        port = parsed.port
        if (parsed.scheme not in ("http", "https") or not local
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                or port is not None and not 1 <= port <= 65535):
            raise ValueError
    except ValueError:
        raise ControlError("Control API URL must be a loopback HTTP(S) origin") from None
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def _timeout(value):
    if type(value) not in (int, float) or not 0 < value <= 300 or not math.isfinite(value):
        raise ControlError("Control request timeout must be finite and positive")
    return float(value)


def _path(value):
    if (type(value) is not str or not value.startswith("/") or value.startswith("//")
            or "#" in value or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        raise ControlError("Control request path is invalid")
    return value


def _opener():
    # Local control traffic must not inherit a remote HTTP(S) proxy.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _decode(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("response too large")
    data = json.loads(raw.decode("utf-8"))
    if type(data) is not dict:
        raise ValueError("response is not an object")
    return data


def _request(opener, req, timeout, *, write):
    try:
        with opener.open(req, timeout=timeout) as response:
            raw = response.read(MAX_BYTES + 1)
        return _decode(raw)
    except urllib.error.HTTPError as exc:
        data = None
        try:
            data = _decode(exc.read(MAX_BYTES + 1))
        except (OSError, ValueError, UnicodeError):
            pass
        # Do not expose permissions payloads (which contain the nonce) on failure.
        facts = data if write else None
        uncertain = bool(write and (
            (data and (data.get("uncertain") or data.get("execution_uncertain")
                       or data.get("committed")))
            or (data is None and not 400 <= exc.code < 500)))
        raise ControlError(
            f"Control request rejected (HTTP {exc.code}); no automatic retry",
            status=exc.code, uncertain=uncertain, response=facts) from None
    except (OSError, ValueError, UnicodeError, http.client.HTTPException) as exc:
        raise ControlError(
            "Control write result is unconfirmed; inspect state before another action"
            if write else "Control API could not return a valid response",
            uncertain=write) from None


def get_json(path, *, timeout=5.0, base_url=DEFAULT_BASE):
    """One bounded read of the trusted local API, with no retries or proxies."""
    base = _base(base_url)
    path = _path(path)
    timeout = _timeout(timeout)
    return _request(_opener(), urllib.request.Request(
        base + path, headers={"Accept": "application/json"}, method="GET"),
        timeout, write=False)


def _post_local(path, payload, *, timeout, base_url):
    """Same local-only, single-write authorization path for all owner controls."""
    if type(payload) is not dict:
        raise ControlError("Control payload must be an object")
    try:
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise ControlError("Config payload is not valid JSON") from None
    if len(encoded) > MAX_BYTES:
        raise ControlError("Config payload exceeds the size limit")
    base = _base(base_url)
    timeout = _timeout(timeout)
    deadline = time.monotonic() + timeout
    opener = _opener()
    permissions = _request(opener, urllib.request.Request(
        base + "/permissions", headers={"Accept": "application/json"}, method="GET"),
        min(timeout, 3.0), write=False)
    token = permissions.get("control_token")
    if (type(token) is not str or not token or len(token) > 512
            or any(ord(c) <= 32 or ord(c) >= 127 for c in token)):
        raise ControlError("Control API did not provide a usable authorization nonce")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ControlError("Control authorization timed out before the write")
    req = urllib.request.Request(base + path, data=encoded, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "X-Starlight-Control": token})
    return _request(opener, req, remaining, write=True)


def post_power(path, payload, *, timeout=150.0, base_url=DEFAULT_BASE):
    if path not in ("/power/mode", "/power/lock", "/power/unlock"):
        raise ControlError("Unknown power control")
    result = _post_local(path, payload, timeout=timeout, base_url=base_url)
    if result.get("ok") is not True or result.get("error"):
        raise ControlError("Power control incomplete. Check status.", response=result)
    return result


def post_config(payload, *, timeout=5.0, base_url=DEFAULT_BASE):
    """Fetch a fresh control nonce, issue exactly one config POST, return facts."""
    if type(payload) is not dict or not payload:
        raise ControlError("Config payload must be a nonempty object")
    result = _post_local("/config", payload, timeout=timeout, base_url=base_url)
    changed = result.get("changed")
    failed = (result.get("ok") is False or result.get("error")
              or result.get("status") in ("error", "failed", "partial", "uncertain")
              or result.get("persisted") is False
              or isinstance(changed, dict) and any(k.endswith("_error") for k in changed))
    if failed:
        raise ControlError("Control API reported that settings were not fully applied",
                           uncertain=bool(result.get("uncertain") or result.get("committed")),
                           response=result)
    if (type(changed) is not dict or not changed
            or not (result.get("ok") is True or result.get("status") == "ok")):
        raise ControlError("Control write acknowledgement is incomplete; inspect current state",
                           uncertain=True, response=result)
    return result
