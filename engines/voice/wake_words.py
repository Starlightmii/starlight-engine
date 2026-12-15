"""Editable wake words — the ASR-based gate (2026-10-17).

The wake word here is NOT an audio model:

  * **FireRed (omnivad) decides speech vs silence** — it is the gate that
    opens and closes recording, nothing more.
  * The audio is transcribed by ASR (:8780), and the **transcript** is what
    gets matched. If a configured wake word is present she answers; if not,
    the utterance is dropped (no reply, no ack).

The words used to be two hardcoded lists in voice_loop
(`_ZT_KW = ["zero two", ...]`, `_ML_KW = ["moonlight", ...]`), so renaming her
meant editing engine source. They are data now:

    explicit process-local override (persist=False)
    state file ~/.local/state/starlight/wake_words.json (POST /config)
    env  STARLIGHT_WAKE_WORDS='{"moonlight": ["hey starlight"]}'
    DEFAULTS (below)

`GET /stats` publishes them, so the TUI can show what she answers to.
"""
from __future__ import annotations

import json
import os
import threading

try:
    from .atomic_preferences import read_json, update_json
except ImportError:
    from atomic_preferences import read_json, update_json

STATE_FILE = os.path.expanduser(
    "~/.local/state/starlight/wake_words.json")
ENV_KEY = "STARLIGHT_WAKE_WORDS"

# Every entry is a SPELLING THE ASR ACTUALLY PRODUCES for her name, because
# the gate matches a transcript: a phonetic near-miss used to be silence.
# "moon lite" is a spelling variant; "mel mite"/"melmite"/"melt mite"/"moon
# mite" were MEASURED mishearings (2026-10-17, gated-turn test: "moonlight"
# came back as "Mel mite"). Fuzzy matching is deliberately NOT used —
# "money" scores 0.429 against "moonlight" on difflib, so any threshold that
# rescues "mel mite" (0.471) also lets unrelated speech through.
DEFAULTS: dict[str, list[str]] = {
    "moonlight": ["moonlight", "moon lite", "moon light",
                  "mel mite", "melmite", "melt mite", "moon mite"],
    "zero_two": ["zero two", "zero2", "002", "zero to", "zero 2",
                 "jiro to", "darling"],
}

_LOCK = threading.Lock()
_runtime: dict[str, list[str]] = {}


def _as_words(value) -> dict[str, list[str]] | None:
    """Coerce a user-supplied mapping into {persona: [word, ...]}.

    Rejects anything that is not a persona → non-empty-string-list mapping:
    a typo here silently deafens her, so it must fail loudly at the write
    instead of at the next utterance.
    """
    if not isinstance(value, dict) or not value:
        return None
    out: dict[str, list[str]] = {}
    for persona, words in value.items():
        if not isinstance(persona, str) or not persona.strip():
            return None
        if isinstance(words, str):
            words = [words]
        if not isinstance(words, (list, tuple)) or not words:
            return None
        # strings only — str(None) is "None", which would silently install a
        # wake word called "none" instead of rejecting the typo
        if any(not isinstance(w, str) for w in words):
            return None
        clean = [w.strip().lower() for w in words if w.strip()]
        if not clean:
            return None
        out[persona.strip().lower()] = clean
    return out or None


def _configured_words(saved) -> dict[str, list[str]]:
    words = _as_words(saved)
    if words:
        return words
    env = os.environ.get(ENV_KEY)
    if env:
        try:
            words = _as_words(json.loads(env))
            if words:
                return words
        except (ValueError, TypeError):
            pass
    return {key: list(value) for key, value in DEFAULTS.items()}


def get_wake_words() -> dict[str, list[str]]:
    """Transient override, otherwise saved explicit words, environment, defaults."""
    with _LOCK:
        if _runtime:
            return {key: list(value) for key, value in _runtime.items()}
    try:
        saved = read_json(STATE_FILE)
    except OSError:
        # Preserve the existing fail-open vocabulary on corrupt/unreadable
        # storage. A later write still reports that storage error explicitly.
        saved = {}
    return _configured_words(saved)


def set_wake_words(value, persist: bool = True) -> dict[str, list[str]]:
    """Apply requested personas without deleting another persona's vocabulary.

    Durable changes commit atomically before changing the runtime view.
    persist=False remains an explicit process-local override for callers/tests.
    """
    words = _as_words(value)
    if not words:
        raise ValueError("wake_words must be {persona: [word, ...]}")
    if type(persist) is not bool:
        raise ValueError("persist must be a boolean")
    with _LOCK:
        if not persist:
            _runtime.clear()
            _runtime.update(words)
            return {key: list(value) for key, value in words.items()}
        def merge(saved):
            return {**{key: list(value) for key, value in DEFAULTS.items()},
                    **_configured_words(saved), **_runtime, **words}
        merged = update_json(STATE_FILE, merge)
        # Durable reads use the file so another process's later save is visible.
        _runtime.clear()
        return {key: list(value) for key, value in merged.items()}


def reset_wake_words() -> None:
    """Clear the explicit transient override; durable choices remain intact."""
    with _LOCK:
        _runtime.clear()


def words_for(persona: str) -> list[str]:
    return list(get_wake_words().get((persona or "").strip().lower(), []))


def match(transcript: str) -> str | None:
    """Which persona the transcript addresses, if any.

    Longest word first so an edited word that contains another ("hey
    moonlight" vs "moonlight") can't be shadowed by the shorter one, and
    zero_two is checked before moonlight only by length — both orders are
    deterministic and the caller just needs *a* hit.
    """
    if not transcript:
        return None
    text = transcript.lower()
    best: tuple[int, str] | None = None
    for persona, words in get_wake_words().items():
        for w in words:
            if w and w in text:
                if best is None or len(w) > best[0]:
                    best = (len(w), persona)
    return best[1] if best else None


def contains_wake_word(transcript: str) -> bool:
    return match(transcript) is not None


def strip_wake_words(transcript: str) -> tuple[str, str | None]:
    """Remove every addressed wake word from the transcript.

    Returns (cleaned_text, persona_addressed). Repeated names all go
    ("zero two zero two" → ""), which is what makes a pure name-call land
    as a wake-only ping instead of a question to the LLM.
    """
    persona = match(transcript)
    if not transcript or persona is None:
        return transcript, None
    out = transcript
    for w in sorted(get_wake_words().get(persona, []), key=len, reverse=True):
        out = out.replace(w, " ")
    for persona2, words in get_wake_words().items():
        if persona2 == persona:
            continue
        for w in sorted(words, key=len, reverse=True):
            out = out.replace(w, " ")
    return " ".join(out.split()), persona