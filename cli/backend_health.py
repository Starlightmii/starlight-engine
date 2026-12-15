"""Read selected audio endpoint health without default substitution or actions."""
from pathlib import Path
import json
import sys
import urllib.error
import urllib.parse
import urllib.request


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def probe_json(url, timeout=3):
    target = urllib.parse.urlsplit(url)
    if (target.scheme not in ("http", "https") or not target.hostname
            or target.username is not None or target.password is not None
            or target.query or target.fragment or target.port == 0):
        raise ValueError("Invalid health endpoint")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    with opener.open(request, timeout=timeout) as response:
        body = response.read(65537)
    if len(body) > 65536:
        raise ValueError("Health response exceeds limit")
    value = json.loads(body)
    if type(value) is not dict:
        raise ValueError("Health response must be an object")
    return value


def health_ok(data):
    if (type(data) is not dict or data.get("error") or data.get("ok") is False
            or data.get("ready") is False or data.get("model_eval_ok") is False):
        return False
    state = str(data.get("state", "")).lower()
    status = str(data.get("status", "")).lower()
    if state in ("error", "failed", "unloaded", "loading", "warming", "starting",
                 "degraded", "waiting_vram", "worker_warmup", "stopped", "down"):
        return False
    if status in ("error", "failed", "unhealthy", "down"):
        return False
    return (data.get("ok") is True or data.get("ready") is True
            or status in ("ok", "healthy") or state in ("ready", "loaded", "healthy"))


def selected_backend_health():
    """Each target comes from its current registry; failures stay visible."""
    voice = str(Path(__file__).resolve().parents[1] / "engines/voice")
    if voice not in sys.path:
        sys.path.insert(0, voice)
    entries = []
    for kind in ("TTS", "ASR"):
        result = {"kind": kind, "url": None, "healthy": False, "data": None, "error": None}
        try:
            if kind == "TTS":
                from tts_endpoints import get_tts_config
                cfg = get_tts_config()
                result["backend"] = cfg["backend"]
                result["url"] = cfg["base_url"].rstrip("/") + "/health"
            else:
                from asr_watchdog import asr_target
                result["url"], _ = asr_target()
                if not result["url"]:
                    raise ValueError("Selected ASR settings unavailable")
        except Exception:
            result["error"] = "Selected settings unavailable; no default endpoint was probed."
            entries.append(result)
            continue
        try:
            result["data"] = probe_json(result["url"])
            result["healthy"] = health_ok(result["data"])
            if not result["healthy"]:
                result["error"] = "Endpoint did not report a ready, healthy state."
        except Exception as exc:
            result["error"] = "Health could not be confirmed (" + type(exc).__name__ + ")."
        entries.append(result)
    return entries
