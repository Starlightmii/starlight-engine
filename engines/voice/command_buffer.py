"""Module 5: Command Buffer — capture audio chunks after wake until silence.

On WakeDetected → start buffering.
On SilenceDetected → fire CommandReady with the audio buffer.
"""

import numpy as np
import time
import logging
from typing import Optional, Callable

logger = logging.getLogger("moonlight.cmd_buf")


class CommandBuffer:
    """Buffer audio chunks until silence is detected."""

    def __init__(self, max_duration: float = 30.0, sample_rate: int = 16000):
        self.buffer: list[np.ndarray] = []
        self.is_recording = False
        self.max_duration = max_duration
        self.sample_rate = sample_rate
        self.start_time = 0
        self.total_samples = 0

        # Callback
        self.on_command_ready: Optional[Callable] = None

    def start(self, pre_buffer: Optional[list[np.ndarray]] = None):
        """Start recording command audio.

        pre_buffer: optional list of audio chunks captured BEFORE the wake word
        fired (rolling pre-roll). Prepended so speech spoken during/right-after
        the wake word is not lost — fixes empty transcripts when the user says
        "moonlight, <command>" as one phrase.
        """
        self.buffer = []
        self.total_samples = 0
        if pre_buffer:
            for chunk in pre_buffer:
                self.buffer.append(chunk.copy())
                self.total_samples += len(chunk)
        self.is_recording = True
        self.start_time = time.time()
        pre_samples = sum(len(c) for c in self.buffer)
        logger.info(f"[CMD_BUF] Recording started (pre-roll: {pre_samples/self.sample_rate:.2f}s)")

    def add_chunk(self, chunk: np.ndarray):
        """Add one audio chunk to the buffer."""
        if not self.is_recording:
            return

        self.buffer.append(chunk.copy())
        self.total_samples += len(chunk)

        elapsed = time.time() - self.start_time
        if elapsed > self.max_duration:
            logger.warning(
                f"[CMD_BUF] Max duration ({self.max_duration}s) reached, auto-stop"
            )
            # 2026-09-01: this fires ON THE AUDIO THREAD (the pipeline's
            # _loop calls add_chunk). stop() → on_command_ready → verify +
            # VoiceLoop init held the GIL 10-13s → stream.read starved →
            # capture-watchdog restarted the whole loop mid-command. Hand
            # the callback to a worker thread; stop() only flips the flag
            # + copies the buffer, which is fast.
            self._stop_async()

    def _stop_async(self):
        """Non-blocking stop: capture the buffer, fire the callback in a
        worker thread. Safe to call from the audio thread."""
        import threading

        if not self.is_recording:
            return
        self.is_recording = False
        audio = (np.concatenate(self.buffer) if self.buffer
                 else np.array([], dtype=np.int16))
        duration = len(audio) / self.sample_rate
        chunks = len(self.buffer)
        self.buffer = []

        cb = self.on_command_ready
        if cb:
            threading.Thread(
                target=cb,
                args=({"audio": audio, "duration": duration, "chunks": chunks},),
                daemon=True,
                name="cmd-ready",
            ).start()

    def stop(self):
        """Stop recording, fire on_command_ready callback."""
        if not self.is_recording:
            return

        self.is_recording = False

        if not self.buffer:
            # Fire with empty audio anyway (2026-08-16): the pipeline relies on
            # on_command_ready to reset post_wake; an early return here stranded
            # post_wake=True forever → wake detection never re-armed (deaf).
            logger.warning("[CMD_BUF] Empty buffer on stop (firing callback with 0 samples)")
            if self.on_command_ready:
                self.on_command_ready({"audio": np.array([], dtype=np.int16), "duration": 0.0, "chunks": 0})
            return

        audio = np.concatenate(self.buffer)
        duration = len(audio) / self.sample_rate
        logger.info(f"[CMD_BUF] Command ready: {duration:.1f}s ({len(self.buffer)} chunks)")

        if self.on_command_ready:
            self.on_command_ready({
                "audio": audio,
                "duration": duration,
                "chunks": len(self.buffer),
            })

        self.buffer = []

    def cancel(self):
        """Cancel current recording without firing callback."""
        self.is_recording = False
        self.buffer = []
        logger.info("[CMD_BUF] Cancelled")

    def stats(self) -> dict:
        elapsed = time.time() - self.start_time if self.is_recording else 0
        return {
            "recording": self.is_recording,
            "elapsed": round(elapsed, 2),
            "max_duration": self.max_duration,
            "buffer_samples": self.total_samples,
        }
