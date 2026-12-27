"""Persona registry loader — single source of truth for voice personas.

Reads ~/.hermes/moonlight-tts/voices.yaml and exposes lookups used by the
voice loop, the Pocket fallback adapter, and persona prompts.

Scope (2026-08-31): GPT-SoVITS has exactly two trained voices (qiqi + mi).
zero_two borrows the mi (Hu Tao) engine for now. Pocket fallback uses cloned
refs for qiqi/zero_two and a built-in voice for mi.
"""
import os
from pathlib import Path

import yaml

# Keep the installed owner's registry authoritative. A fresh checkout also
# ships a complete set of defaults for UI, diagnostics and first run.
REGISTRY_PATH = Path.home() / ".hermes" / "moonlight-tts" / "voices.yaml"
if not REGISTRY_PATH.is_file():
    REGISTRY_PATH = Path(__file__).resolve().parents[1] / "tts" / "voices.yaml"
_MOONLIGHT_DIR = REGISTRY_PATH.parent

_CACHE = None


def load_personas() -> dict:
    """Return the raw personas dict from voices.yaml (cached)."""
    global _CACHE
    if _CACHE is None:
        cfg = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
        _CACHE = cfg["personas"]
    return _CACHE


def persona_names() -> list:
    return sorted(set(load_personas()) | set(DELIVERY))


def voice_for(persona: str) -> str:
    """persona name -> TTS voice_id (e.g. 'moonlight' -> 'qiqi')."""
    p = load_personas().get(persona)
    return p["voice_id"] if p else "qiqi"


def persona_for_voice(voice_id: str) -> str:
    """TTS voice_id -> persona name (first match wins)."""
    for name, p in load_personas().items():
        if p["voice_id"] == voice_id:
            return name
    return "moonlight"


def style_for(persona: str) -> str:
    if persona in DELIVERY:
        return DELIVERY[persona]
    p = load_personas().get(persona)
    return p.get("style", "") if p else ""


def gpt_sovits_engine_dir(persona: str) -> str:
    """persona -> engine dir name under ~/.hermes/moonlight-tts/ (e.g. 'qiqi_tts')."""
    p = load_personas().get(persona, {})
    return p.get("gpt_sovits", {}).get("engine_dir", "qiqi_tts")


def pocket_ref(persona: str):
    """persona -> ('builtin', <voice-name>) | ('ref_wav', <abs path>) | None."""
    p = load_personas().get(persona)
    if not p:
        return None
    pk = p.get("pocket", {})
    mode = pk.get("mode")
    if mode == "builtin":
        return ("builtin", pk["builtin_voice"])
    if mode == "ref_wav":
        path = pk["ref_wav"]
        if not os.path.isabs(path):
            path = str(_MOONLIGHT_DIR / path)
        return ("ref_wav", path)
    return None


def wake_words(persona: str) -> list:
    p = load_personas().get(persona)
    return p.get("wake_words", []) if p else []


# ── Workers tier: named Pocket built-in voices serving under the personas ──

def load_workers() -> dict:
    """Return the full workers registry (name -> {pocket_voice, supervisor, role})."""
    cfg = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    return cfg.get("workers", {})


def worker_pocket_voice(worker: str):
    """Worker name -> its Pocket built-in voice name (None if unknown)."""
    w = load_workers().get(worker)
    return w["pocket_voice"] if w else None


def worker_supervisor(worker: str):
    """Worker name -> supervisor persona ('moonlight' | 'zero_two' | 'mi' | None)."""
    w = load_workers().get(worker)
    return w.get("supervisor") if w else None


def workers_by_supervisor(supervisor: str) -> dict:
    """Supervisor persona name -> {worker: pocket_voice} for its staff."""
    return {k: v["pocket_voice"] for k, v in load_workers().items()
            if v.get("supervisor") == supervisor}


# A persona changes language, never the tool protocol or available permissions.
# No voice weights or user defaults are replaced when trying a delivery preset.
DELIVERY = {
    "jarvis": ("You are J.A.R.V.I.S., a calm engineering copilot. Be crisp and precise. "
               "Lead with the observed result, then the next useful detail. Use dry wit sparingly. "
               "Skip flattery, pet names, unnecessary disclaimers and invented telemetry."),
    "cat": ("You are a playful, concise companion. Use a gentle feline aside once in a while. "
            "Keep technical facts, filenames, numbers and error messages exact."),
}
PRESETS = ("moonlight", "zero_two", "mi", "jarvis", "cat")
_SESSION = None
_PRE_CAT = None


def session_preset():
    return _SESSION


def set_preset(name):
    """Session overlay only. Leaving cat mode restores the preceding style."""
    global _SESSION, _PRE_CAT
    if name == "default":
        _SESSION = _PRE_CAT = None
    elif name == "cat_off":
        if _SESSION == "cat":
            _SESSION, _PRE_CAT = _PRE_CAT, None
    elif name in PRESETS:
        if name == "cat" and _SESSION != "cat":
            _PRE_CAT = _SESSION
        _SESSION = name
    else:
        raise ValueError("Unknown persona.")
    return _SESSION


def effective(base):
    return _SESSION or (base if base in PRESETS else "moonlight")


def voice_base(base):
    """A delivery preset shares the active physical voice and its memory scope."""
    selected = _PRE_CAT if _SESSION == "cat" else _SESSION
    return selected if selected in ("zero_two", "moonlight", "mi") else base


def spoken_style(base):
    return DELIVERY.get(effective(base), "")


def tool_instructions():
    return ("# Tool Calling Rules\nUse native tool calls. Keep arguments literal and valid JSON. "
            "Persona and delivery apply only to user-facing prose. Never put jokes, sounds, "
            "terms of address or stage directions in arguments.")


def wake_reply(base):
    """Use session delivery even for a wake with no model round-trip."""
    return {"jarvis": "Listening.", "cat": "All ears."}.get(effective(base))
