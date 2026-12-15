"""Apply validated settings to the running voice pipeline with exact acknowledgements.

The HTTP boundary owns authorization, validation, serialization, and persistence.
External stores retain their own ownership; failures never become success badges.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


class SettingUnavailable(RuntimeError):
    """A setting needs a component or capability that is not available."""


def apply(body, *, config, pipeline, mic_update):
    """Apply a normalized request and return acknowledged values and field errors."""
    changed = {}

    def attempt(key, operation):
        try:
            changed[key] = operation()
        except SettingUnavailable as exc:
            changed[key + "_error"] = str(exc)
        except Exception as exc:
            logger.warning("Setting %s failed (%s)", key, type(exc).__name__)
            changed[key + "_error"] = (
                "Preference was committed but durability is unconfirmed; inspect before retrying."
                if getattr(exc, "committed", False) else "Could not apply " + key + ".")

    def assign(section, key, value, component=None):
        if component is not None:
            target = getattr(pipeline, component, None)
            if target is None:
                raise SettingUnavailable(component + " is not available.")
            setattr(target, key, value)
            if getattr(target, key) != value:
                raise SettingUnavailable(component + " did not accept the change.")
        config.setdefault(section, {})[key] = value
        return value

    if "execution_access" in body:
        def access():
            from desktop.access import set_mode, mode
            set_mode(body["execution_access"])
            return mode()
        attempt("execution_access", access)

    if "mic_muted" in body or "mic_user_muted" in body:
        try:
            changed.update(mic_update(body))
        except Exception as exc:
            logger.warning("Microphone update failed (%s)", type(exc).__name__)
            for key in ("mic_muted","mic_user_muted"):
                if key in body:changed[key+"_error"] = "Could not update the microphone state."

    if "listen_all" in body or "wake_enabled" in body:
        def listen():
            selected = body.get("listen_all", not body.get("wake_enabled", True))
            pipeline._apply_listen_all(selected)
            actual = bool(pipeline.listen_all)
            if actual != selected:
                raise SettingUnavailable("Wake mode was not applied.")
            config["listen_all"] = actual
            return actual
        attempt("listen_all", listen)
        if "wake_enabled" in body and "listen_all" in changed:
            changed["wake_enabled"] = not changed["listen_all"]

    if "wake_words" in body:
        def words():
            import wake_words
            return wake_words.set_wake_words(body["wake_words"])
        attempt("wake_words", words)

    for section, component, keys in (
        ("vad", "vad", ("silence_threshold", "speech_confidence")),
        ("vad_gate", "vad_gate", ("speech_on", "warmup_frames")),
        ("barge_in", "barge_in", ("rms_threshold", "rms_duration")),
    ):
        for key in keys:
            if key in body.get(section, {}):
                value = body[section][key]
                attempt(section + "." + key,
                        lambda s=section, k=key, v=value, c=component: assign(s, k, v, c))

    for key in ("enabled", "semantic_enabled"):
        if key in body.get("vad", {}):
            value = body["vad"][key]
            component = "vad" if key == "semantic_enabled" else None
            attempt("vad." + key, lambda k=key, v=value, c=component: assign("vad", k, v, c))

    if "wake" in body:
        for who, value in body["wake"]["threshold"].items():
            def threshold(persona=who, requested=value):
                current = dict(config["wake"]["threshold"])
                current[persona] = requested
                pipeline.wake.threshold = current
                config["wake"]["threshold"] = current
                return requested
            attempt("wake.threshold." + who, threshold)

    for section in ("backchannel", "aec", "clap", "heartbeat"):
        if section in body:
            value = body[section]["enabled"]
            attempt(section + ".enabled",
                    lambda s=section, v=value: assign(s, "enabled", v, s))

    if "verify" in body:
        def verifier():
            on = body["verify"]["enabled"]
            target = getattr(pipeline, "verifier", None)
            if target is None:
                raise SettingUnavailable("Speaker verification is not available.")
            if on and (getattr(target, "classifier", None) is None
                       or getattr(target, "owner_embedding", None) is None):
                if not os.path.isfile(getattr(target, "embedding_path", "")):
                    raise SettingUnavailable("Enroll your voice before enabling speaker verification.")
                target.load()
                if (getattr(target, "classifier", None) is None
                        or getattr(target, "owner_embedding", None) is None):
                    raise SettingUnavailable("The speaker verification model could not be loaded.")
            target.enabled = on
            if bool(target.enabled) != on:
                raise SettingUnavailable("Speaker verification did not accept the change.")
            config.setdefault("verify", {})["enabled"] = on
            return on
        attempt("verify.enabled", verifier)

    if "persona" in body:
        def persona():
            from persona_preference import set_preferred_persona
            who = body["persona"]
            set_preferred_persona(who)
            pipeline.last_wake_persona = who
            try:
                pipeline._predictive_preload_voice(who)
            except Exception:
                logger.debug("Persona saved; optional preload is unavailable")
            return who
        attempt("persona", persona)

    module_flags = {
        "llm_stream": "LLM_STREAM_ENABLED", "predict": "PREDICT_ENABLED",
        "llm_reasoning": "LLM_REASONING_ENABLED", "fast_reply": "FAST_REPLY_ENABLED",
        "tts_engine": "TTS_ENGINE",
    }
    for key in ("voice_loop", "chat_speak", "asr_streaming", *module_flags):
        if key not in body:
            continue
        def flag(name=key):
            value = body[name]
            if name in module_flags:
                import voice_loop
                setattr(voice_loop, module_flags[name], value)
            config[name] = value
            return value
        attempt(key, flag)

    if "tts_stream" in body:
        def streaming():
            from tts_runtime import set_streaming
            try:
                actual = set_streaming(body["tts_stream"])
            except RuntimeError as exc:
                # This helper's messages contain only local capability/status text.
                raise SettingUnavailable(str(exc)) from exc
            config["tts_stream"] = actual
            return actual
        attempt("tts_stream", streaming)

    if any(k in body for k in ("asr_backend", "asr_service_http", "asr_service_ws", "asr_legacy_ws")):
        def asr():
            from live_asr import set_asr_config
            return set_asr_config(backend=body.get("asr_backend"),
                                  service_http=body.get("asr_service_http"),
                                  service_ws=body.get("asr_service_ws"),
                                  legacy_ws=body.get("asr_legacy_ws"))
        attempt("asr", asr)

    if "asr_vad_gate" in body or "asr_smart_endpoint" in body:
        def asr_flags():
            from service_asr import set_stream_flags
            return set_stream_flags(vad_gate=body.get("asr_vad_gate"),
                                    smart_endpoint=body.get("asr_smart_endpoint"))
        attempt("asr_stream", asr_flags)

    if any(k in body for k in ("llm_router_url", "llm_local_url", "llm_cloud_model", "llm_local_model")):
        def llm():
            from llm_endpoints import set_llm_config
            return set_llm_config(router_url=body.get("llm_router_url"),
                                  local_url=body.get("llm_local_url"),
                                  cloud_model=body.get("llm_cloud_model"),
                                  local_model=body.get("llm_local_model"))
        attempt("llm", llm)

    if "llm_mode" in body:
        def mode():
            from realtime_voice import set_mode, get_mode
            set_mode(body["llm_mode"])
            return get_mode()
        attempt("llm_mode", mode)

    return changed
