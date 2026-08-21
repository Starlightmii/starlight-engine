#!/usr/bin/env python3
"""Shared thinking buffer — live LLM reasoning_content capture (2026-08-21).

The voice loop appends reasoning tokens as the model thinks; the
:8760 `/thinking` endpoint and the TUI poll it for a live view of
Moonlight's inner monologue while a turn is generating.

Thread-safe: the LLM worker thread writes, HTTP handler threads read.
Same process as the voice loop (starlight-voice-loop.service), so the
module-level buffer IS the shared state.
"""
import threading
import time

_LOCK = threading.Lock()
_MAX_CHARS = 8000  # cap buffer; keep the tail (freshest thought)

_STATE = {
    "active": False,        # True while a turn is generating
    "persona": None,
    "text": "",             # accumulated reasoning for the current turn
    "started": 0.0,
    "turns": 0,             # count of turns that produced reasoning
    "last_text": "",        # reasoning from the last completed turn
    "last_persona": None,
    "last_finished": 0.0,
}


def begin(persona=None):
    """Open the buffer for a new turn."""
    with _LOCK:
        _STATE["active"] = True
        _STATE["persona"] = persona
        _STATE["text"] = ""
        _STATE["started"] = time.time()


def append(chunk):
    """Append a reasoning chunk (auto-activates if begin() was missed)."""
    if not chunk:
        return
    with _LOCK:
        if not _STATE["active"]:
            _STATE["active"] = True
            _STATE["started"] = _STATE["started"] or time.time()
        _STATE["text"] = (_STATE["text"] + chunk)[-_MAX_CHARS:]


def end():
    """Close the turn; archive reasoning (if any) as the last thought."""
    with _LOCK:
        if _STATE["text"].strip():
            _STATE["last_text"] = _STATE["text"][-_MAX_CHARS:]
            _STATE["last_persona"] = _STATE["persona"]
            _STATE["last_finished"] = time.time()
            _STATE["turns"] += 1
        _STATE["active"] = False
        _STATE["text"] = ""


def is_active():
    with _LOCK:
        return _STATE["active"]


def snapshot():
    """JSON-safe snapshot for /thinking."""
    with _LOCK:
        s = dict(_STATE)
    if s["active"]:
        s["elapsed"] = round(time.time() - s["started"], 1)
    return s
