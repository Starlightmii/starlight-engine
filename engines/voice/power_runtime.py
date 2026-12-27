"""Attach the in-process power/lock coordinator to the existing audio pipeline."""
from __future__ import annotations

import logging
import threading
import time

from desktop import os_control
import persona
import power_modes
import wake_lock

log = logging.getLogger("starlight.power")


def bind(pipeline):
    from voice_loop import PERSONA_VOICES, tts_cancel_playback, tts_speak_direct, tts_stop

    gate = wake_lock.controller()

    def clear_capture():
        with pipeline._tts_state_lock:
            pipeline._capture_generation += 1
            pipeline.post_wake = False
            pipeline._caption_turn_token = None
            pipeline._private_asr = True
            if hasattr(pipeline, "_pre_roll"):
                pipeline._pre_roll.clear()
        if pipeline.cmd_buf.is_recording:
            pipeline.cmd_buf.cancel()
        if getattr(pipeline.live_asr, "active", False):
            pipeline.live_asr.cancel()

    def silence():
        # Close the local lease first. This also fences already queued segments.
        endpoint = pipeline.tts_playback_endpoint()
        pipeline.set_tts_playing(False)
        for stop in (os_control.stop_sounds, pipeline.backchannel.silence, clear_capture):
            try:
                stop()
            except Exception as exc:
                log.warning("Silence callback failed (%s)", type(exc).__name__)
        if power_modes.enabled("tts"):
            tts_cancel_playback(timeout=1, endpoint=endpoint)
            tts_stop(endpoint=endpoint)

    def reconfigure(flags):
        if not flags["stt"]:
            clear_capture()
        if not flags["tts"]:
            pipeline.set_tts_playing(False)
            pipeline.backchannel.silence()

    def ready(message, confirm):
        generation = gate.generation
        if not confirm:
            return
        os_control.play_sound("wake")
        if wake_lock.speech_blocked():
            return

        def announce():
            from brain import self_control
            time.sleep(.28)
            if generation != gate.generation or self_control.sleeping() or wake_lock.speech_blocked():
                return
            key = persona.voice_base(pipeline.last_wake_persona or "moonlight")
            tts_speak_direct(message, PERSONA_VOICES.get(key, "qiqi"), pipeline=pipeline,
                             listen=True, wait_for_playback=False,
                             can_start=lambda: not (gate.locked or pipeline.post_wake
                                                   or pipeline.barge_in.is_playing))

        threading.Thread(target=announce, name="starlight-ready", daemon=True).start()

    def asr_ready():
        host = gate.power.host
        unit = host.units()["stt"]
        row = host.inspect(unit)
        return row["state"] == "active" and row["pid"] and host.healthy("stt", unit)

    gate.asr_ready = asr_ready
    gate.on_silence = silence
    gate.on_configure = reconfigure
    gate.on_ready = ready
    if gate.locked:
        silence()
    gate.configure()
    return gate
