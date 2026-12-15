#!/usr/bin/env python3
"""Step E(f): real-time PACED replay harness for last-sample -> final latency.

Why paced: feeding a whole WAV at once measures compute. Feeding it in real
time (sleep per chunk) measures what a human actually waits, which is
"last sample I spoke" -> "final transcript arrived".

Protocol (engines/asr_service/server.py, /v1/asr/stream):
  1. JSON  {"type":"session.start", ...}
  2. BINARY frames: raw pcm_s16le, 16 kHz, mono
  3. commit is timer driven (ASR_NO_AUDIO_COMMIT_S), so we simply stop
     sending and wait for {"type":"transcript.final"}

Reported:
  p50 / p95 of (final_received - last_audio_frame_sent)

    python3 tools/asr_paced_replay.py --n 20
"""
import argparse
import asyncio
import base64
import io
import json
import os
import statistics
import struct
import sys
import time
import wave

import websockets

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

WS = "ws://127.0.0.1:8780/v1/asr/stream"
SR = 16000
CHUNK_MS = 160          # same as ASR chunk_s default
TRUTH = [
    "Open the terminal now.",
    "What time is it?",
    "That is definitely wrong.",
    "Could you please open the door?",
    "The weather will be pleasant this afternoon.",
    "Set a reminder for seven fifteen.",
    "I have forty seven unread messages.",
    "Ask Starlight whether the build finished.",
    "Load the MiniCPM model on the server.",
    "Restart Parakeet and then start llama.cpp.",
    "She was reading a book beside the window.",
    "Please remember to lock the back gate.",
    "We should leave before the traffic gets heavy.",
    "Give me one short fact about the moon.",
    "Tell me something interesting please.",
    "That is a lovely idea thank you.",
    "He walked slowly along the river bank.",
    "Would you like another cup of tea?",
    "It has been a long and difficult week.",
    "The kitchen smells wonderful this evening.",
]


def pcm_for(text, out_path):
    """Synthesize the clip and return 16 kHz mono s16 PCM.

    The TTS emits 32 kHz (measured earlier), so resample by decimation with a
    simple box filter rather than trusting a naive slice, which would alias.
    """
    from tts_roundtrip import synthesize
    import numpy as np
    wav = synthesize(text, "qiqi")
    w = wave.open(io.BytesIO(wav))
    ch, sw, sr = w.getnchannels(), w.getsampwidth(), w.getframerate()
    raw = w.readframes(w.getnframes())
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if sr != SR:
        # box-filter decimation to 16k
        factor = sr // SR
        data = data[: (len(data) // factor) * factor].reshape(-1, factor).mean(axis=1)
        # gentle low-pass before quantising back
        data = np.convolve(data, np.ones(factor) / factor, mode="same")
    pcm = np.clip(data, -32768, 32767).astype(np.int16).tobytes()
    if out_path:
        with open(out_path, "wb") as fh:
            fw = wave.open(fh, "wb")
            fw.setnchannels(1); fw.setsampwidth(2); fw.setframerate(SR)
            fw.writeframes(pcm); fw.close()
    return pcm


async def one_turn(pcm, timeout=30.0):
    """Send at real-time pace; return seconds from last frame to final."""
    chunk = int(SR * CHUNK_MS / 1000) * 2      # bytes, s16
    async with websockets.connect(WS, max_size=8 * 1024 * 1024) as ws:
        await ws.send(json.dumps({
            "type": "session.start",
            "audio": {"encoding": "pcm_s16le", "sample_rate": SR,
                      "channels": 1},
        }))
        # drain the session.created frame
        await asyncio.wait_for(ws.recv(), timeout=10)

        i = 0
        while i < len(pcm):
            frame = pcm[i:i + chunk]
            i += chunk
            await ws.send(frame)
            # real-time pace: sleep the chunk duration, minus send overhead
            await asyncio.sleep(len(frame) / 2 / SR)
        # STEP A CORRECTION: production ends an utterance with an explicit
        # commit, not by waiting for the server's no-audio timer. The voice
        # loop's service_asr.finish() puts _END on the send queue, which
        # sends {"type":"input.commit"} (service_asr.py:436), and the server
        # finalises immediately on it (server.py:490 -> _finish_utterance).
        # The first version of this harness omitted it and therefore measured
        # only the 10 s fallback timer.
        await ws.send(json.dumps({"type": "input.commit"}))
        t_last = time.monotonic()

        while True:
            remaining = timeout - (time.monotonic() - t_last)
            if remaining <= 0:
                return None
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                return None
            if isinstance(raw, bytes):
                continue
            msg = json.loads(raw)
            if msg.get("type") == "transcript.final":
                return time.monotonic() - t_last, msg.get("text", "")
            if msg.get("type") == "error":
                print("   server error:", msg.get("error", {}).get("code"))
            if msg.get("type") == "error":
                return None


async def main_async(args):
    rows = []
    for i in range(args.n):
        text = TRUTH[i % len(TRUTH)]
        pcm = pcm_for(text, os.path.join(REPO, "logs", f"paced_{i:02d}.wav")
                      if args.keep_wavs else None)
        res = await one_turn(pcm)
        if res is None:
            print(f"  {i+1:2}/{args.n} TIMEOUT  {text[:40]}")
            rows.append({"text": text, "latency": None})
            continue
        lat, hyp = res
        rows.append({"text": text, "latency": lat, "hyp": hyp})
        print(f"  {i+1:2}/{args.n} {lat*1000:7.0f} ms  {text[:34]:34} -> {hyp[:34]}")
        if not args.keep_wavs:
            p = os.path.join(REPO, "logs", f"paced_{i:02d}.wav")
            if os.path.exists(p):
                os.unlink(p)

    good = [r["latency"] for r in rows if r["latency"] is not None]
    if not good:
        print("no successful turns")
        return 1
    good_sorted = sorted(good)
    p50 = statistics.median(good_sorted)
    p95 = good_sorted[max(0, int(len(good_sorted) * 0.95) - 1)]
    print(f"\n  last-sample -> final over {len(good)}/{len(rows)} turns")
    print(f"  p50 {p50*1000:.0f} ms   p95 {p95*1000:.0f} ms   max {max(good)*1000:.0f} ms")
    print(f"  target p95 < 400 ms -> {'PASS' if p95 < 0.4 else 'FAIL'}")
    os.makedirs(os.path.join(REPO, "logs"), exist_ok=True)
    with open(os.path.join(REPO, "logs", "asr_paced.json"), "w") as fh:
        json.dump({"n": args.n, "ok": len(good),
                   "p50_ms": p50 * 1000, "p95_ms": p95 * 1000,
                   "rows": rows}, fh, indent=2)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--keep-wavs", action="store_true")
    args = ap.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())