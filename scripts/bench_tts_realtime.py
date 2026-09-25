#!/usr/bin/env python3
"""Is the Moonlight GPT-SoVITS TTS realtime? Measures, per text length:
  - synth wall time for the whole utterance (/synthesize, non-streaming)
  - audio duration (from the returned WAV)
  - RTF = synth_time / audio_duration   (RTF < 1.0  => faster than realtime)
Plain stdlib; run with the system python. Requires one enabled voice (:9880).
"""
import json
import statistics
import struct
import time
import urllib.request

TTS = "http://127.0.0.1:9880/synthesize"
VOICE = "qiqi"

TEXTS = [
    ("short  ", "Got it, sir."),
    ("medium ", "The GPU memory looks healthy right now, so the KV cache can stay "
                "at full size for our conversation."),
    ("long   ", "MiniCPM five is loaded and answering correctly. Your local brain "
                "has been upgraded, the voice governor is live, and the realtime "
                "pipeline should hold its latency budget even while a second "
                "voice warms up in the background."),
]


def wav_duration(b: bytes) -> float:
    """Parse RIFF/WAVE (16-bit mono PCM) and return seconds."""
    if b[:4] != b"RIFF" or len(b) < 44:
        return 0.0
    sr = 0
    pos = 12
    while pos + 8 <= len(b):
        cid = b[pos:pos + 4]
        sz = struct.unpack("<I", b[pos + 4:pos + 8])[0]
        if cid == b"fmt " and pos + 24 <= len(b):
            sr = struct.unpack("<I", b[pos + 16:pos + 20])[0]
        if cid == b"data" and sr:
            return sz / 2 / sr
        pos += 8 + sz
    return 0.0


def synth(text: str):
    """POST /synthesize, return (wav_bytes, wall_seconds)."""
    req = urllib.request.Request(
        TTS, data=json.dumps({"text": text, "voice": VOICE}).encode(),
        headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=300) as r:  # nosec B310 — TTS is a module-literal http://127.0.0.1 URL, no external input
            wav = r.read()
    except OSError as exc:
        raise SystemExit(f"TTS request failed: {exc}") from exc
    return wav, time.perf_counter() - t0


def main():
    print("warming engine (lazy voice load may take a while)...")
    wav, warm = synth("One.")
    print(f"warmup: {len(wav)} bytes in {warm:.1f}s\n")
    rows = []
    for name, text in TEXTS:
        try:
            wav, dt = synth(text)
        except SystemExit as exc:  # engine died mid-run — report what we have
            print(f"!! {exc}")
            break
        dur = wav_duration(wav)
        rtf = dt / dur if dur > 0 else float("nan")
        rows.append(rtf)
        verdict = "REALTIME" if rtf == rtf and rtf < 1 else "slower than realtime"
        print(f"{name} {len(text):>4}ch  synth={dt:6.2f}s  audio={dur:5.2f}s  "
              f"RTF={rtf:5.2f}  {verdict}")
    if rows:
        good = [r for r in rows if r == r]
        if good:
            print(f"\nmedian RTF: {statistics.median(good):.2f} "
                  f"(RTF<1.0 = engine out-runs the clock)")


if __name__ == "__main__":
    main()
