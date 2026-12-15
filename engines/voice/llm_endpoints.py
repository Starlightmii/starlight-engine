"""LLM endpoint registry — TUI-editable (F5), runtime-applied.

Saved owner preferences are canonical across the UI, CLI and service restart:
STATE_FILE > in-process fallback > environment > DEFAULTS.
The voice loop reads the config at call time, so an F5 edit applies from the
next turn without an engine restart.

Keys:
    router_url   base URL of the OmniRouter (cloud) — default :20128
    local_url    base URL of the local MiniCPM server — default :8081
    cloud_model  model id sent to the router (llm_mode omni/both)
"""

import json
import logging
import os
import threading

logger = logging.getLogger("moonlight.llm_endpoints")

STATE_FILE = os.path.expanduser("~/.local/state/starlight/llm_endpoints.json")

DEFAULTS = {
    "router_url": "http://127.0.0.1:20128/v1",
    "local_url": "http://127.0.0.1:8081/v1",
    "local_model": "auto",
    "cloud_model": "Google-gemini-ultra-faster",  # T5: cloud primary
}
_ENV_KEYS = {
    "router_url": "LLM_ROUTER_URL",
    "local_url": "LLM_LOCAL_URL",
    "local_model": "LLM_LOCAL_MODEL",
    "cloud_model": "MOONLIGHT_LLM_MODEL",
}
_URL_KEYS = ("router_url", "local_url")
_runtime: dict = {}
_LOCK = threading.RLock()


def _read_state_file() -> dict:
    from atomic_preferences import read_json
    values = read_json(STATE_FILE)
    # A missing file uses defaults; damaged saved settings must not silently
    # select an unrelated endpoint or model.
    return {key: _validate(key, value) for key, value in values.items()
            if key in DEFAULTS}


def _effective(key: str, state=None) -> str:
    # A saved UI/CLI choice must survive a restart and be visible in another
    # process. Service environment defaults cannot silently replace it.
    val = (state if state is not None else _read_state_file()).get(key)
    if isinstance(val, str) and val.strip():
        return val
    if key in _runtime:
        return _runtime[key]
    env = os.environ.get(_ENV_KEYS[key], "").strip()
    return env if env else DEFAULTS[key]


def _validate(key: str, value: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    v = value.strip()
    if not v:
        raise ValueError(f"{key} must not be empty")
    if key in _URL_KEYS:
        from brain.provider import base_url
        return base_url(v)
    if len(v)>200 or any(ord(c)<32 for c in v):
        raise ValueError("Invalid model identifier")
    return v


def set_llm_config(router_url=None, local_url=None, cloud_model=None, local_model=None) -> dict:
    """Apply + persist endpoint changes. Returns the effective config."""
    incoming = {"router_url": router_url, "local_url": local_url,
                "cloud_model": cloud_model, "local_model": local_model}
    updates = {k: _validate(k, v) for k, v in incoming.items()
               if v is not None}
    if not updates:
        return get_llm_config()
    from atomic_preferences import update_json
    committed_updates = dict(updates)
    def merge(state):
        state = {key: _validate(key, value) for key, value in state.items()
                 if key in DEFAULTS}
        current = {key: _effective(key, state) for key in DEFAULTS}
        merged = {key: updates.get(key, current[key]) for key in DEFAULTS}
        if ("local_url" in updates and updates["local_url"] != current["local_url"]
                and "local_model" not in updates):
            merged["local_model"] = "auto"
            committed_updates["local_model"] = "auto"
        return merged
    with _LOCK:
        # Serialize cooperating processes as well as threads; publish runtime
        # values only after the durable merge succeeds.
        update_json(STATE_FILE, merge)
        _runtime.update(committed_updates)
        logger.info("[LLM_EP] endpoint/model preferences updated")
        return get_llm_config()


def _health_url(base: str) -> str:
    """scheme://netloc/health — servers expose /health at the root, not /v1."""
    from brain.model_discovery import server_root
    return server_root(base) + "/health"


def get_llm_config() -> dict:
    """Effective LLM routing: bases, derived chat/health URLs, model id."""
    with _LOCK:
        state = _read_state_file()
        cfg = {k: _effective(k, state) for k in DEFAULTS}
    cfg["router_chat"] = f"{cfg['router_url']}/chat/completions"
    cfg["local_chat"] = f"{cfg['local_url']}/chat/completions"
    cfg["router_health"] = _health_url(cfg["router_url"])
    cfg["local_health"] = _health_url(cfg["local_url"])
    cfg["state_file"] = STATE_FILE
    return cfg
