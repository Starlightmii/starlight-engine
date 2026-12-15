"""Pure protocol helpers — validation, event builders, committed/provisional split.

No web, torch, or numpy imports. Unit-testable with zero dependencies.
"""
import secrets
import time

# error codes (shared by HTTP and WS)
INVALID_AUDIO = "invalid_audio"
UNSUPPORTED_FORMAT = "unsupported_format"
UNSUPPORTED_PARAMETER = "unsupported_parameter"
TOO_LONG = "too_long"
BUSY = "busy"
TIMEOUT = "timeout"
CUDA_ERROR = "cuda_error"
NOT_READY = "not_ready"
BACKLOG = "backlog"
BACKLOG_OVERFLOW = "backlog_overflow"
BAD_REQUEST = "bad_request"

WS_AUDIO = {"encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1}


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def error_obj(code, message, retryable=False, request_id=None):
    return {
        "error": {
            "code": code,
            "message": message,
            "retryable": bool(retryable),
            "request_id": request_id,
        }
    }


def error_event(code, message, retryable=False, utterance_id=None):
    return {
        "type": "error",
        "code": code,
        "message": message,
        "retryable": bool(retryable),
        "utterance_id": utterance_id,
    }


def validate_session_start(msg):
    """-> (ok, code, message). Message must be a dict with type=session.start."""
    if not isinstance(msg, dict) or msg.get("type") != "session.start":
        return False, BAD_REQUEST, "first message must be session.start"
    audio = msg.get("audio", {})
    if not isinstance(audio, dict):
        return False, BAD_REQUEST, "audio must be an object"
    for key, want in WS_AUDIO.items():
        if audio.get(key) != want:
            return False, UNSUPPORTED_PARAMETER, f"audio.{key} must be {want!r}"
    vocab = msg.get("vocabulary", [])
    if not isinstance(vocab, list) or not all(isinstance(v, str) for v in vocab):
        return False, BAD_REQUEST, "vocabulary must be a list of strings"
    if any(len(v) > 40 for v in vocab):
        return False, BAD_REQUEST, "vocabulary entries max 40 chars"
    return True, None, None


def validate_session_update(msg):
    if not isinstance(msg, dict) or msg.get("type") != "session.update":
        return False, BAD_REQUEST, "expected session.update"
    vocab = msg.get("vocabulary", [])
    if not isinstance(vocab, list) or not all(isinstance(v, str) for v in vocab):
        return False, BAD_REQUEST, "vocabulary must be a list of strings"
    if any(len(v) > 40 for v in vocab):
        return False, BAD_REQUEST, "vocabulary entries max 40 chars"
    return True, None, None


def split_committed_provisional(text):
    """Split decoded text into (committed, provisional).

    committed = everything up to the last complete word (a word followed by a
    boundary). provisional = the trailing word that a later decode may still
    change. Committed output is append-only by construction.
    """
    if not text:
        return "", ""
    stripped = text.rstrip()
    if not stripped:
        return "", ""
    if stripped != text:
        # decoded text ends on a word boundary: last word is complete
        return stripped, ""
    idx = stripped.rfind(" ")
    if idx == -1:
        return "", stripped
    return stripped[:idx], stripped[idx + 1:]


def _common_prefix_len(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


class LocalAgreement:
    """LocalAgreement-2 stabilisation for streaming partials.

    A streaming decoder re-words its own output as more audio arrives
    ("fourty" -> "forty" -> "fourteen"). Committing every word that merely
    *looks* complete (see split_committed_provisional) makes the UI thrash, so
    a token is held back as provisional until it appears at the same position
    in TWO CONSECUTIVE hypotheses. Only the agreed prefix is committed.

    One instance per utterance: feed it the decoded text of each streaming
    step and it returns the (committed, provisional) pair for that step.
    With enabled=False it degrades to the plain boundary split, so the switch
    can be flipped without changing call sites.
    """

    __slots__ = ("enabled", "prev")

    def __init__(self, enabled=True):
        self.enabled = bool(enabled)
        self.prev = ()

    def reset(self):
        """Forget the previous hypothesis (new utterance)."""
        self.prev = ()

    def update(self, text):
        """text = latest raw decode -> (committed, provisional)."""
        if not self.enabled:
            return split_committed_provisional(text)
        tokens = tuple(text.split())
        agreed = _common_prefix_len(tokens, self.prev)
        # A trailing token with no space after it may still be growing
        # ("assis" -> "assistant"), so never commit it even when it repeats.
        if agreed and agreed == len(tokens) and not text[-1:].isspace():
            agreed -= 1
        self.prev = tokens
        return " ".join(tokens[:agreed]), " ".join(tokens[agreed:])


class AppendOnlyViolation(Exception):
    pass


def check_append_only(previous_committed, committed):
    """Committed text may only grow (prefix check). Raises on violation."""
    if committed and previous_committed and not committed.startswith(previous_committed):
        raise AppendOnlyViolation(f"{committed!r} does not extend {previous_committed!r}")


def partial_event(utterance_id, seq, committed, provisional, audio_end_ms):
    return {
        "type": "transcript.partial",
        "utterance_id": utterance_id,
        "seq": seq,
        "committed": committed,
        "provisional": provisional,
        "audio_end_ms": audio_end_ms,
    }


def final_event(utterance_id, text, audio_start_ms, audio_end_ms, timing, finalizer):
    return {
        "type": "transcript.final",
        "utterance_id": utterance_id,
        "text": text,
        "audio_start_ms": audio_start_ms,
        "audio_end_ms": audio_end_ms,
        "timing": {**timing, "finalizer": finalizer},
    }


def ack_event(rx_frames, processed_frames, dropped_frames, rx_ms):
    """Periodic reader→client accounting (reference ack contract). Clients
    that don't know the type ignore it; the counters also show in /health."""
    return {
        "type": "ack",
        "rx_frames": rx_frames,
        "processed_frames": processed_frames,
        "dropped_frames": dropped_frames,
        "rx_ms": rx_ms,
    }


def utterance_started_event(utterance_id, audio_start_ms):
    return {"type": "utterance.started", "utterance_id": utterance_id,
            "audio_start_ms": audio_start_ms}


def utterance_cancelled_event(utterance_id):
    return {"type": "utterance.cancelled", "utterance_id": utterance_id}


def session_created_event(session_id, config):
    return {"type": "session.created", "session_id": session_id, "config": config}


def session_closed_event(reason):
    return {"type": "session.closed", "reason": reason}


def audio_ms(samples, sample_rate=16000):
    return int(samples * 1000 / sample_rate)


def now_ms():
    return int(time.time() * 1000)
