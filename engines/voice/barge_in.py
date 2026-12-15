"""Module 8: Barge-In Controller — allow user to interrupt TTS playback.

During TTS playback, keep mic listening (with AEC). If user speaks
(RMS above threshold for 300ms) → stop TTS, flush queue, return to listening.

P2 (Phase 8) — ADAPTIVE ECHO GUARD:
A fixed RMS threshold is a losing game: set it low and her own speaker echo
false-triggers; set it high and real interrupts get missed. Instead we LEARN
the playback-leak baseline:

  1. While TTS plays, the mic RMS settles around the echo/leak level. We
     track it with a slow EMA (only updated by below-threshold samples so the
     user's real voice can't drag it up).
  2. Effective trigger = max(floor, leak_baseline * leak_multiplier).
     Default leak_multiplier = 1.5 (spec): genuine speech must exceed the
     learned echo by 50%.
  3. Sustain rms_duration (0.3s) above the effective trigger → BARGE-IN.

Detection budget: 0.3s sustain + ~80ms chunk ≈ 380ms < 500ms target.
Stretch goal (real AEC via webrtc-audio-processing with the TTS playback
buffer as reference) lives in aec_filter.py; this RMS guard is the fallback
and runs regardless.
"""

import numpy as np
import time
import logging
from typing import Optional, Callable

logger = logging.getLogger("moonlight.barge_in")


class BargeInController:
    """Detect and handle user interruption during TTS playback."""

    def __init__(
        self,
        rms_threshold: float = 0.05,
        rms_duration: float = 0.3,
        enabled: bool = True,
        startup_delay: float = 1.0,
        leak_multiplier: float = 1.5,
        leak_floor: float = 0.03,
        leak_ema_alpha: float = 0.08,
        clock=None,
    ):
        self.is_playing = False
        self.rms_threshold = rms_threshold   # static floor (legacy config)
        self.rms_duration = rms_duration     # must sustain this long
        self.enabled = enabled
        self.startup_delay = startup_delay   # don't listen for first N seconds (TTS echo)
        self._clock = clock or time.time     # injectable for deterministic tests
        self._play_start_time = 0
        self._rms_start = 0
        self._interrupt_count = 0

        # P2 adaptive echo guard
        self.leak_multiplier = leak_multiplier   # trigger = baseline * this
        self.leak_floor = leak_floor             # minimum effective threshold
        self.leak_ema_alpha = leak_ema_alpha     # EMA learning rate
        self.leak_baseline = 0.0                 # learned echo RMS
        self._baseline_samples = 0               # samples learned this playback
        self.listen_for_interrupt = False        # armed only by set_playing(listen=True)
        self._last_effective_threshold = self.rms_threshold
        self._last_rms = 0.0

        # Callback: called when user interrupts
        self.on_barge_in: Optional[Callable] = None

    def set_playing(self, playing: bool, listen: bool = True):
        """Called when TTS starts/stops playing.

        listen=False (text-chat turns): keep is_playing=True so wake detection
        stays suppressed while she speaks, but DON'T arm the interrupt trigger
        — the user is typing, not talking, so ambient room noise must never
        kill the reply mid-generation.
        """
        was_playing = self.is_playing
        self.is_playing = playing
        self.listen_for_interrupt = playing and listen
        if playing:
            self._rms_start = 0
            self._play_start_time = self._clock()
            self._baseline_samples = 0
            # Keep the previous leak_baseline as the prior — same room/speakers,
            # so it's a good starting point; it refines within ~0.5s of playback.
            logger.info(
                f"[BARGE] TTS playback started, "
                f"{'listening for interrupt' if listen else 'interrupt disabled (text chat)'} "
                f"(after {self.startup_delay}s delay, leak_baseline={self.leak_baseline:.4f})")
        elif was_playing:
            logger.info("[BARGE] TTS playback ended")

    def effective_threshold(self) -> float:
        """P2: adaptive trigger = max(floor, static, leak_baseline * multiplier)."""
        return max(
            self.leak_floor,
            self.rms_threshold * 0.5,  # static config acts as a soft floor
            self.leak_baseline * self.leak_multiplier,
        )

    def check_barge_in(self, clean_rms: float) -> bool:
        """Check if user is interrupting TTS playback.

        Args:
            clean_rms: RMS of AEC-processed audio chunk

        Returns:
            True if barge-in detected
        """
        if not self.enabled or not self.is_playing:
            return False
        # Text-chat turns: playback flag suppresses wake, but the interrupt
        # trigger is disarmed — ambient noise must not kill a typed reply.
        if not getattr(self, "listen_for_interrupt", True):
            return False

        now = self._clock()
        self._last_rms = clean_rms

        # Ignore audio during startup delay (TTS echo from speakers)
        if now - self._play_start_time < self.startup_delay:
            # P2: learn the leak baseline during the startup delay too — the
            # first second of playback IS the cleanest echo reference.
            # force=True: barge-in is disabled in this window, so EVERY sample
            # here is echo/ambient (never the user). Learning unconditionally is
            # what lets the baseline rise to match a noisy room — otherwise
            # ambient above the floor is never learned, the threshold stays at
            # the floor, and room noise false-triggers a cut mid-speech.
            self._learn_baseline(clean_rms, force=True)
            return False

        # P2: learn from below-threshold samples (echo), never from speech.
        self._learn_baseline(clean_rms)

        thr = self.effective_threshold()
        self._last_effective_threshold = thr

        if clean_rms > thr:
            if self._rms_start == 0:
                self._rms_start = now
            elif now - self._rms_start > self.rms_duration:
                self._rms_start = 0
                self._interrupt_count += 1
                logger.info(
                    f"[BARGE] trigger: rms={clean_rms:.4f} > thr={thr:.4f} "
                    f"(leak={self.leak_baseline:.4f} x{self.leak_multiplier}) "
                    f"sustained {self.rms_duration}s")
                return True  # BARGE-IN!
        else:
            self._rms_start = 0

        return False

    def _learn_baseline(self, rms: float, force: bool = False):
        """Slow EMA of the echo level. Only samples BELOW the current effective
        trigger are learned — anything above it is (potentially) the user's
        voice and must never drag the baseline up. This is self-consistent:
        echo sits under the trigger by construction, speech sits over it.

        force=True (startup-delay window only): barge-in is disabled there, so
        every sample is echo/ambient, never the user. Learning unconditionally
        lets the baseline rise to match a noisy room — without it, ambient above
        the floor is never learned and room noise false-triggers a cut.
        """
        if not force and rms >= self.effective_threshold():
            return
        if self._baseline_samples == 0 and self.leak_baseline <= 0:
            # first sample of a fresh playback: seed directly
            self.leak_baseline = rms
        else:
            a = self.leak_ema_alpha
            self.leak_baseline = (1 - a) * self.leak_baseline + a * rms
        self._baseline_samples += 1

    def handle_barge_in(self) -> dict:
        """Execute barge-in: stop TTS, flush queue.

        Returns:
            event dict for the event bus
        """
        t0 = time.time()
        # Actually stop any playing audio
        try:
            import sounddevice as sd
            sd.stop()  # Kill all sounddevice playback
            logger.info("[BARGE] sd.stop() called — audio halted")
        except Exception as e:
            logger.debug(f"[BARGE] sd.stop() failed: {e}")

        event = {
            "event": "UserInterrupted",
            "timestamp": time.time(),
            "interrupt_number": self._interrupt_count,
            "leak_baseline": round(self.leak_baseline, 4),
            "effective_threshold": round(self._last_effective_threshold, 4),
            "trigger_rms": round(self._last_rms, 4),
            "stop_ms": round((time.time() - t0) * 1000, 1),
        }
        logger.info(f"[BARGE] User interrupted TTS (#{self._interrupt_count})")

        # Clear this detector before the callback hands off the new capture.
        # A late callback return must not clear a newer playback owner.
        self.is_playing = False
        self.listen_for_interrupt = False
        self._rms_start = 0
        if self.on_barge_in:
            self.on_barge_in(event)
        return event

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "is_playing": self.is_playing,
            "listen_for_interrupt": self.listen_for_interrupt,
            "rms_threshold": self.rms_threshold,
            "rms_duration": self.rms_duration,
            "interrupt_count": self._interrupt_count,
            # P2 adaptive guard telemetry
            "leak_baseline": round(self.leak_baseline, 4),
            "leak_multiplier": self.leak_multiplier,
            "effective_threshold": round(self._last_effective_threshold, 4),
            "baseline_samples": self._baseline_samples,
        }
