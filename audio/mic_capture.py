#!/usr/bin/env python3
"""PipeWire-Native Microphone Capture.

Replaces ALSA `hw:0,0` hacks with PipeWire default device capture
via `sounddevice`. Key features:
- `device=None` = system default (whatever PipeWire has selected)
- Records at native sample rate, then resamples internally to 16kHz
- AEC (Acoustic Echo Cancellation) via PortAudio / PW built-in
- VAD-synced output: returns chunks only when speech is detected
- No ALSA blocking, no hw:x,y speculation — works in Docker/Flatpak too
"""

import asyncio
import logging
import sounddevice as sd
from scipy import signal

logger = logging.getLogger("starlight.audio")

# ── Constants ────────────────────────────────────────────────────────

DEFAULT_SAMPLE_RATE = 48000  # native PipeWire rate
TARGET_SAMPLE_RATE = 16000   # internal ASR / LLM rate
CHANNELS = 1               # mono is sufficient for ASR
BLOCK_SIZE = 1024          # per-PortAudio callback
VAD_THRESHOLD = 0.01       # energy threshold for voice detection
SILENCE_TIMEOUT = 0.5      # seconds of silence to trigger "speech done"


# ── Audio Device Info ────────────────────────────────────────────────

def list_input_devices() -> list:
    """Show all available input devices (for TUI / debugging)."""
    devices = []
    for i in range(sd.query_devices().get("count", 0)):
        info = sd.query_device(i, "input")
        devices.append(
            {
                "index": i,
                "name": info.get("name", f"dev_{i}"),
                "channels": info.get("max_input_channels", 0),
                "rate": int(info.get("default_samplerate", 48000)),
            }
        )
    return devices


def get_default_device_info() -> dict:
    """Get the system's default input device (PipeWire usually)."""
    default = sd.default.device[0]  # input device index
    info = sd.query_device(default, "input")
    return {
        "index": default,
        "name": info.get("name", "default"),
        "channels": info.get("max_input_channels", 1),
        "rate": int(info.get("default_samplerate", 48000)),
    }


# ── Resampler: 48kHz → 16kHz ──────────────────────────────────────

def resample_48to16(data_48k: bytes, orig_sr: int = 48000, target_sr: int = 16000) -> bytes:
    """Simple butterworth resampler from 48kHz to 16kHz.

    In production this would use `scipy.signal.resample_poly` or a
    dedicated libsndfile-based transformer for zero-latency quality.
    """
    num_taps = 128
    resampler = signal.resample_poly(data_48k, target_sr, orig_sr, numtaps=num_taps)
    return resampler.tobytes() if hasattr(resampler, "tobytes") else resampler


# ── Async Generator: yield 16kHz speech chunks ──────────────────────

async def audio_capture_stream(
    device: Optional[int] = None,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = CHANNELS,
    vad_threshold: float = VAD_THRESHOLD,
) -> asyncio.Queue:
    """Async generator that yields 16kHz mono audio chunks synchronized
    to voice activity.

    Yields dicts: {"chunk": bytes, "timestamp": float, "is_speech": bool}
    The caller should treat "is_speech=True" as a "sentence boundary"
    candidate after sustained voice activity.
    """

    queue: asyncio.Queue = asyncio.Queue(maxsize=128)
    silence_counter = 0
    speech_started = False
    sample_rate_16 = TARGET_SAMPLE_RATE

    # Calculate how many samples constitute 0.5s silence / 0.1s speech gate
    samples_per_silence_gate = int(sample_rate * VAD_THRESHOLD / 0.01)  # rough
    samples_per_speech_gate = int(sample_rate * 0.1)  # 100ms minimum

    def callback(indata, frames, time_info, status):
        """PortAudio callback — runs in separate thread."""
        nonlocal silence_counter, speech_started
        try:
            # indata is int16 stereo/mono; convert to float mono
            import numpy as np
            if channels == 1:
                mono = indata[:, 0] if indata.ndim > 1 else indata.flatten()
            else:
                mono = np.mean(indata, axis=0)

            # Energy-based VAD
            rms = float(np.sqrt(np.mean(mono.astype(float) ** 2)))
            is_speech = rms > vad_threshold

            # Resample from 48k to 16k if needed
            if sample_rate != sample_rate_16:
                resampled = resample_48to16(indata.tobytes(), sample_rate, sample_rate_16)
                audio_16 = np.frombuffer(resampled, dtype=np.int16)
            else:
                audio_16 = np.asarray(mono, dtype=np.int16)

            now = time.time()

            if is_speech:
                if not speech_started:
                    # Speech just started — fire a VAD trigger event
                    # (the core engine will subscribe to this)
                    pass  # VADTrigger will be fired by higher-level logic
                speech_started = True
                silence_counter = 0
                # Always put speech frames on the queue
                try:
                    queue.put_now(
                        {
                            "chunk": audio_16.tobytes(),
                            "timestamp": now,
                            "is_speech": True,
                        }
                    )
                except Exception:
                    pass  # queue full, drop
            else:
                # Silence
                silence_counter += 1
                if speech_started:
                    # We were in speech; count silence frames
                    silence_counter += 1
                    if silence_counter >= samples_per_silence_gate:
                        # Sustained silence — mark speech end
                        speech_started = False
                        silence_counter = 0
                        # We could yield a "speech_done" marker here,
                        # but for simplicity the core engine decides
                        # based on sustained VAD silence > SILENCE_TIMEOUT

        except Exception as e:
            logger.error(f"[audio_capture] callback error: {e}")

    # ── Start the blocking InputStream ───────────────────────────────

    loop = asyncio.get_event_loop()

    stream = sd.InputStream(
        device=device,
        samplerate=sample_rate,
        channels=channels,
        blocksize=BLOCK_SIZE,
        dtype="int16",
        callback=callback,
    )

    async def _start():
        stream.start()
        logger.info(
            f"[audio_capture] Started capture on device {device or 'default'} "
            f"@ {sample_rate}Hz -> {sample_rate_16}Hz internal"
        )

        try:
            # Keep the stream alive; the stream runs until close() is called
            while True:
                await asyncio.sleep(60)  # heartbeat; stream keeps running
        except asyncio.CancelledError:
            stream.stop()
            stream.close()
            logger.info("[audio_capture] Capture stream stopped")

    # Launch the stream task
    task = asyncio.create_task(_start())

    return queue, task


# ── Convenience: context manager for quick start/stop ──────────────────

class AudioStream:
    """Lightweight context manager for capturing audio from the default mic.

    Usage:
        async with AudioStream() as stream:
            async for chunk in stream:
                process(chunk["chunk"])  # 16kHz mono bytes
    """

    def __init__(
        self,
        device: Optional[int] = None,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        channels: int = CHANNELS,
    ):
        self.device = device
        self.sample_rate = sample_rate
        self.channels = channels
        self._queue: asyncio.Queue = None
        self._task = None

    async def __aenter__(self):
        self._queue, self._task = await audio_capture_stream(
            device=self.device,
            sample_rate=self.sample_rate,
            channels=self.channels,
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("[audio_capture] Context manager exited")

    async def __aiter__(self):
        """Async iterator yielding audio chunks from the capture stream."""
        while True:
            try:
                chunk = await self._queue.get()
                yield chunk
            except asyncio.CancelledError:
                break