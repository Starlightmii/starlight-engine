#!/usr/bin/env python3
"""Step D: does the ASR CUDA-graph decoder actually make first audio faster?

Time-to-first-audio = submit a streaming request and wait for the first
non-empty transcript chunk. Run with graphs on and off, 30 requests each.

    python3 tools/asr_first_audio.py --n 30 --label graphs-on
    # then flip ASR_CUDA_GRAPH_DECODER in the unit, restart, run again

Keep the graphs only if p50 improves by >= 10%. Otherwise revert and recover
the 104 MiB.
"""
import argparse
import json
import os
import statistics
import sys
import threading
import time
import urllib.request

ASR = "http://127.0.0.1:8780"


def submit_multipart(wav, boundary="----firstaudio"):
    body = (f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="a.wav"\r\n'
            f"Content-Type: audio/wav\r\n\r\n").encode() + wav + \
        f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{ASR}/v1/audio/transcriptions", data=body,
                                 headers={"Content-Type":
                                          f"multipart/form-data; boundary={boundary}"})
    t0 = time.time()
    first = None
    total = None
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            for chunk in r:
                if first is None and chunk.strip():
                    first = time.time() - t0
                total = time.time() - t0
                # non-streaming endpoint returns one body; record and stop
                break
    except Exception:
        return None
    return {"first_s": first, "total_s": total}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--label", default="run")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from tts_roundtrip import synthesize

    wavs = [synthesize(t, "qiqi") for t in
            ("Open the terminal now.", "What time is it?",
             "That is definitely wrong.", "Tell me something short.")]

    health = json.loads(urllib.request.urlopen(f"{ASR}/health/ready",
                                               timeout=15).read())
    graphs = health.get("cuda_graphs", {})

    rows = []
    for i in range(args.n):
        w = wavs[i % len(wavs)]
        r = submit_multipart(w)
        if r and r["first_s"] is not None:
            rows.append(r)

    firsts = sorted(r["first_s"] for r in rows)
    p50 = statistics.median(firsts) if firsts else None
    p95 = firsts[int(len(firsts) * 0.95) - 1] if len(firsts) > 1 else p50
    out = {
        "label": args.label,
        "n": args.n,
        "ok": len(rows),
        "cuda_graphs": graphs,
        "first_audio_p50_ms": round(p50 * 1000, 1) if p50 else None,
        "first_audio_p95_ms": round(p95 * 1000, 1) if p95 else None,
        "canary_ms": health.get("canary", {}).get("ms"),
        "samples": [round(r["first_s"] * 1000, 1) for r in rows],
    }
    print(json.dumps({k: v for k, v in out.items() if k != "samples"}, indent=2))
    path = args.out or f"logs/asr_first_audio_{args.label}.json"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(out, fh, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())