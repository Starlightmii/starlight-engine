"""Endpoint-aware, acknowledged TTS controls for the running voice loop."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

_LOCK = threading.RLock()
_OBSERVED = {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError("The TTS endpoint redirected; update its saved address.")


def base_url():
    from tts_endpoints import get_tts_config
    return str(get_tts_config()["base_url"]).rstrip("/")


def _request(base, payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(base + "/config", data=data,
                                     headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=1.0) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError
        value = json.loads(raw)
        if type(value) is not dict:
            raise ValueError
        return value
    except (OSError, ValueError, urllib.error.HTTPError) as exc:
        raise RuntimeError("Could not read or update the selected TTS endpoint.") from exc


def _observe(base, value):
    actual = value.get("streaming_mode")
    if type(actual) is not bool:
        raise RuntimeError("The selected TTS endpoint does not expose a streaming control.")
    with _LOCK:
        _OBSERVED[base] = {
            "engine": value.get("engine"),
            "streaming_mode": actual,
            "streaming_supported": value.get("engine") != "gsv_lite",
            "streaming_capable": value.get("streaming_capable"),
        }
    return actual


def capabilities():
    from tts_endpoints import get_tts_config
    cfg = get_tts_config()
    base = str(cfg["base_url"]).rstrip("/")
    with _LOCK:
        observed = dict(_OBSERVED.get(base, {}))
    return {**cfg, **observed,
            "streaming_supported": observed.get(
                "streaming_supported", cfg.get("backend") == "gpt_sovits")}


def set_streaming(on):
    """Change the selected backend and read it back before changing module state."""
    if type(on) is not bool:
        raise ValueError("Streaming mode must be a boolean.")
    import voice_loop
    if voice_loop.TTS_ENGINE == "pocket":
        raise RuntimeError("Pocket TTS does not expose this streaming control.")
    return _set_streaming_at(base_url(), on)


def _set_streaming_at(base, on, *, current=None):
    """Read, apply and acknowledge one control against its captured endpoint."""
    import voice_loop
    if current is None:
        current = _request(base)
    actual = _observe(base, current)
    if actual != on:
        if current.get("engine") == "gsv_lite":
            raise RuntimeError("GSV Lite streams internally; it has no global streaming-mode switch.")
        acknowledgement = _request(base, {"streaming_mode": on})
        if (acknowledgement.get("ok") is False or acknowledgement.get("error")
                or "streaming_mode" in acknowledgement.get("ignored", {})
                or "streaming_mode" in acknowledgement.get("read_only", [])):
            raise RuntimeError("The selected TTS endpoint rejected the streaming change.")
        actual = _observe(base, _request(base))
        if actual != on:
            raise RuntimeError("The TTS endpoint did not apply the streaming change.")
    voice_loop.TTS_STREAM_ENABLED = actual
    return actual


def sync_streaming(preferred=None):
    """Read actual startup state, then apply an explicit saved preference if supported."""
    import voice_loop
    if voice_loop.TTS_ENGINE == "pocket":
        voice_loop.TTS_STREAM_ENABLED = False
        return False
    base = base_url()
    current = _request(base)
    actual = _observe(base, current)
    voice_loop.TTS_STREAM_ENABLED = actual
    if preferred is not None and preferred != actual:
        if type(preferred) is not bool:
            raise ValueError("Streaming mode must be a boolean.")
        return _set_streaming_at(base, preferred, current=current)
    return actual
