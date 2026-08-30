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

REGISTRY_PATH = Path(os.path.expanduser("~/.hermes/moonlight-tts/voices.yaml"))
_MOONLIGHT_DIR = Path(os.path.expanduser("~/.hermes/moonlight-tts"))

_CACHE = None


def load_personas() -> dict:
    """Return the raw personas dict from voices.yaml (cached)."""
    global _CACHE
    if _CACHE is None:
        cfg = yaml.safe_load(open(REGISTRY_PATH))
        _CACHE = cfg["personas"]
    return _CACHE


def persona_names() -> list:
    return sorted(load_personas().keys())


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
    cfg = yaml.safe_load(open(REGISTRY_PATH))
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
