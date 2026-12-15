"""Emotion Engine - delivery planning for the Starlight voice assistant.

Separation of concerns (kept deliberately thin so it stays testable):

    LLM          decides WHAT is said            (never touched by this module)
    EmotionPlanner   decides HOW it is delivered  (logical emotion + intensity)
    ProfileRegistry  maps logical emotion -> verified audio + exact transcript
    TTS adapter      turns a validated SpeechPlan into engine parameters

The engine cannot rewrite the response text, cannot choose filesystem paths and
is not coupled to GSV-TTS-Lite internals: it emits a logical `emotion` and a
`style_profile_id`, and only the adapter resolves those to
`spk_audio_path` / `prompt_audio_path` / `prompt_audio_text`.

Neutral is the safe default for planner failure, low confidence, an unknown
style, a missing clip, and technical/serious answers.
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field, asdict
from typing import Any

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_PATH = os.path.join(REPO, "config", "emotion_profiles.yaml")

# Logical vocabulary. Only these are accepted; anything else falls back.
SUPPORTED_EMOTIONS = (
    "neutral", "warm", "happy", "playful", "curious",
    "concerned", "serious", "excited",
)
SUPPORTED_DELIVERIES = ("conversational", "measured", "soft", "brisk")

MIN_CONFIDENCE = 0.35          # below this -> neutral
MAX_INTENSITY = 1.0
HOLD_SEGMENTS = 2              # hysteresis: keep a style for N segments


class EmotionError(RuntimeError):
    """Raised when a plan cannot be resolved at all (never for a fallback)."""


def _finite(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


@dataclass(frozen=True)
class SpeechPlan:
    """Typed contract passed between planning and the TTS adapter."""
    text: str
    persona_id: str
    emotion: str
    intensity: float
    delivery: str
    confidence: float
    style_profile_id: str
    speech_act: str = "statement"
    fallback_reason: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TurnState:
    """Per-turn continuity so the style does not flicker between segments."""
    persona_id: str | None = None
    turn_id: str | None = None
    emotion: str = "neutral"
    segments_held: int = 0
    audio_emitted: bool = False
    cancelled: bool = False
    lock: Any = field(default=None, repr=False)

    def reset(self, persona_id: str | None, turn_id: str | None = None) -> None:
        self.persona_id = persona_id
        self.turn_id = turn_id
        self.emotion = "neutral"
        self.segments_held = 0
        self.audio_emitted = False
        self.cancelled = False


class EmotionProfileRegistry:
    """Single source of truth: config/emotion_profiles.yaml."""

    def __init__(self, path: str = CONFIG_PATH, library: str | None = None):
        self.path = path
        try:
            import yaml
            with open(path, encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # noqa: BLE001
            raise EmotionError(f"cannot read {path}: {exc}") from exc
        self._cfg = cfg
        self._default = cfg.get("defaults") or {}
        roots = self._default.get("asset_roots") or [
            self._default.get("asset_root", "")]
        self.asset_roots = [os.path.realpath(r) for r in roots if r]
        self.asset_root = self.asset_roots[0] if self.asset_roots else ""
        lib_path = library or self._default.get("library", "")
        self._lib: dict = {}
        try:
            import json
            with open(os.path.expanduser(lib_path), encoding="utf-8") as fh:
                self._lib = json.load(fh) or {}
        except Exception:  # noqa: BLE001
            self._lib = {}
        self._personas = cfg.get("personas") or {}

    # -- validation ---------------------------------------------------------
    def _inside_root(self, path: str) -> bool:
        """Path-traversal guard: a resolved reference must live under one of
        the approved asset roots. Rejects anything user-supplied or outside."""
        rp = os.path.realpath(path)
        return any(rp == r or rp.startswith(r + os.sep) for r in self.asset_roots)

    def _resolve_clip(self, spec: str) -> dict | None:
        """`library:<voice>.<emotion>` -> the clip entry, or None."""
        if not spec.startswith("library:"):
            return None
        ref = spec.split(":", 1)[1]
        if "." not in ref:
            return None
        voice, emo = ref.split(".", 1)
        return (self._lib.get(voice) or {}).get(emo)

    def speaker_ref(self, persona_id: str) -> str:
        spec = (self._personas.get(persona_id) or {})
        path = os.path.join(self.asset_root, spec.get("speaker_ref", ""))
        if not os.path.isfile(path) or not self._inside_root(path):
            raise EmotionError(
                f"persona {persona_id!r}: speaker reference missing or outside "
                f"the approved asset root: {path}")
        return path

    def speaker_text(self, persona_id: str) -> str:
        return (self._personas.get(persona_id) or {}).get("speaker_text", "")

    def persona_emotions(self, persona_id: str) -> tuple:
        return tuple(sorted((self._personas.get(persona_id) or {}).get("styles", {})))

    def has_style(self, persona_id: str, emotion: str) -> bool:
        return emotion in ((self._personas.get(persona_id) or {}).get("styles") or {})

    def resolve_style(self, persona_id: str, emotion: str) -> dict:
        """-> {profile_id, prompt_audio_path, prompt_audio_text, intensity}.

        Falls back to the persona neutral profile when the requested style has
        no usable clip. Raises only when the PERSONA is unknown.
        """
        spec = (self._personas.get(persona_id) or None)
        if spec is None:
            raise EmotionError(f"unknown persona {persona_id!r}")
        styles = spec.get("styles") or {}
        chosen = emotion if emotion in styles else self.default_emotion(persona_id)
        meta = styles.get(chosen) or {}
        clip = self._resolve_clip(meta.get("clip", "")) or {}
        path = clip.get("path", "")
        text = (clip.get("text") or "").strip()
        if not path or not text or not os.path.isfile(path) \
                or not self._inside_root(path):
            chosen = self.default_emotion(persona_id)
            meta = styles.get(chosen) or {}
            clip = self._resolve_clip(meta.get("clip", "")) or {}
            path, text = clip.get("path", ""), (clip.get("text") or "").strip()
        if not path or not os.path.isfile(path) or not self._inside_root(path):
            raise EmotionError(
                f"persona {persona_id!r}: no usable style reference audio")
        return {
            "profile_id": f"{persona_id}.{chosen}",
            "emotion": chosen,
            "prompt_audio_path": os.path.realpath(path),
            "prompt_audio_text": text,
            "intensity": _finite(meta.get("intensity"), 0.0),
        }

    def default_emotion(self, persona_id: str) -> str:
        spec = (self._personas.get(persona_id) or {})
        want = self._default.get("neutral_profile", "neutral")
        styles = spec.get("styles") or {}
        return want if want in styles else (
            next(iter(styles), "neutral"))


# Technical / safety content must not get an expressive delivery.
_SERIOUS_HINTS = re.compile(
    r"\b(error|exception|traceback|stack trace|failed|failure|cannot|can't|"
    r"warning|danger|risk|crash|segfault|oom|permission denied|not found|"
    r"diagnos\w+|troubleshoot)\b", re.I)
_ACT_HINTS = {
    "greeting": re.compile(r"^\s*(hey|hi|hello|good (morning|evening|night))\b", re.I),
    "farewell": re.compile(r"\b(goodbye|good ?night|see you|later)\b", re.I),
    "question": re.compile(r"\?\s*$"),
    "apology": re.compile(r"\b(sorry|apolog\w+|my mistake|i was wrong)\b", re.I),
    "reassure": re.compile(r"\b(don't worry|it's fine|all good|i've got you)\b", re.I),
}


class EmotionPlanner:
    """Deterministic, explainable delivery policy. No LLM call per sentence."""

    def __init__(self, registry: EmotionProfileRegistry):
        self.registry = registry

    @staticmethod
    def classify_act(text: str) -> str:
        for act, rx in _ACT_HINTS.items():
            if rx.search(text or ""):
                return act
        return "statement"

    def plan(self, text: str, persona_id: str, *,
             requested_emotion: str | None = None,
             intensity: float | None = None,
             confidence: float | None = None,
             turn_state: TurnState | None = None,
             turn_id: str | None = None) -> SpeechPlan:
        """Never raises: any failure yields the neutral fallback plan."""
        try:
            if persona_id not in (self.registry._personas or {}):
                raise EmotionError(f"unknown persona {persona_id!r}")
            act = self.classify_act(text)
            conf = 1.0 if confidence is None else _finite(confidence, 0.0)
            conf = min(max(conf, 0.0), 1.0)
            emo = (requested_emotion or "").strip().lower() or None
            inten = _finite(intensity, -1.0)
            reason = None

            # Hysteresis: keep the current style for a segment or two.
            if turn_state is not None and emo is None \
                    and turn_state.persona_id == persona_id \
                    and turn_state.segments_held < HOLD_SEGMENTS \
                    and turn_state.emotion != "neutral":
                emo = turn_state.emotion

            if emo is None:
                emo = self._infer(act, text)
            if emo not in SUPPORTED_EMOTIONS:
                reason = f"unsupported emotion {emo!r}" if emo else None
                emo = "neutral"

            serious = bool(_SERIOUS_HINTS.search(text or ""))
            if serious and emo in ("playful", "excited"):
                reason = "serious content; downgraded delivery"
                emo = "serious"
            if conf < MIN_CONFIDENCE and emo != "neutral":
                reason = f"low confidence {conf:.2f}"
                emo = "neutral"
            if not self.registry.has_style(persona_id, emo):
                reason = f"{persona_id} has no style {emo!r}"
                emo = self.registry.default_emotion(persona_id)

            if inten < 0:
                inten = 0.35 if emo != "neutral" else 0.0
            inten = min(max(_finite(inten, 0.0), 0.0), MAX_INTENSITY)
            delivery = "measured" if emo == "serious" else "conversational"

            style = self.registry.resolve_style(persona_id, emo)
            plan = SpeechPlan(
                text=text or "", persona_id=persona_id,
                emotion=style["emotion"], intensity=inten, delivery=delivery,
                confidence=conf, style_profile_id=style["profile_id"],
                speech_act=act, fallback_reason=reason,
            )
            if turn_state is not None:
                turn_state.persona_id = persona_id
                turn_state.turn_id = turn_id or turn_state.turn_id
                turn_state.emotion = plan.emotion
                turn_state.segments_held += 1
            return plan
        except Exception as exc:  # noqa: BLE001 - planner must never break a turn
            fallback = self._safe_neutral(text, persona_id, str(exc))
            return fallback

    @staticmethod
    def _infer(act: str, text: str) -> str:
        return {
            "greeting": "warm", "farewell": "warm", "reassure": "warm",
            "apology": "concerned", "question": "curious",
            "statement": "neutral",
        }.get(act, "neutral")

    def _safe_neutral(self, text: str, persona_id: str, why: str) -> SpeechPlan:
        try:
            style = self.registry.resolve_style(persona_id, "neutral")
            emo, pid = style["emotion"], style["profile_id"]
        except Exception:  # noqa: BLE001
            emo, pid = "neutral", f"{persona_id}.neutral"
        return SpeechPlan(text=text or "", persona_id=persona_id, emotion=emo,
                          intensity=0.0, delivery="conversational", confidence=0.0,
                          style_profile_id=pid, speech_act="statement",
                          fallback_reason=f"planner fallback: {why}")


_REGISTRY: EmotionProfileRegistry | None = None
_PLANNER: EmotionPlanner | None = None


def get_registry() -> EmotionProfileRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = EmotionProfileRegistry()
    return _REGISTRY


def get_planner() -> EmotionPlanner:
    global _PLANNER
    if _PLANNER is None:
        _PLANNER = EmotionPlanner(get_registry())
    return _PLANNER


def resolve_for_tts(plan: SpeechPlan) -> dict:
    """SpeechPlan -> the three GSV-TTS-Lite reference parameters.

    spk_audio_path is ALWAYS the persona's own clip, so changing emotion never
    changes who is speaking.
    """
    reg = get_registry()
    speaker = reg.speaker_ref(plan.persona_id)
    style = reg.resolve_style(plan.persona_id, plan.emotion)
    return {
        "spk_audio_path": speaker,
        "prompt_audio_path": style["prompt_audio_path"],
        "prompt_audio_text": style["prompt_audio_text"],
        "style_profile_id": plan.style_profile_id,
        "intensity": plan.intensity,
    }