#!/usr/bin/env python3
"""Check, without ears, that assistant audio actually left the app.

Records the default sink's MONITOR (what the sound server is outputting) while
one assistant turn plays, then compares the active-speech time on the sink
with the active-speech time of the played segments (same detector on both
sides).

    # start this, then trigger exactly one assistant turn within the window
    python tools/playback_loopback_check.py --seconds 20 --expect-wav seg0.wav seg1.wav

    # or let it pick the segments the TTS server just wrote (lite_speech_*.wav)
    python tools/playback_loopback_check.py --seconds 20 --auto

Reading the verdict
    OK     sink ~= sum of segments            -> nothing missing, nothing doubled
    SHORT  sink <  sum of segments            -> truncation, a missing segment,
                                                 or OVERLAP (two voices at once
                                                 compress wall-clock time)
    LONG   sink >  sum of segments            -> a duplicated segment or other
                                                 audio on the sink

What it proves: audio reached the sound server's output. What it does NOT
prove: that the speakers produced it, or how it sounds -- that still needs a
person listening. The capture is analysed IN MEMORY and never written to
disk. Requires `pactl` and `parec` (libpulse; works with pipewire-pulse),
runs under the moonlight venv for numpy.
"""
from __future__ import annotations

import argparse
import glob
import os
import subprocess
import time
import wave

import numpy as np


def activity(x: np.ndarray, sr: int, frame_ms: int = 20,
             rel_db: float = -35.0, abs_floor_dbfs: float = -60.0) -> dict:
    """Active time of a float signal: frames within `rel_db` of the loudest
    frame (and above a floor)."""
    n = int(sr * frame_ms / 1000)
    frames = len(x) // n
    if frames == 0:
        return {"active_s": 0.0, "first_s": None, "last_s": None,
                "max_gap_s": 0.0, "threshold_dbfs": None}
    f = x[: frames * n].reshape(frames, n).astype(np.float64)
    db = 20 * np.log10(np.maximum(np.sqrt((f ** 2).mean(axis=1)), 1e-9))
    thr = max(abs_floor_dbfs, float(db.max()) + rel_db)
    idx = np.flatnonzero(db >= thr)
    if idx.size == 0:
        return {"active_s": 0.0, "first_s": None, "last_s": None,
                "max_gap_s": 0.0, "threshold_dbfs": round(thr, 1)}
    gaps = np.diff(idx) - 1
    step = frame_ms / 1000
    return {
        "active_s": round(idx.size * step, 3),
        "first_s": round(idx[0] * step, 3),
        "last_s": round((idx[-1] + 1) * step, 3),
        "max_gap_s": round(float(gaps.max()) * step, 3) if gaps.size else 0.0,
        "threshold_dbfs": round(thr, 1),
    }


def verdict(sink_active_s: float, expected_active_s: float,
            tol: float = 0.15) -> str:
    if expected_active_s <= 0:
        return "NO EXPECTATION: pass --expect-wav or --auto"
    ratio = sink_active_s / expected_active_s
    if ratio < 1 - tol:
        return f"SHORT ({ratio:.0%}): truncated, missing or overlapping segments"
    if ratio > 1 + tol:
        return f"LONG ({ratio:.0%}): duplicated segments or other audio on the sink"
    return f"OK ({ratio:.0%})"


def read_wav(path: str) -> "tuple[np.ndarray, int]":
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise SystemExit(f"{path}: need 16-bit PCM")
        x = np.frombuffer(w.readframes(w.getnframes()),
                          dtype="<i2").astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            x = x.reshape(-1, w.getnchannels()).mean(axis=1)
        return x, w.getframerate()


def record_sink_monitor(seconds: float, sr: int = 16000,
                        sink: "str | None" = None) -> np.ndarray:
    if sink is None:
        try:
            sink = subprocess.run(["pactl", "get-default-sink"],
                                  capture_output=True, text=True,
                                  check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError) as e:
            raise SystemExit(f"pactl failed ({e}); is the sound server up?")
        if not sink:
            raise SystemExit("pactl returned no default sink")
    cmd = ["parec", f"--device={sink}.monitor", "--format=s16le",
           f"--rate={sr}", "--channels=1", "--latency-msec=50"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    except OSError as e:
        raise SystemExit(f"parec failed ({e}); is libpulse installed?")
    need, buf = int(seconds * sr) * 2, bytearray()
    deadline = time.monotonic() + seconds + 2
    try:
        assert proc.stdout is not None
        while len(buf) < need and time.monotonic() < deadline:
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            buf += chunk
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
    return np.frombuffer(bytes(buf[: len(buf) // 2 * 2]),
                         dtype="<i2").astype(np.float32) / 32768.0


def auto_segments(out_dir: str, since: float, patterns=("lite_speech_*.wav",)) -> list[str]:
    """Segments the TTS server wrote during the recording window (newest last)."""
    found = []
    for pat in patterns:
        for path in glob.glob(os.path.join(out_dir, pat)):
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if mtime >= since - 1.0:  # 1s grace: first segment can predate start
                found.append((mtime, path))
    return [p for _, p in sorted(found)]


if __name__ == "__main__":
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--seconds", type=float, default=20.0)
    p.add_argument("--expect-wav", nargs="*", default=[],
                   help="segment wavs the playback coordinator played")
    p.add_argument("--auto", action="store_true",
                   help="collect segments from the TTS output dir instead")
    p.add_argument("--tts-out", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..",
        "engines", "tts", "output"))
    p.add_argument("--sink", default=None, help="override the default sink")
    a = p.parse_args()

    started = time.time()
    expect = list(a.expect_wav)
    if a.auto and not expect:
        print(f"recording sink monitor for {a.seconds:.0f}s -- trigger ONE "
              f"assistant turn now")
        raw = record_sink_monitor(a.seconds, sink=a.sink)
        expect = auto_segments(os.path.abspath(a.tts_out), started)
        if not expect:
            print(f"no segments found in {a.tts_out} during the window")
    else:
        print(f"recording sink monitor for {a.seconds:.0f}s -- trigger ONE "
              f"assistant turn now")
        raw = record_sink_monitor(a.seconds, sink=a.sink)

    expected = 0.0
    for path in expect:
        x, sr = read_wav(path)
        seg = activity(x, sr)
        expected += seg["active_s"]
        print(f"segment {os.path.basename(path)}: active {seg['active_s']}s")
    sink = activity(raw, 16000)
    print(f"sink: {sink}")
    print(f"expected active: {expected:.2f}s  ->  "
          f"{verdict(sink['active_s'], expected)}")
