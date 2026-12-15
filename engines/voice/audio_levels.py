"""One source of truth for audio level, gate decision and the meter the TUI draws.

Adapted from the reference module (starlight-improvements/examples/audio_levels.py).
The STT page used to show "rms 0-1 (rel 28k int16)" next to "thr 5716" — two units
for one number, so operator and gate could never be compared. This module makes
the unit explicit:

    dBFS = 20 * log10(rms_int16 / 32768)
    5716 int16  ->  -15.2 dBFS        28000 int16 ->  -1.4 dBFS

Panel and gate decision both go through these functions, so the drawn threshold
marker and the comparison that actually fires can never drift apart.

Calibrate (prints level percentiles and what an existing threshold would do):
    python audio_levels.py --wav some_16k_mono.wav --legacy-thr-int16 5716
    python audio_levels.py --live --seconds 15   # ONLY while nothing else holds
                                                 # the mic (it opens its own arecord).
Nothing is written to disk.
"""
from __future__ import annotations

import argparse
import math
import subprocess
import wave
from dataclasses import dataclass
from typing import Iterable, Iterator

import numpy as np

INT16_FULL_SCALE = 32768.0
SILENCE_DBFS = -120.0
FRAME_SAMPLES = 1600  # 100 ms @ 16 kHz


def int16_to_dbfs(value: float) -> float:
    return SILENCE_DBFS if value <= 0 else 20.0 * math.log10(value / INT16_FULL_SCALE)


def dbfs_to_int16(dbfs: float) -> float:
    return INT16_FULL_SCALE * 10.0 ** (dbfs / 20.0)


def pcm16_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / INT16_FULL_SCALE


def _db(amplitude: float) -> float:
    return SILENCE_DBFS if amplitude <= 1e-6 else 20.0 * math.log10(amplitude)


def frame_levels(x: np.ndarray) -> tuple[float, float]:
    """(rms_dbfs, peak_dbfs) for float samples in [-1, 1]."""
    if x.size == 0:
        return SILENCE_DBFS, SILENCE_DBFS
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    peak = float(np.max(np.abs(x)))
    return _db(rms), _db(peak)


def meter(dbfs: float, bottom_dbfs: float = -60.0) -> float:
    """dBFS -> 0..1 bar position. Draw the threshold marker with THIS SAME function."""
    return min(1.0, max(0.0, (dbfs - bottom_dbfs) / -bottom_dbfs))


@dataclass(frozen=True)
class GateConfig:
    open_margin_db: float = 12.0      # open when RMS is this far above the learned noise floor
    close_margin_db: float = 6.0      # hysteresis: close only below floor + this ...
    min_hysteresis_db: float = 3.0    # ... and at least this far below the open threshold
    min_open_dbfs: float = -50.0      # never open on pure hiss
    max_open_dbfs: float = -30.0      # an adaptive threshold may NEVER climb above speech level
    hangover_frames: int = 6          # 6 x 100 ms keep-open after speech drops
    floor_rise_alpha: float = 0.02    # noise floor rises slowly (time constant ~5 s at 100 ms frames)
    floor_fall_alpha: float = 0.30    # ... and falls quickly
    initial_floor_dbfs: float = -60.0


@dataclass(frozen=True)
class LevelReading:
    rms_dbfs: float
    peak_dbfs: float
    noise_floor_dbfs: float
    open_threshold_dbfs: float
    close_threshold_dbfs: float
    gate_open: bool
    opened_now: bool
    closed_now: bool

    @property
    def meter_rms(self) -> float:
        return meter(self.rms_dbfs)

    @property
    def meter_open_threshold(self) -> float:
        return meter(self.open_threshold_dbfs)

    def ui_text(self) -> str:
        state = "open" if self.gate_open else "closed"
        return (
            f"gate {state} | rms {self.rms_dbfs:6.1f} dBFS (peak {self.peak_dbfs:6.1f}) | "
            f"open >= {self.open_threshold_dbfs:6.1f} | floor {self.noise_floor_dbfs:6.1f}"
        )


class EnergyGate:
    """RMS gate with explicit units, a noise floor that only learns while CLOSED, a clamped
    adaptive threshold, hysteresis and hangover. It is a pre-gate / panel indicator only:
    utterance endpointing stays with FireRedVAD."""

    def __init__(self, cfg: GateConfig = GateConfig()) -> None:
        self.cfg = cfg
        self.floor_db = cfg.initial_floor_dbfs
        self.is_open = False
        self.open_events = 0
        self._hang = 0

    def thresholds(self) -> tuple[float, float]:
        c = self.cfg
        open_thr = min(c.max_open_dbfs, max(c.min_open_dbfs, self.floor_db + c.open_margin_db))
        close_thr = min(open_thr - c.min_hysteresis_db, self.floor_db + c.close_margin_db)
        return open_thr, close_thr

    def process(self, x: np.ndarray) -> LevelReading:
        rms_db, peak_db = frame_levels(x)
        open_thr, close_thr = self.thresholds()
        opened_now = closed_now = False
        if not self.is_open:
            if rms_db >= open_thr:
                self.is_open, opened_now = True, True
                self._hang = self.cfg.hangover_frames
                self.open_events += 1
            else:
                # Learn ONLY from frames that are not speech-like. Learning from speech is how an
                # adaptive threshold climbs until the gate can never open again.
                alpha = self.cfg.floor_fall_alpha if rms_db < self.floor_db else self.cfg.floor_rise_alpha
                self.floor_db += alpha * (rms_db - self.floor_db)
        elif rms_db >= close_thr:
            self._hang = self.cfg.hangover_frames
        else:
            self._hang -= 1
            if self._hang <= 0:
                self.is_open, closed_now = False, True
        return LevelReading(
            rms_dbfs=rms_db,
            peak_dbfs=peak_db,
            noise_floor_dbfs=self.floor_db,
            open_threshold_dbfs=open_thr,
            close_threshold_dbfs=close_thr,
            gate_open=self.is_open,
            opened_now=opened_now,
            closed_now=closed_now,
        )


# ---------------------------------------------------------------------- calibration CLI
def wav_frames(path: str) -> Iterator[np.ndarray]:
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise SystemExit("need mono 16-bit WAV: ffmpeg -i in.wav -ac 1 -ar 16000 -sample_fmt s16 out.wav")
        while data := w.readframes(FRAME_SAMPLES):
            yield pcm16_to_float(data)


def live_frames(seconds: float, device: str = "pipewire") -> Iterator[np.ndarray]:
    """Own arecord stream — same device path the STT page uses. ONLY run while
    the voice loop / STT panel are not holding the mic."""
    n_bytes = FRAME_SAMPLES * 2
    proc = subprocess.Popen(
        ["arecord", "-D", device, "-f", "S16_LE", "-r", "16000", "-c", "1",
         "-t", "raw", "-q"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert proc.stdout is not None
        for _ in range(int(seconds * 10)):
            data = proc.stdout.read(n_bytes)
            if not data:
                break
            yield pcm16_to_float(data)
    finally:
        proc.kill()
        proc.wait(timeout=2)


def calibrate(frames: Iterable[np.ndarray], legacy_thr_int16: float | None = None) -> dict:
    gate = EnergyGate()
    rms: list[float] = []
    for x in frames:
        rms.append(gate.process(x).rms_dbfs)
    arr = np.array(rms) if rms else np.array([SILENCE_DBFS])
    report = {
        "frames": len(rms),
        "rms_dbfs_p10": round(float(np.percentile(arr, 10)), 1),
        "rms_dbfs_p50": round(float(np.percentile(arr, 50)), 1),
        "rms_dbfs_p90": round(float(np.percentile(arr, 90)), 1),
        "rms_dbfs_p99": round(float(np.percentile(arr, 99)), 1),
        "learned_floor_dbfs": round(gate.floor_db, 1),
        "gate_open_events": gate.open_events,
    }
    if legacy_thr_int16 is not None:
        legacy_db = int16_to_dbfs(legacy_thr_int16)
        report["legacy_threshold_dbfs"] = round(legacy_db, 1)
        report["pct_frames_above_legacy_threshold"] = round(float((arr >= legacy_db).mean() * 100), 1)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--wav")
    src.add_argument("--live", action="store_true")
    parser.add_argument("--seconds", type=float, default=15.0)
    parser.add_argument("--device", default="pipewire")
    parser.add_argument("--legacy-thr-int16", type=float, default=None)
    a = parser.parse_args()
    frames = wav_frames(a.wav) if a.wav else live_frames(a.seconds, a.device)
    for key, value in calibrate(frames, a.legacy_thr_int16).items():
        print(f"{key:>36}: {value}")
