#!/usr/bin/env python3
"""Step D: run gsv-tts-lite 0.4.7 on the same 20 sentences x 5 seeds.

Uses the SAME voice weights and reference clip as production
(~/.hermes/moonlight-tts/qiqi_tts), so the only variable is the engine.
Saves WAVs so the pinned engine can be scored against them.
"""
import argparse
import io
import json
import os
import sys
import wave

import numpy as np

REPO = "/home/starlight/Projects/starlight"
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from tts_quality import BUCKETS                      # noqa: E402

MODELS_DIR = "/tmp/opencode/models047"     # symlinks to the LIVE qiqi weights
REF = "/home/starlight/.hermes/moonlight-tts/qiqi_tts/ref_audio/ref.wav"
REF_TEXT = "i forgot my umbrella again"      # verified by ASR in step C


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--temperature", type=float, default=None)
    ap.add_argument("--top-k", type=int, default=15)
    ap.add_argument("--out", default=os.path.join(REPO, "logs", "gsv047_wavs"))
    args = ap.parse_args()

    if not os.path.isfile(REF):
        print(f"missing ref clip: {REF}")
        return 2

    from gsv_tts import TTS
    os.makedirs(args.out, exist_ok=True)

    print("loading gsv-tts-lite 0.4.7 ...", flush=True)
    # 0.4.7 loads weights from a models_dir (default filenames s1v3.ckpt /
    # s2Gv2ProPlus.pth), and exposes exactly the caches step 4(d) asked for:
    # gpt_cache=[(1,512),(1,768),(1,1024),(4,512),(4,1024)],
    # sovits_cache=[50,55]  (== stream_chunk 25 + overlap_len 5).
    kw = {"models_dir": MODELS_DIR}
    tts = TTS(**kw)
    print("loaded.", flush=True)

    import torch
    if torch.cuda.is_available():
        free, total = torch.cuda.mem_get_info()
        print(f"  VRAM free {free/2**20:.0f} MiB of {total/2**20:.0f} MiB")

    import nlp_tts                                   # same front-end as prod
    rows = []
    for bucket, sentences in BUCKETS.items():
        for i, text in enumerate(sentences):
            for s in range(args.seeds):
                spoken = nlp_tts.normalize(text)
                t = None if args.temperature is None else args.temperature
                try:
                    sr, audio = tts.infer(
                        spk_audio_path=REF, prompt_audio_path=REF,
                        prompt_audio_text=REF_TEXT, text=spoken,
                        text_language="en", prompt_language="en",
                        top_k=args.top_k,
                        **({"temperature": t} if t is not None else {}))
                except Exception as e:
                    print(f"  FAIL {text[:28]!r} seed {s}: {str(e)[:90]}")
                    continue
                a = np.asarray(audio, dtype=np.float32).reshape(-1)
                pcm = (np.clip(a, -1, 1) * 32767).astype(np.int16)
                path = os.path.join(args.out,
                                    f"{bucket}_{i}_s{s}.wav")
                with wave.open(path, "wb") as w:
                    w.setnchannels(1); w.setsampwidth(2); w.setframerate(int(sr))
                    w.writeframes(pcm.tobytes())
                rows.append({"bucket": bucket, "text": text, "seed": s,
                             "path": path, "sr": int(sr), "dur": len(a) / sr})
            print(f"  {bucket:8} {i+1}/{len(sentences)} done", flush=True)

    with open(os.path.join(REPO, "logs", "gsv047_runs.json"), "w") as fh:
        json.dump(rows, fh, indent=2)
    print(f"\nwrote {len(rows)} wavs to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())