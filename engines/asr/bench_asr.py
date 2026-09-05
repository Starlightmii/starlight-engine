#!/usr/bin/env python3
"""ASR latency benchmark — streams WAVs over ws://127.0.0.1:8765/ws.
Usage: python3 bench_asr.py [--ws ws://127.0.0.1:8765/ws] [--dir /home/starlight/tmp/asrbench]
Prints per-file: partial count, first-partial latency, last-partial latency,
final latency, wall total, RTF = final_latency / audio_seconds. Writes JSON
next to itself as bench_results_<tag>.json (--tag)."""
import argparse, asyncio, json, time, wave
from pathlib import Path
import websockets

async def run_one(ws_url, wav: Path):
    with wave.open(str(wav), "rb") as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        assert (sr, ch, sw) == (16000, 1, 2), f"{wav.name} is {sr}Hz {ch}ch {sw*8}bit — resample first"
        pcm = w.readframes(w.getnframes())
    dur = len(pcm) / 2 / sr
    t0 = time.perf_counter()
    partials = []
    async with websockets.connect(ws_url, max_size=2**24) as ws:
        CH = 3200  # 200 ms frames
        for i in range(0, len(pcm), CH):
            await ws.send(pcm[i:i+CH])
            await asyncio.sleep(0.2)
            try:
                while True:
                    d = json.loads(await asyncio.wait_for(ws.recv(), timeout=0.05))
                    if "partial" in d:
                        partials.append((time.perf_counter() - t0, d["partial"]))
            except asyncio.TimeoutError:
                pass
        t_end_audio = time.perf_counter() - t0
        await ws.send(json.dumps({"type": "end"}))
        while True:
            d = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
            if "final" in d:
                final = d["final"]; break
    wall = time.perf_counter() - t0
    first_p = partials[0][0] if partials else None
    last_p = partials[-1][0] if partials else None
    return {"file": wav.name, "audio_s": round(dur,2), "partials": len(partials),
            "first_partial_s": round(first_p,3) if first_p else None,
            "last_partial_s": round(last_p,3) if last_p else None,
            "audio_plus_x_s": round(t_end_audio - dur, 2),
            "final_latency_s": round(wall - dur, 2), "rtf_final": round((wall - dur)/dur, 3),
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
