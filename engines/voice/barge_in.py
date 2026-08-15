"""Module 8: Barge-In Controller — allow user to interrupt TTS playback.

During TTS playback, keep mic listening (with AEC). If user speaks
(RMS above threshold for 300ms) → stop TTS, flush queue, return to listening.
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
    ):
        self.is_playing = False
        self.rms_threshold = rms_threshold
        self.rms_duration = rms_duration    # must sustain this long
        self.enabled = enabled
        self.startup_delay = startup_delay  # don't listen for first N seconds (TTS echo)
        self._play_start_time = 0
        self._rms_start = 0
        self._interrupt_count = 0

        # Callback: called when user interrupts
        self.on_barge_in: Optional[Callable] = None

    def set_playing(self, playing: bool):
        """Called when TTS starts/stops playing."""
        was_playing = self.is_playing
        self.is_playing = playing
        if playing:
            self._rms_start = 0
            self._play_start_time = time.time()
            logger.info(f"[BARGE] TTS playback started, listening for interrupt (after {self.startup_delay}s delay)")
        elif was_playing:
            logger.info("[BARGE] TTS playback ended")

    def check_barge_in(self, clean_rms: float) -> bool:
        """Check if user is interrupting TTS playback.

        Args:
            clean_rms: RMS of AEC-processed audio chunk

        Returns:
            True if barge-in detected
        """
        if not self.enabled or not self.is_playing:
            return False

        now = time.time()

        # Ignore audio during startup delay (TTS echo from speakers)
        if now - self._play_start_time < self.startup_delay:
            return False

        if clean_rms > self.rms_threshold:
            if self._rms_start == 0:
                self._rms_start = now
            elif now - self._rms_start > self.rms_duration:
                self._rms_start = 0
                self._interrupt_count += 1
                return True  # BARGE-IN!
        else:
            self._rms_start = 0

        return False

    def handle_barge_in(self) -> dict:
        """Execute barge-in: stop TTS, flush queue.

        Returns:
            event dict for the event bus
        """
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
        }
        logger.info(f"[BARGE] User interrupted TTS (#{self._interrupt_count})")

        if self.on_barge_in:
            self.on_barge_in(event)

        self.is_playing = False
        self._rms_start = 0
        return event

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "is_playing": self.is_playing,
            "rms_threshold": self.rms_threshold,
            "rms_duration": self.rms_duration,
            "interrupt_count": self._interrupt_count,
        }
