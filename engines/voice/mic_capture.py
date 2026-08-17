"""Module 1+9: Audio Capture Layer — PipeWire-friendly mic capture.

Opens system DEFAULT input (device=None) at native sample rate,
resamples to 16kHz mono internally, converts to int16 for wake models.
PipeWire sees the stream → pavucontrol shows live levels.
"""

import numpy as np
import sounddevice as sd
import logging
from typing import Optional, Tuple

logger = logging.getLogger("moonlight.capture")


class AudioCapture:
    """Capture audio from system default input via PipeWire."""

    def __init__(self, target_rate: int = 16000, chunk_ms: int = 80):
        self.device = None           # system default → PipeWire
        self.native_rate = None       # queried at start (44100 or 48000 on ALC257)
        self.target_rate = target_rate
        self.channels = 1
        self.chunk_ms = chunk_ms
        self.stream = None
        self.running = False
        self.rms_meter = 0.0
        self.peak_meter = 0.0
        self.chunks_per_sec = 0
        self._chunk_count = 0
        self._last_stat_time = 0
        self._fallback_attempted = False

    def _pick_input_device(self):
        """Pick the physical analog mic, NOT the PipeWire 'default' aggregate.

        PipeWire's 'default'/'pipewire' devices report in_ch=128 and return
        all-zero audio under sounddevice (broken aggregate). Enumerate and
        prefer the built-in analog input. Bluetooth headsets are avoided
        (low gain, latency) unless nothing else exists.
        """
        try:
            devices = sd.query_devices()
        except Exception:
            return None, None

        analog_idx, bt_idx = None, None
        for i, d in enumerate(devices):
            if d.get("max_input_channels", 0) <= 0:
                continue
            name = d.get("name", "").lower()
            # Skip broken PipeWire aggregates (huge channel counts)
            if d["max_input_channels"] >= 32:
                continue
            is_analog = any(k in name for k in
                            ("built-in", "analog", "alc", "internal", "hda", "pch"))
            is_bt = any(k in name for k in ("buds", "bluetooth", "bluez", "airpods", "headset"))
            if is_analog and analog_idx is None:
                analog_idx = i
            elif is_bt and bt_idx is None:
                bt_idx = i

        idx = analog_idx if analog_idx is not None else bt_idx
        if idx is None:
            return None, None
        return idx, devices[idx]

    def start(self):
        """Start audio capture on the physical analog mic (PipeWire-routed)."""
        # Prefer the physical analog input over the broken 'default' aggregate
        dev_idx, dev_info = self._pick_input_device()
        if dev_idx is not None and dev_info is not None:
            self.device = dev_idx
            self.native_rate = int(dev_info["default_samplerate"])
            logger.info(
                f"[CAPTURE] Selected input [{dev_idx}] '{dev_info['name']}' "
                f"rate={self.native_rate} ch={dev_info['max_input_channels']}"
            )
        else:
            # Fall back to system default
            try:
                info = sd.query_devices(kind="input")
                self.native_rate = int(info["default_samplerate"])
                logger.info(
                    f"[CAPTURE] Default input: '{info['name']}' "
                    f"rate={self.native_rate} ch={info['max_input_channels']}"
                )
            except Exception as e:
                logger.warning(f"[CAPTURE] No default input ({e}), trying device 0")
                self.native_rate = 44100
                self.device = 0
                self._fallback_attempted = True

        native_chunk = int(self.native_rate * self.chunk_ms / 1000)

        try:
            self.stream = sd.InputStream(
                device=self.device,        # None = PipeWire default
                samplerate=self.native_rate,
                channels=self.channels,
                dtype="float32",
                blocksize=native_chunk,
            )
            self.stream.start()
            self.running = True
            logger.info(
                f"[CAPTURE] Stream started: device={self.device} "
                f"native={self.native_rate}Hz chunk={native_chunk} "
                f"→ target={self.target_rate}Hz"
            )
        except Exception as e:
            logger.error(f"[CAPTURE] Failed to open default: {e}")
            if not self._fallback_attempted:
                logger.warning("[CAPTURE] Falling back to ALSA device 0")
                self.device = 0
                self._fallback_attempted = True
                self.stream = sd.InputStream(
                    device=0,
                    samplerate=self.native_rate,
                    channels=self.channels,
                    dtype="float32",
                    blocksize=native_chunk,
                )
                self.stream.start()
                self.running = True
                logger.info("[CAPTURE] Fallback to device 0 started")
            else:
                raise

    def read_chunk(self) -> Tuple[np.ndarray, float]:
        """Read one chunk, resample to 16kHz, return (int16_chunk, rms).

        Returns:
            int16_chunk: np.ndarray of shape (chunk_samples,) dtype int16
            rms: float RMS level of the chunk (0.0-1.0)
        """
        if not self.stream:
            raise RuntimeError("Capture not started")

        native_chunk = int(self.native_rate * self.chunk_ms / 1000)
        data, overflowed = self.stream.read(native_chunk)

        # Handle overflow
        if overflowed:
            logger.debug("[CAPTURE] overflow detected")

        # Mono: take first channel
        if data.ndim > 1:
            data = data[:, 0]

        # Resample native_rate → target_rate
        if self.native_rate != self.target_rate:
            resampled = self._resample(data, self.native_rate, self.target_rate)
        else:
            resampled = data

        # RMS meter (float32, before int16 conversion)
        self.rms_meter = float(np.sqrt(np.mean(resampled ** 2)))
        self.peak_meter = float(np.max(np.abs(resampled)))

        # Convert to int16
        int16_chunk = (np.clip(resampled, -1.0, 1.0) * 32767).astype(np.int16)

        # Stats
        import time
        self._chunk_count += 1
        now = time.time()
        if now - self._last_stat_time >= 5.0:
            self.chunks_per_sec = self._chunk_count / (now - self._last_stat_time)
            logger.info(
                f"[CAPTURE] chunks/s={self.chunks_per_sec:.1f} "
                f"rms={self.rms_meter:.4f} peak={self.peak_meter:.4f}"
            )
            self._chunk_count = 0
            self._last_stat_time = now

        return int16_chunk, self.rms_meter

    def _resample(self, data: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
        """Linear interpolation resample (fast, good enough for speech)."""
        if sr_in == sr_out:
            return data
        n_out = int(len(data) * sr_out / sr_in)
        indices = np.linspace(0, len(data) - 1, n_out)
        return np.interp(indices, np.arange(len(data)), data)

    def stop(self):
        """Stop and close the stream."""
        self.running = False
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        logger.info("[CAPTURE] Stopped")

    def stats(self) -> dict:
        return {
            "device": self.device,
            "native_rate": self.native_rate,
            "target_rate": self.target_rate,
            "rms": round(self.rms_meter, 4),
            "peak": round(self.peak_meter, 4),
            "chunks_per_sec": round(self.chunks_per_sec, 1),
            "running": self.running,
        }
