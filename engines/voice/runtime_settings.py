"""Strict config validation and durable preferences owned by the voice loop.

Authorization and applying changes to live objects remain the HTTP handler's
responsibility. External endpoint/provider/persona/access/wake-word stores are
not copied here. Panel ownership is transient; explicit user mute is durable.
"""
from __future__ import annotations

import copy
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import tempfile
import threading
from urllib.parse import urlsplit

VERSION = 1
MAX_BYTES = 65536
UPDATE_LOCK = threading.RLock()
_BOOL = {
    "voice_loop", "chat_speak", "llm_stream", "llm_reasoning", "predict",
    "listen_all", "fast_reply", "tts_stream", "asr_streaming",
    "asr_vad_gate", "asr_smart_endpoint", "mic_muted", "mic_user_muted", "wake_enabled",
}
_DURABLE_FLAT = _BOOL - {"mic_muted", "wake_enabled"} | {"tts_engine"}
_NUMBERS = {
    "vad": {"silence_threshold": (0.1, 5.0), "speech_confidence": (0.05, 0.95)},
    "vad_gate": {"speech_on": (0.05, 0.95), "warmup_frames": (0, 20)},
    "barge_in": {"rms_threshold": (0.01, 1.0), "rms_duration": (0.05, 3.0)},
}
_NESTED_BOOL = {
    "vad": {"enabled", "semantic_enabled"},
    "backchannel": {"enabled"}, "aec": {"enabled"}, "clap": {"enabled"},
    "heartbeat": {"enabled"}, "verify": {"enabled"},
}
_DURABLE_NESTED = set(_NUMBERS) | set(_NESTED_BOOL) | {"wake"}
_ENUMS = {
    "execution_access": {"ask": "ask", "system": "system"},
    "llm_mode": {"local": "local", "omni": "omni", "cloud": "omni", "both": "both"},
    "asr_backend": {"service": "service", "legacy": "legacy"},
    "persona": {"moonlight": "moonlight", "zero_two": "zero_two"},
    "tts_engine": {
        "gsv_lite": "gsv_lite", "gpt-sovits": "gsv_lite",
        "gpt_sovits": "gsv_lite", "sovits": "gsv_lite",
        "pocket": "pocket", "pocket_tts": "pocket",
    },
}
_LLM_URLS = {"llm_router_url", "llm_local_url"}
_MODELS = {"llm_cloud_model", "llm_local_model"}
_ASR_URLS = {
    "asr_service_http": {"http", "https"},
    "asr_service_ws": {"ws", "wss"}, "asr_legacy_ws": {"ws", "wss"},
}
_OWNERS = {"owner", "mic_owner"}
_KNOWN = (_BOOL | _DURABLE_NESTED | set(_ENUMS) | _LLM_URLS
          | _MODELS | set(_ASR_URLS) | _OWNERS | {"wake_words"})


class ValidationError(ValueError):
    """A request is unsupported or malformed; no application should occur."""


class StorageError(OSError):
    """Preference storage failed; committed distinguishes post-replace errors."""
    def __init__(self, message, *, committed=False):
        super().__init__(message)
        self.committed = bool(committed)


def _fail(field, message):
    # Never echo caller-supplied values (which might contain a credential).
    raise ValidationError(f"{field}: {message}")


def _text(value, field, limit=200):
    if type(value) is not str:
        _fail(field, "must be a string")
    value = value.strip()
    if not value or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        _fail(field, "must be nonempty, bounded text without control characters")
    return value


def _boolean(value, field):
    if type(value) is not bool:
        _fail(field, "must be a JSON boolean")
    return value


def _number(value, field, bounds, *, integer=False):
    if type(value) not in ((int,) if integer else (int, float)):
        _fail(field, "must be an integer" if integer else "must be a number")
    if not bounds[0] <= value <= bounds[1] or not math.isfinite(value):
        _fail(field, f"must be finite and between {bounds[0]} and {bounds[1]}")
    return value if integer else float(value)


def _object(value, field):
    if type(value) is not dict or not value or any(type(k) is not str for k in value):
        _fail(field, "must be a nonempty JSON object with string keys")
    return value


def _asr_url(value, field):
    value = _text(value, field, 2048)
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if (parsed.scheme not in _ASR_URLS[field] or not parsed.hostname
                or any(c.isspace() for c in value)
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment
                or (port is not None and not 1 <= port <= 65535)):
            raise ValueError
    except ValueError:
        _fail(field, "must be a valid endpoint URL without credentials, query or fragment")
    return parsed.geturl().rstrip("/")


def _llm_url(value, field):
    value = _text(value, field, 2048)
    # The endpoint owner supplies the same pure URL policy used at commit.
    from brain.provider import base_url
    try:
        return base_url(value)
    except ValueError:
        _fail(field, "is not an accepted provider base URL")


def _wake_words(value):
    value = _object(value, "wake_words")
    if "words" in value:
        if set(value) != {"words"}:
            _fail("wake_words", "wrapper accepts only words")
        value = _object(value["words"], "wake_words.words")
    if set(value) - {"moonlight", "zero_two"}:
        _fail("wake_words", "contains an unsupported persona")
    result = {}
    for persona, words in value.items():
        if type(words) is str:
            words = [words]
        if type(words) is not list or not 1 <= len(words) <= 64:
            _fail("wake_words", "requires one to 64 phrases per persona")
        result[persona] = [_text(word, "wake_words", 256).lower() for word in words]
    return result


def validate_updates(body):
    """Return a normalized copy, or reject the entire request before mutation."""
    body = _object(body, "config")
    if set(body) - _KNOWN:
        raise ValidationError("Unsupported config field")
    result = {}
    for key, value in body.items():
        if key in _BOOL:
            result[key] = _boolean(value, key)
        elif key in _ENUMS:
            selected = _text(value, key).lower()
            if selected not in _ENUMS[key]:
                _fail(key, "has an unsupported choice")
            result[key] = _ENUMS[key][selected]
        elif key in _OWNERS:
            result[key] = _text(value, key, 128)
        elif key in _LLM_URLS:
            result[key] = _llm_url(value, key)
        elif key in _MODELS:
            result[key] = _text(value, key)
        elif key in _ASR_URLS:
            result[key] = _asr_url(value, key)
        elif key == "wake_words":
            result[key] = _wake_words(value)
        elif key == "wake":
            value = _object(value, key)
            if set(value) != {"threshold"}:
                _fail(key, "only threshold is supported")
            thresholds = _object(value["threshold"], "wake.threshold")
            if set(thresholds) - {"moonlight", "zero_two"}:
                _fail("wake.threshold", "contains an unsupported persona")
            result[key] = {"threshold": {
                persona: _number(number, "wake.threshold", (0.01, 1.0))
                for persona, number in thresholds.items()
            }}
        else:
            value = _object(value, key)
            numbers = _NUMBERS.get(key, {})
            booleans = _NESTED_BOOL.get(key, set())
            if set(value) - (set(numbers) | booleans):
                _fail(key, "contains an unsupported or read-only field")
            result[key] = {}
            for subkey, item in value.items():
                field = key + "." + subkey
                if subkey in booleans:
                    result[key][subkey] = _boolean(item, field)
                else:
                    result[key][subkey] = _number(
                        item, field, numbers[subkey],
                        integer=(field == "vad_gate.warmup_frames"))
    if _OWNERS & result.keys():
        if "mic_muted" not in result:
            _fail("owner", "is supported only with a microphone lease update")
        if len(_OWNERS & result.keys()) > 1 and result["owner"] != result["mic_owner"]:
            _fail("owner", "and mic_owner must agree when both are supplied")
    if ("wake_enabled" in result and "listen_all" in result
            and result["listen_all"] != (not result["wake_enabled"])):
        _fail("wake_enabled", "conflicts with listen_all")
    return result


def durable_updates(body):
    """Select main-owned preferences; external stores and leases are excluded."""
    if type(body) is dict and not body:
        return {}
    validated = validate_updates(body)
    result = {k: copy.deepcopy(v) for k, v in validated.items()
              if k in _DURABLE_FLAT or k in _DURABLE_NESTED}
    if "wake_enabled" in validated:
        result["listen_all"] = not validated["wake_enabled"]
    return result


def _merge(target, updates):
    for key, value in updates.items():
        if isinstance(value, dict):
            current = target.setdefault(key, {})
            if not isinstance(current, dict):
                raise ValidationError("Stored preference structure is invalid")
            _merge(current, value)
        else:
            target[key] = copy.deepcopy(value)
    return target


def _stored(settings):
    if type(settings) is not dict:
        raise ValidationError("Stored runtime settings must be an object")
    if not settings:
        return {}
    if set(settings) - (_DURABLE_FLAT | _DURABLE_NESTED):
        raise ValidationError("Stored runtime settings contain externally owned or transient fields")
    return validate_updates(settings)


def state_path():
    root = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    return root / "starlight/runtime-settings.json"


def _check_file(fd):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        raise StorageError("Runtime preference files must be private regular owner files")
    if info.st_size > MAX_BYTES:
        raise StorageError("Runtime preference file exceeds the size limit")


def load(path=None):
    """Read durable preferences only. Missing is empty; corrupt/unsafe is an error."""
    path = Path(path) if path is not None else state_path()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise StorageError("Could not open runtime preferences safely") from exc
    try:
        _check_file(fd)
        raw = os.read(fd, MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise StorageError("Runtime preference file exceeds the size limit")
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValidationError("Runtime preference file is malformed") from exc
    if (type(data) is not dict or set(data) != {"version", "settings"}
            or type(data["version"]) is not int or data["version"] != VERSION):
        raise ValidationError("Runtime preference file has an unsupported format")
    return _stored(data["settings"])


def persist_updates(body, path=None):
    """Merge validated preferences atomically; never persist a transient lease.

    Call only with successfully applied settings, preferably the output of
    acknowledged_updates(). UPDATE_LOCK may also wrap the handler's apply/save
    sequence. The file lock prevents lost merges across writers/processes.
    """
    updates = durable_updates(body)  # all validation precedes filesystem mutation
    path = Path(path) if path is not None else state_path()
    if not updates:
        return load(path)
    with UPDATE_LOCK:
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageError("Could not prepare the runtime preference directory") from exc
        lock_path = path.with_name("." + path.stem + ".lock")
        try:
            lockfd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as exc:
            raise StorageError("Could not lock runtime preferences safely") from exc
        temporary = None
        committed = False
        try:
            _check_file(lockfd)
            fcntl.flock(lockfd, fcntl.LOCK_EX)
            merged = _merge(load(path), updates)
            payload = (json.dumps({"version": VERSION, "settings": merged},
                                  ensure_ascii=False, sort_keys=True,
                                  indent=2, allow_nan=False) + "\n").encode("utf-8")
            if len(payload) > MAX_BYTES:
                raise ValidationError("Runtime preferences exceed the size limit")
            fd, name = tempfile.mkstemp(prefix=".runtime-settings-", dir=path.parent)
            temporary = Path(name)
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            committed = True
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            return copy.deepcopy(merged)
        except OSError as exc:
            if isinstance(exc, StorageError):
                raise
            raise StorageError(
                "Runtime preferences were committed but durability sync failed; inspect before retrying"
                if committed else "Could not persist runtime preferences",
                committed=committed) from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            os.close(lockfd)


def _leaves(mapping, prefix=()):
    for key, value in mapping.items():
        if isinstance(value, dict):
            yield from _leaves(value, prefix + (key,))
        else:
            yield prefix + (key,), value


def _ack_value(changed, path):
    aliases = {"asr_vad_gate": ("asr_stream", "vad_gate"),
               "asr_smart_endpoint": ("asr_stream", "smart_endpoint")}
    if len(path) == 1 and path[0] in aliases and path[0] not in changed:
        path = aliases[path[0]]
    dotted = ".".join(path)
    if dotted in changed:
        return changed[dotted]
    value = changed
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def _same_value(actual, expected):
    if type(expected) is float:
        try:
            return (type(actual) in (int, float) and math.isfinite(actual)
                    and float(actual) == expected)
        except OverflowError:
            return False
    return type(actual) is type(expected) and actual == expected


def _failed_acknowledgement(changed, path):
    if "error" in changed:
        return True
    groups = {".".join(path[:length]) for length in range(1, len(path) + 1)}
    if path[0] in ("asr_vad_gate", "asr_smart_endpoint"):
        groups.add("asr_stream")
    for group in groups:
        if group + "_error" in changed:
            return True
        nested = _ack_value(changed, tuple(group.split(".")))
        if isinstance(nested, dict) and ("error" in nested or "errors" in nested):
            return True
    errors = changed.get("errors")
    if isinstance(errors, dict):
        return bool(groups & set(errors))
    # An unlocalized aggregate error does not identify reliable saved groups.
    return errors is not None


def acknowledged_updates(body, changed):
    """Keep only durable requested values exactly acknowledged by the backend."""
    requested = durable_updates(body)
    if type(changed) is not dict:
        raise ValidationError("Config acknowledgement must be an object")
    result = {}
    for path, expected in _leaves(requested):
        if _failed_acknowledgement(changed, path):
            continue
        actual = _ack_value(changed, path)
        if path == ("listen_all",) and "wake_enabled" in body and actual is None:
            wake_ack = changed.get("wake_enabled")
            if type(wake_ack) is bool:
                actual = not wake_ack
        if _same_value(actual, expected):
            nested = result
            for key in path[:-1]:
                nested = nested.setdefault(key, {})
            nested[path[-1]] = copy.deepcopy(expected)
    return result


def successful_updates(body, changed):
    """Public integration alias for exact, error-aware acknowledgement filtering."""
    return acknowledged_updates(body, changed)


def bootstrap_config(config, saved=None):
    """Overlay CONFIG before constructing VoicePipeline; return the loaded copy."""
    saved = load() if saved is None else _stored(saved)
    _merge(config, saved)
    return copy.deepcopy(saved)


def apply_module_flags(saved, voice_module=None, asr_module=None):
    """Restore existing module flags only; do not change external endpoint stores.

    The caller must separately honor heartbeat/verifier initialization and avoid
    a later TTS warmup read overwriting an explicitly saved tts_stream choice.
    """
    saved = _stored(saved)
    voice_flags = {
        "llm_stream": "LLM_STREAM_ENABLED", "llm_reasoning": "LLM_REASONING_ENABLED",
        "predict": "PREDICT_ENABLED", "fast_reply": "FAST_REPLY_ENABLED",
        "tts_stream": "TTS_STREAM_ENABLED", "tts_engine": "TTS_ENGINE",
    }
    selected = {key: saved[key] for key in voice_flags if key in saved}
    if selected:
        if voice_module is None:
            import voice_loop as voice_module
        for key, value in selected.items():
            setattr(voice_module, voice_flags[key], value)
    asr_flags = {target: saved[key] for key, target in (
        ("asr_vad_gate", "vad_gate"), ("asr_smart_endpoint", "smart_endpoint"))
        if key in saved}
    if asr_flags:
        if asr_module is None:
            import service_asr as asr_module
        asr_module.set_stream_flags(**asr_flags)
    return {**selected, **{key: saved[key] for key in
            ("asr_vad_gate", "asr_smart_endpoint") if key in saved}}
