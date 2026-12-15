"""Module 5: Command Buffer — capture audio chunks after wake until silence.

On WakeDetected → start buffering.
On SilenceDetected → fire CommandReady with the audio buffer.
"""

import numpy as np
import time
import logging
import threading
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
        self._lock = threading.Lock()

        # Callback
        self.on_command_ready: Optional[Callable] = None

    def start(self, pre_buffer: Optional[list[np.ndarray]] = None):
        """Start recording command audio.

        pre_buffer: optional list of audio chunks captured BEFORE the wake word
        fired (rolling pre-roll). Prepended so speech spoken during/right-after
        the wake word is not lost — fixes empty transcripts when the user says
        "moonlight, <command>" as one phrase.
        """
        chunks = [chunk.copy() for chunk in pre_buffer] if pre_buffer else []
        pre_samples = sum(len(chunk) for chunk in chunks)
        with self._lock:
            self.buffer = chunks
            self.total_samples = pre_samples
            self.is_recording = True
            self.start_time = time.monotonic()
        logger.info("[CMD_BUF] Recording started (pre-roll: %.2fs)",
                    pre_samples / self.sample_rate)

    def _detach_locked(self):
        """Transfer buffer ownership once, before invoking any callbacks."""
        if not self.is_recording:
            return None
        chunks = self.buffer
        self.buffer = []
        self.total_samples = 0
        self.is_recording = False
        return chunks, self.on_command_ready

    def _deliver(self, capture):
        chunks, callback = capture
        if callback is not None:
            audio = (np.concatenate(chunks) if chunks else np.array([], dtype=np.int16))
            callback({"audio":audio, "duration":len(audio) / self.sample_rate,
                      "chunks":len(chunks)})

    def _deliver_async(self, capture):
        if capture is not None and capture[1] is not None:
            threading.Thread(target=self._deliver, args=(capture,), daemon=True,
                             name="cmd-ready").start()

    def add_chunk(self, chunk: np.ndarray):
        """Append audio; endpoint on the capture thread, deliver off it."""
        with self._lock:
            if not self.is_recording:
                return
            self.buffer.append(chunk.copy())
            self.total_samples += len(chunk)
            capture = (self._detach_locked()
                       if time.monotonic() - self.start_time >= self.max_duration else None)
        if capture is not None:
            logger.warning("[CMD_BUF] Max duration (%.1fs) reached, auto-stop", self.max_duration)
            self._deliver_async(capture)

    def _stop_async(self):
        with self._lock:
            capture = self._detach_locked()
        self._deliver_async(capture)

    def stop(self):
        """Deliver this capture; any new turn started by the callback stays intact."""
        with self._lock:
            capture = self._detach_locked()
        if capture is not None:
            self._deliver(capture)

    def cancel(self):
        """Cancel the active capture without delivering it."""
        with self._lock:
            self._detach_locked()
        logger.info("[CMD_BUF] Cancelled")

    def stats(self) -> dict:
        with self._lock:
            elapsed = time.monotonic() - self.start_time if self.is_recording else 0
            return {"recording": self.is_recording, "elapsed": round(elapsed, 2),
                    "max_duration": self.max_duration, "buffer_samples": self.total_samples}
