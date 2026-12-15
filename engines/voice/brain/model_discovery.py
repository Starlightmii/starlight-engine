"""Discover the local server's actual model; never guess a stale model ID.

Polling is lazy and nonblocking for the UI. A new turn uses a fresh catalog.
No model files are loaded or services restarted by this module.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import PurePosixPath
import threading
import time
from urllib.parse import urlsplit, urlunsplit

POLL_SECONDS = 3.0
MAX_CACHE = 8
_LOCK = threading.RLock()
_CACHE = {}
_INFLIGHT = None
_SEQ = 0


class DiscoveryError(RuntimeError):
    def __init__(self, message, models=()):
        super().__init__(message)
        self.models = tuple(models)


@dataclass(frozen=True)
class ModelInfo:
    model: str
    display_model: str
    models: tuple[str, ...]
    context: int | None
    trained_context: int | None
    quantization: str | None
    llama_cpp: bool
    native_tools: bool | None
    model_file: str | None

    def public(self):
        return {
            "state": "ready",
            "model": self.model,
            "display_model": self.display_model,
            "models": list(self.models),
            "context": self.context,
            "trained_context": self.trained_context,
            "quantization": self.quantization,
            "llama_cpp": self.llama_cpp,
            "native_tools": self.native_tools,
            "model_file": self.model_file,
        }


def server_root(base):
    u = urlsplit(base)
    path = u.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return urlunsplit((u.scheme, u.netloc, path, "", ""))


def _integer(value):
    return value if type(value) is int and 512 <= value <= 100_000_000 else None


def _name(value):
    if isinstance(value, str) and 0 < len(value) <= 1024 and all(ord(c) >= 32 and ord(c) != 127 for c in value):
        return value
    return ""


def probe(base, preferred, fetch):
    catalog = fetch(base + "/models")
    rows = catalog.get("data")
    if not isinstance(rows, list):
        raise DiscoveryError("Local API did not return an OpenAI model catalog")
    indexed = {}
    for row in rows[:256]:
        if isinstance(row, dict) and (ident := _name(row.get("id"))):
            indexed[ident] = row
    if not indexed:
        raise DiscoveryError("No models are advertised by the local API")
    # /props is optional on generic compatible endpoints. For llama.cpp
    # the runtime n_ctx is distinct from the model's training context.
    props = {}
    try:
        value = fetch(server_root(base) + "/props")
        if isinstance(value, dict):
            props = value
    except (RuntimeError, OSError, ValueError):
        pass
    alias = _name(props.get("model_alias"))
    if len(indexed) == 1:
        selected = next(iter(indexed))
    elif preferred != "auto":
        if preferred not in indexed:
            raise DiscoveryError("Selected model is not advertised; choose an available ID or auto in F5", indexed)
        selected = preferred
    elif alias in indexed:
        selected = alias
    else:
        raise DiscoveryError("Multiple models advertised; choose an exact model ID in F5", indexed)
    row = indexed[selected]
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    active_props = props if alias == selected or len(indexed) == 1 and not alias else {}
    caps = active_props.get("chat_template_caps")
    caps = caps if isinstance(caps, dict) else {}
    defaults = active_props.get("default_generation_settings")
    defaults = defaults if isinstance(defaults, dict) else {}
    llama = str(row.get("owned_by", "")).lower() in ("llamacpp", "llama.cpp") or bool(caps)
    context = _integer(defaults.get("n_ctx")) or _integer(meta.get("n_ctx"))
    trained = _integer(meta.get("n_ctx_train"))
    quant = _name(meta.get("ftype")) or None
    path = _name(active_props.get("model_path"))
    filename = PurePosixPath(path).name if path else None
    # If the alias remains the same after swapping weights, the actual
    # GGUF filename still changes on screen. API calls use the exact ID.
    display = filename.removesuffix(".gguf") if filename else selected
    tools = caps.get("supports_tools")
    return ModelInfo(selected, display, tuple(indexed), context, trained, quant,
                     llama, tools if type(tools) is bool else None, filename)


def _key(base, preferred, secret):
    return base, preferred, hashlib.sha256(secret.encode()).hexdigest()


def _begin():
    global _SEQ
    with _LOCK:
        _SEQ += 1
        return _SEQ


def _publish(key, sequence, result):
    with _LOCK:
        previous = _CACHE.get(key)
        if previous is not None and previous[0] > sequence:
            return
        _CACHE[key] = (sequence, time.monotonic(), result)
        while len(_CACHE) > MAX_CACHE:
            oldest = min(_CACHE, key=lambda k: _CACHE[k][1])
            _CACHE.pop(oldest)


def fresh(base, preferred, secret, fetch):
    key = _key(base, preferred, secret)
    sequence = _begin()
    try:
        info = probe(base, preferred, fetch)
    except (RuntimeError, OSError, ValueError) as exc:
        reason = str(exc)[:180] or "Local API unavailable"
        models = list(exc.models) if isinstance(exc, DiscoveryError) else []
        _publish(key, sequence, {"state": "unavailable", "model": None, "models": models, "error": reason})
        raise DiscoveryError(reason) from None
    _publish(key, sequence, info.public())
    return info


def status(base, preferred, secret, fetch):
    """Cheap snapshot; at most one background poll in flight per process."""
    global _INFLIGHT
    key = _key(base, preferred, secret)
    with _LOCK:
        entry = _CACHE.get(key)
        age = time.monotonic() - entry[1] if entry else None
        if (entry is None or age >= POLL_SECONDS) and _INFLIGHT is None:
            token = object()
            _INFLIGHT = token

            def work():
                global _INFLIGHT
                try:
                    fresh(base, preferred, secret, fetch)
                except DiscoveryError:
                    pass
                finally:
                    with _LOCK:
                        if _INFLIGHT is token:
                            _INFLIGHT = None

            threading.Thread(target=work, name="local-model-discovery", daemon=True).start()
        if entry is None:
            return {"state": "detecting", "model": None, "models": []}
        result = dict(entry[2])
        result["age_s"] = round(age, 1)
        # A blocked/offline probe must not advertise an old model as live.
        if age > 12:
            return {"state": "detecting", "model": None, "models": [],
                    "error": "Refreshing local model metadata"}
        return result
