"""Shared provider configuration and explicit, credential-safe connection checks.

GET/status never calls a cloud model. A test uses the saved endpoint and returns
one harmless native call; it never dispatches that call to the host tool runner.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

_LOCK = threading.RLock()
_BUSY: dict[str, str] = {}
_OBSERVATIONS = deque(maxlen=20)
TEST_TIMEOUT = 20.0


class SettingsError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _which(value):
    if value not in ("local", "cloud"):
        raise SettingsError("provider must be local or cloud")
    return value


def _mode(value):
    if not isinstance(value, str):
        raise SettingsError("mode must be local, cloud, omni or both")
    value = value.strip().lower()
    value = "omni" if value == "cloud" else value
    if value not in ("local", "omni", "both"):
        raise SettingsError("mode must be local, cloud, omni or both")
    return value


def _test_path():
    raw = os.getenv("XDG_STATE_HOME", "")
    root = Path(raw) if raw and Path(raw).is_absolute() else Path.home() / ".local/state"
    return root / "starlight/provider-tests.json"


def _atomic(path, data, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.parent.is_symlink() or path.parent.stat().st_uid != os.getuid():
        raise SettingsError("Provider settings directory is not owned by this account", 500)
    if path.is_symlink():
        raise SettingsError("Provider settings must not be a symbolic link", 500)
    fd, name = tempfile.mkstemp(prefix=".provider-", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _tests():
    path = _test_path()
    try:
        st = path.stat()
        if path.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > 65536:
            return {}
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _configuration(which, cfg=None):
    from . import provider
    from llm_endpoints import get_llm_config
    which = _which(which)
    cfg = get_llm_config() if cfg is None else cfg
    base = provider.base_url(cfg["local_url" if which == "local" else "router_url"])
    model = cfg["local_model" if which == "local" else "cloud_model"]
    if not isinstance(model, str) or not model.strip() or len(model) > 200 or any(ord(c) < 32 for c in model):
        raise SettingsError("A valid model identifier is required")
    key = provider._credential(base)
    identity = hashlib.sha256(json.dumps([base, model, key], ensure_ascii=False).encode()).hexdigest()
    return base, model, key, identity


def _safe_error(error):
    """No upstream response body, credential, request headers or prompt is exposed."""
    text = str(error)
    match = re.search(r"HTTP\s+(\d{3})", text)
    code = int(match.group(1)) if match else getattr(error, "code", None)
    if code in (401, 403):
        return {"code": "authentication_failed", "http_status": code,
                "message": "The endpoint or an upstream provider rejected authentication. Check this API key and any gateway upstream account."}
    if code == 429:
        return {"code": "rate_limited", "http_status": code,
                "message": "The provider is rate limited. Its response was not retried."}
    if code:
        return {"code": "provider_http_error", "http_status": code,
                "message": "The provider returned HTTP " + str(code) + ". Check the API base and model ID."}
    if "cancelled" in text.lower() or "cancelled" in type(error).__name__.lower():
        return {"code":"cancelled","message":"The request was cancelled."}
    from . import provider_health
    kind=provider_health.classify(error)
    if kind=="incomplete":
        return {"code":"incomplete","message":"The provider did not deliver a complete usable answer or tool call. No incomplete tool call was executed."}
    if kind=="filtered":
        return {"code":"filtered","message":"The provider reported that the response was filtered."}
    if "tim" in type(error).__name__.lower() or "timeout" in text.lower() or "timed out" in text.lower():
        return {"code": "timeout", "message": "The connection check did not finish within its deadline."}
    if "busy" in text.lower() or "priority" in text.lower():
        return {"code": "busy", "message": "The inference service is busy. No automatic retry was sent."}
    return {"code": "provider_unavailable", "message": "The provider request failed (" + type(error).__name__ + "). Check the saved endpoint and its service."}


def view(which, cfg=None):
    from . import provider
    which = _which(which)
    try:
        base, model, key, identity = _configuration(which, cfg)
    except (ValueError, OSError, provider.ProviderError):
        return {"provider": which, "base_url": None, "model": None, "configured": False,
                "key_configured": False, "state": "unconfigured", "last_test": None,
                "error": "Provider configuration is invalid or its private credential file is unavailable."}
    with _LOCK:
        saved = _tests().get(which, {})
        result = saved.get("result") if saved.get("identity") == identity else None
        test = dict(result) if isinstance(result, dict) else None
        busy = _BUSY.get(which) == identity
    state = "testing" if busy else "untested"
    if test and not busy:
        state = "ready" if test.get("ok") else "connected" if test.get("reachable") else "error"
    info = {"provider": which, "base_url": base, "model": model, "configured": True,
            "key_configured": bool(key), "state": state, "last_test": test,
            "native_tools": test.get("native_tools") if test else None,
            "reachable": test.get("reachable") if test else None}
    if which == "local":
        detected = provider.local_status(cfg)
        info["configured_model"] = model
        info["model"] = detected.get("model") or model
        info["discovery"] = detected
        if not busy and not test:
            info["state"] = detected.get("state", "untested")
            info["native_tools"] = detected.get("native_tools")
    from . import provider_health
    info["inference_window"] = provider_health.summary(
        provider_health.identity(which, base, info["model"], key))
    return info


def snapshot():
    from . import provider, activity
    from llm_endpoints import get_llm_config
    from realtime_voice import get_mode
    with _LOCK:
        cfg = get_llm_config()
        public = {k: cfg[k] for k in ("router_url", "local_url", "cloud_model", "local_model")}
        selected = get_mode()
        providers = {which: view(which, cfg) for which in ("local", "cloud")}
        last = dict(_OBSERVATIONS[-1]) if _OBSERVATIONS else None
        active = provider.status(cfg=cfg, mode=selected)
        from runtime_telemetry import stamp
        telemetry = stamp()
    tasks = activity.snapshot().get("active", [])
    return {"mode": selected, "config": public, "active": active, "configured": active,
            "providers": providers, "telemetry": telemetry,
            "last_request": last, "running_tasks": [
                {k: row.get(k) for k in ("id", "provider", "model", "display_model", "status")}
                for row in tasks if isinstance(row, dict)]}


def record_use(selected, ok, error=None, elapsed_ms=None, *, reported_model=None, metrics=None):
    """In-process observation of a real inference result, without conversation data."""
    if (not isinstance(reported_model, str) or not reported_model.strip()
            or len(reported_model) > 200
            or any(ord(c) < 32 or ord(c) == 127 for c in reported_model)
            or (selected.key and selected.key in reported_model)):
        reported_model = None
    row = {"provider": selected.name, "base_url": selected.base, "model": selected.model,
           "requested_model": selected.model, "reported_model": reported_model,
           "ok": bool(ok), "checked_at": datetime.now(timezone.utc).isoformat()}
    if isinstance(metrics, dict):
        for field in ("request_bytes", "tool_count", "first_delta_ms", "last_delta_ms", "stream_events", "response_bytes",
                      "prompt_tokens","completion_tokens","reasoning_tokens","request_max_tokens","first_tool_delta_ms",
                      "first_content_delta_ms","first_reasoning_delta_ms"):
            if type(metrics.get(field)) in (int, float) and 0 <= metrics[field] < 1e9:
                row[field] = metrics[field]
        if metrics.get("reasoning_budget_exhausted") is True:
            row["reasoning_budget_exhausted"]=True
        if metrics.get("reasoning_effort") in ("low","medium","high","none"):
            row["reasoning_effort"]=metrics["reasoning_effort"]
        if metrics.get("deadline_phase") in ("first_delta","output","idle","total"):
            row["deadline_phase"]=metrics["deadline_phase"]
        if metrics.get("transport") in ("stream", "batch"):
            row["transport"] = metrics["transport"]
        if metrics.get("finish_reason") in ("stop", "tool_calls", "length", "content_filter"):
            row["finish_reason"] = metrics["finish_reason"]
    if elapsed_ms is not None:
        row["elapsed_ms"] = round(elapsed_ms, 2)
    if error is not None:
        row["error"] = _safe_error(error)
    with _LOCK:
        _OBSERVATIONS.append(row)


def configure(body):
    from . import provider
    import llm_endpoints
    import realtime_voice
    allowed = {"provider", "base_url", "model", "mode", "api_key", "clear_key"}
    if not isinstance(body, dict) or set(body) - allowed or "provider" not in body:
        raise SettingsError("Provide provider and only supported configuration fields")
    which = _which(body["provider"])
    if set(body) == {"provider"}:
        raise SettingsError("Provide at least one configuration change")
    if "base_url" in body and not isinstance(body["base_url"], str):
        raise SettingsError("base_url must be text")
    if "model" in body and not isinstance(body["model"], str):
        raise SettingsError("model must be text")
    if "api_key" in body and not isinstance(body["api_key"], str):
        raise SettingsError("api_key must be text")
    if "clear_key" in body and type(body["clear_key"]) is not bool:
        raise SettingsError("clear_key must be a boolean")
    secret = body.get("api_key", "").strip()
    if len(secret) > 4096 or any(ord(c) < 32 for c in secret):
        raise SettingsError("Invalid API credential")
    if secret and body.get("clear_key"):
        raise SettingsError("Choose either key replacement or explicit key removal")
    selected_mode = _mode(body["mode"]) if "mode" in body else None
    base_field = "local_url" if which == "local" else "router_url"
    model_field = "local_model" if which == "local" else "cloud_model"
    with _LOCK:
        cfg = llm_endpoints.get_llm_config()
        base = provider.base_url(body.get("base_url", cfg[base_field]))
        model = llm_endpoints._validate(model_field, body.get("model", cfg[model_field]))
        updates = {}
        changed = []
        if "base_url" in body:
            updates[base_field] = base
            changed.append(which + ".base_url")
        if "model" in body:
            updates[model_field] = model
            changed.append(which + ".model")
        key_change = bool(secret) or body.get("clear_key") is True
        paths = []
        if key_change:
            provider._keys()  # Validate the existing private store before any mutation.
            paths.append(provider._key_path())
        if updates:
            paths.append(Path(llm_endpoints.STATE_FILE))
        if selected_mode is not None:
            paths.append(Path(realtime_voice.MODE_FILE))
        before = {}
        for path in paths:
            if path.is_symlink():
                raise SettingsError("Provider settings must not be symbolic links", 500)
            before[path] = (path.read_bytes(), path.stat().st_mode & 0o777) if path.exists() else None
        old_runtime = dict(llm_endpoints._runtime)
        try:
            # Bind the key before publishing the endpoint; select the mode last.
            if key_change:
                provider._save_key(base, secret if secret else "")
                changed.append(which + ".key")
            if updates:
                llm_endpoints.set_llm_config(**updates)
            if selected_mode is not None:
                realtime_voice.set_mode(selected_mode)
                changed.append("mode")
        except Exception as exc:
            rollback_failed = False
            for path, previous in reversed(list(before.items())):
                try:
                    if previous is None:
                        path.unlink(missing_ok=True)
                    else:
                        _atomic(path, previous[0], previous[1])
                except (OSError, SettingsError):
                    rollback_failed = True
            llm_endpoints._runtime.clear()
            llm_endpoints._runtime.update(old_runtime)
            if rollback_failed:
                raise SettingsError("A configuration write failed and restoration was incomplete. Inspect saved settings before another change.", 500) from None
            raise SettingsError("Could not persist provider configuration (" + type(exc).__name__ + "). Previous settings were restored.", 500) from None
        return {"ok": True, "changed": changed, "settings": snapshot()}


def test_connection(body):
    from . import provider
    if not isinstance(body, dict) or set(body) != {"provider"}:
        raise SettingsError("Provide only provider: local or cloud")
    which = _which(body["provider"])
    with _LOCK:
        if which in _BUSY:
            raise SettingsError("A check for this provider is already running. No additional request was sent.", 409)
        from llm_endpoints import get_llm_config
        frozen_cfg = get_llm_config()
        _, _, frozen_key, identity = _configuration(which, frozen_cfg)
        _BUSY[which] = identity
    started = time.monotonic()
    result = {"provider": which, "ok": False, "reachable": False, "native_tools": None,
              "tools_executed": 0, "checked_at": datetime.now(timezone.utc).isoformat()}
    try:
        selected = provider.configured("local" if which == "local" else "omni",
                                       cfg=frozen_cfg, key=frozen_key)
        result.update(model=selected.model, base_url=selected.base)
        schema = {"type": "function", "function": {"name": "starlight_connection_test",
            "description": "Return the supplied test word; this check performs no host action.",
            "parameters": {"type": "object", "properties": {"word": {"type": "string"}},
                           "required": ["word"], "additionalProperties": False}}}
        with provider.interruptible(lambda: time.monotonic() - started >= TEST_TIMEOUT):
            choice = selected.request([
                {"role": "user", "content": "Call starlight_connection_test exactly once with word ready."}],
                [schema], False, 160, timeout=TEST_TIMEOUT, require_tool=True,
                preferred_tool="starlight_connection_test")
        result["reachable"] = True
        calls = choice.get("message", {}).get("tool_calls") or []
        valid = False
        if choice.get("finish_reason")=="tool_calls" and len(calls) == 1 and isinstance(calls[0], dict):
            fn = calls[0].get("function", {})
            try:
                arguments = json.loads(fn.get("arguments", ""))
            except (ValueError, TypeError):
                arguments = None
            valid = fn.get("name") == "starlight_connection_test" and arguments == {"word": "ready"}
        result.update(ok=valid, native_tools=valid)
        result["message"] = ("The saved provider responded with the expected native tool call. No host tool was executed."
                             if valid else "The provider responded, but did not return the expected native tool call.")
        if not valid:
            result["error"] = {"code": "native_tool_test_failed", "message": result["message"]}
    except Exception as exc:
        # The explicit connection test uses its own deadline as its sole cancel source.
        if isinstance(exc, provider.ProviderCancelled) and time.monotonic()-started >= TEST_TIMEOUT:
            exc=TimeoutError("Connection check timed out")
        result["error"] = _safe_error(exc)
        result["message"] = result["error"]["message"]
        if result["error"]["code"] == "busy":
            result["reachable"] = None
    finally:
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
        with _LOCK:
            _BUSY.pop(which, None)
            tests = _tests()
            tests[which] = {"identity": identity, "result": result}
            _atomic(_test_path(), json.dumps(tests, indent=2).encode())
    return {"ok": result["ok"], "test": result, "settings": snapshot()}
