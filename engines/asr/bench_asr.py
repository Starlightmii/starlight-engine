#!/usr/bin/env python3
"""ASR latency benchmark — streams WAVs over ws://127.0.0.1:8765/ws at REAL-TIME pace.

2026-09-05 v2: original pacing (sleep 0.2 + 0.05s drain poll per 0.2s chunk)
fed audio at ~1.5x real time, so wall−dur measured the client, not the server.
Now each chunk is sent at exactly t0 + 0.2*i (real-time capture pace), drains
are non-blocking, and end_to_final_s = wall − t_end_audio is the user-felt
"stopped speaking → final text" latency.

Usage: python3 bench_asr.py [--ws ws://127.0.0.1:8765/ws] [--dir /home/starlight/tmp/asrbench]
Writes bench_results_<tag>.json next to itself.
"""
import argparse, asyncio, json, time, wave
from pathlib import Path
import websockets

CH_S = 0.2  # chunk duration fed per iteration


async def _drain(ws, partials, t0, timeout=0.005):
    try:
        while True:
            d = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
            if "partial" in d:
                partials.append((time.perf_counter() - t0, d["partial"]))
    except asyncio.TimeoutError:
        pass


async def run_one(ws_url, wav: Path):
    with wave.open(str(wav), "rb") as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        assert (sr, ch, sw) == (16000, 1, 2), f"{wav.name} is {sr}Hz {ch}ch {sw*8}bit — resample first"
        pcm = w.readframes(w.getnframes())
    dur = len(pcm) / 2 / sr
    t0 = time.perf_counter()
    partials = []
    async with websockets.connect(ws_url, max_size=2**24) as ws:
        CH = int(CH_S * sr) * 2  # bytes per chunk
        n = (len(pcm) + CH - 1) // CH
        for i in range(n):
            target = t0 + (i + 1) * CH_S  # when this chunk finishes capturing
            while True:
                delay = target - time.perf_counter()
                if delay <= 0:
                    break
                await asyncio.sleep(min(delay, 0.05))
            await ws.send(pcm[i * CH:(i + 1) * CH])
            await _drain(ws, partials, t0)
        t_end_audio = time.perf_counter() - t0
        await ws.send(json.dumps({"type": "end"}))
        while True:
            d = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
            if "partial" in d:  # in-flight partial crossing the end marker
                partials.append((time.perf_counter() - t0, d["partial"]))
                continue
            if "final" in d:
                final = d["final"]; break
    wall = time.perf_counter() - t0
    first_p = partials[0][0] if partials else None
    last_p = partials[-1][0] if partials else None
    # partial cadence during continuous speech (ignores the <0.5s startup partial)
    gaps = [round(b[0] - a[0], 3) for a, b in zip(partials, partials[1:])]
    return {"file": wav.name, "audio_s": round(dur, 2), "partials": len(partials),
            "first_partial_s": round(first_p, 3) if first_p else None,
            "last_partial_s": round(last_p, 3) if last_p else None,
            "partial_gaps_s": gaps,
            "feed_rate": round(t_end_audio / dur, 3),
            "end_to_final_s": round(wall - t_end_audio, 3),
            "final_latency_s": round(wall - dur, 2),
            "final_text": final[:120]}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws", default="ws://127.0.0.1:8765/ws")
    ap.add_argument("--dir", default="/home/starlight/tmp/asrbench")
    ap.add_argument("--tag", default="run")
    a = ap.parse_args()
    rows = []
    for wav in sorted(Path(a.dir).glob("spoken_*.wav")):
        rows.append(await run_one(a.ws, wav))
        print(rows[-1])
    out = Path(__file__).parent / f"bench_results_{a.tag}.json"
    out.write_text(json.dumps(rows, indent=2))
    print(f"wrote {out}")
asyncio.run(main())
