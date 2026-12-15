"""Shared startup preference for UI, microphone turns and TTS warmup."""
import json
import os
import time
from pathlib import Path


def preference_path():
    root = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    return root / "starlight/tui/persona.json"


def preferred_persona(path=None, *, valid=("moonlight", "zero_two")):
    path = Path(path) if path is not None else preference_path()
    for candidate, field in ((path, "persona"), (path.with_name("setup.json"), "voice")):
        try:
            entry = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(entry, dict):
            choice = entry.get(field)
            if isinstance(choice, str) and choice in valid:
                return choice
    return None


def set_preferred_persona(persona, path=None):
    """Persist a canonical persona before applying it to a live pipeline/UI.

    Raises ValueError for invalid choices and StorageError(OSError) on failed
    persistence. StorageError.committed marks post-commit durability uncertainty.
    """
    if type(persona) is not str or persona not in ("moonlight", "zero_two"):
        raise ValueError("persona must be moonlight or zero_two")
    try:
        from .atomic_preferences import update_json
    except ImportError:
        from atomic_preferences import update_json
    target = Path(path) if path is not None else preference_path()
    update_json(target, lambda current: {**current, "persona": persona, "ts": time.time()})
    return persona
