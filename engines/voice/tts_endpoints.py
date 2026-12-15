"""TTS endpoint + backend registry for the Starlight voice TUI (F5).

Mirrors the convention established by ``engines/voice/live_asr.py`` for the ASR
side: DEFAULTS -> env override -> runtime cache -> persisted JSON, with the
same validate/persist semantics so the two screens behave identically.

Scope: TTS only. This module never touches ASR or LLM configuration.

Resolution order for every key (first non-empty wins):

    saved JSON -> runtime cache -> environment -> DEFAULTS

Backends
--------
``gsv_lite``    GSV-TTS-Lite — the ACTIVE engine (default, :9880).
``gpt_sovits``  the known-good Moonlight engine (:9880). Stopped but fully
                recoverable; see scripts/rollback_tts.sh.

There is deliberately no pocket backend: pocket-tts was removed from this
project (2026-10-17) once GSV-TTS-Lite replaced it as the only TTS engine.

Both remaining backends share :9880. Only one is *active*, and they are
mutually exclusive at the socket. Selection here records intent — it does not
start or stop a service. Use ``engines/tts/run_lite_tts.sh`` (terminal) or
``scripts/rollback_tts.sh``.
"""
from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path

try:
    from .atomic_preferences import read_json, update_json
except ImportError:
    from atomic_preferences import read_json, update_json

logger = logging.getLogger(__name__)

STATE_FILE = Path.home() / ".local/state/starlight/tts_endpoints.json"

#: Known-good Moonlight engine port — must match runtime/moonlight-tts.service.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = "9880"

DEFAULTS: dict[str, str] = {
    # gsv_lite is the ACTIVE engine as of 2026-10-17: GPT-SoVITS is stopped
    # (fully recoverable via scripts/rollback_tts.sh). Both serve :9880, so
    # this default points at a live endpoint either way.
    "backend": "gsv_lite",
    "host": DEFAULT_HOST,
    "port": DEFAULT_PORT,
}

BACKENDS = ("gsv_lite", "gpt_sovits")

#: backend -> default port. Both share 9880 because gsv_lite is a drop-in
#: replacement: switching backends must not move the endpoint, so clients and
#: the F5 rows keep working unchanged.
BACKEND_PORTS = {"gpt_sovits": "9880", "gsv_lite": "9880"}

_ENV_KEYS = {
    "backend": "TTS_BACKEND",
    "host": "TTS_HOST",
    "port": "TTS_PORT",
}

_runtime: dict[str, str] = {}


def _read_state_file() -> dict:
    return read_json(STATE_FILE)


def _resolved(saved: dict) -> dict:
    """Resolve one coherent saved snapshot; explicit saved choices win."""
    result = {}
    for key in DEFAULTS:
        value = saved.get(key)
        if value is None:
            value = _runtime.get(key)
        if value is None:
            value = os.environ.get(_ENV_KEYS[key], "").strip() or DEFAULTS[key]
        result[key] = _validate(key, value)
    return result


def _effective(key: str) -> str:
    return _resolved(_read_state_file())[key]


def _validate(key: str, value: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{key} must be a string")
    v = value.strip()
    if key == "backend":
        v = v.lower()
        if v not in BACKENDS:
            raise ValueError("backend must be one of " + "|".join(BACKENDS))
        return v
    if key == "port":
        if not v.isascii() or not v.isdigit() or not (1 <= int(v) <= 65535):
            raise ValueError("port must be 1-65535")
        return str(int(v))
    if key == "host":
        if not v or len(v) > 253 or any(c.isspace() or ord(c) < 32 for c in v):
            raise ValueError("host must be a bounded hostname or IP address")
        if ":" in v:
            try:
                address = ipaddress.ip_address(v.strip("[]"))
            except ValueError as exc:
                raise ValueError("host must not contain a scheme or port") from exc
            if address.version != 6:
                raise ValueError("host must be a bare hostname or IP address")
            return "[" + str(address) + "]"
        if any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for c in v):
            raise ValueError("host must be a bare hostname or IP address")
        return v
    raise ValueError("Unsupported TTS endpoint field")


def _config(cfg: dict) -> dict:
    cfg = dict(cfg)
    cfg["base_url"] = f"http://{cfg['host']}:{cfg['port']}"
    expected = BACKEND_PORTS.get(str(cfg["backend"]), "")
    cfg["expected_port_for_backend"] = expected
    cfg["port_matches_backend"] = expected == cfg["port"]
    return cfg


def get_tts_config() -> dict:
    """Effective TTS routing derived from one coherent preference-file snapshot."""
    return _config(_resolved(_read_state_file()))


def set_tts_config(backend=None, host=None, port=None) -> dict:
    """Save endpoint changes atomically before changing the in-process view.

    Backends sharing a default port preserve an explicitly selected endpoint.
    Selecting a registry entry does not start, stop, or convert a TTS service.
    """
    incoming = {"backend": backend, "host": host, "port": port}
    updates = {k: _validate(k, v) for k, v in incoming.items()
               if v is not None}
    if not updates:
        return get_tts_config()

    def merge(saved):
        current = _resolved(saved)
        changed = dict(updates)
        if "backend" in changed and "port" not in changed:
            wanted = BACKEND_PORTS.get(changed["backend"], "")
            previous = BACKEND_PORTS.get(current["backend"], "")
            if wanted and wanted != previous:
                changed["port"] = wanted
        return {**current, **changed}

    merged = update_json(STATE_FILE, merge)
    _runtime.update(merged)
    logger.info("[TTS_EP] saved endpoint fields: %s", ", ".join(sorted(updates)))
    return _config(merged)


def reset_tts_config(clear_file: bool = True) -> dict:
    """Persist DEFAULTS, or clear only the in-process cache when requested."""
    if type(clear_file) is not bool:
        raise ValueError("clear_file must be a boolean")
    if clear_file:
        merged = update_json(STATE_FILE, lambda _saved: dict(DEFAULTS))
        _runtime.clear()
        _runtime.update(merged)
        return _config(merged)
    _runtime.clear()
    return get_tts_config()
