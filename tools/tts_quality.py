#!/usr/bin/env python3
"""Step C: TTS quality triage - is the 24% WER the TTS or the ASR?

20 sentences in three buckets, each synthesized with N seeds:
  plain  - ordinary English, no names, no numbers
  numeric- versions and numerals
  names  - project / product names

The TTS server pins a deterministic seed per (text, voice) via _seed_for(),
so a single seed measures ONE deterministic take and cannot show variance.
This harness varies the seed on the wire to get real spread.

Also checks the reference clip (duration / language / prompt_text) and
reports text-normalisation effects.

    python3 tools/tts_quality.py --seeds 5
    python3 tools/tts_quality.py --seeds 5 --temperature 0.7 --json out.json
"""
import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))
from tts_roundtrip import norm, tail_recall, post_wav_asr, synthesize  # noqa: E402

PLAIN = [
    "Could you please open the door for me?",
    "I think the weather will be pleasant this afternoon.",
    "She was reading a book beside the window.",
    "We should leave before the traffic gets heavy.",
    "That is a lovely idea, thank you very much.",
    "He walked slowly along the river bank.",
    "The kitchen smells wonderful this evening.",
    "Please remember to lock the back gate.",
    "It has been a long and difficult week.",
    "Would you like another cup of tea?",
]
NUMERIC = [
    "Open the terminal and run version two point four.",
    "The file is twelve kilobytes and takes three seconds.",
    "Set a timer for fifteen minutes past six.",
    "I have forty seven unread messages right now.",
    "Update to release one point nine before continuing.",
]
NAMES = [
    "Ask Starlight whether the build finished.",
    "Moonlight, check the GPU temperature please.",
    "Load the MiniCPM model on the server.",
    "Restart Parakeet and then start llama.cpp.",
    "The GPT SoVITS voice is warming up now.",
]

BUCKETS = {"plain": PLAIN, "numeric": NUMERIC, "names": NAMES}


# ── matched normalisation (step B) ─────────────────────────────────────────
_ONES = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
         "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
         "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
         "fourteen": "14", "fifteen": "15", "sixteen": "16",
         "seventeen": "17", "eighteen": "18", "nineteen": "19",
         "twenty": "20", "thirty": "30", "forty": "40", "fourty": "40",
         "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80",
         "ninety": "90"}


def itn(words):
    """Fold spoken numbers to digits: 'two point four' -> '2.4', '47' stays.
    Applied to BOTH sides so WER measures the voice, not the formatter."""
    out, i = [], 0
    while i < len(words):
        w = words[i]
        if w == "point" and i + 1 < len(words):
            if out:
                out[-1] = out[-1] + "." + _ONES.get(words[i + 1], words[i + 1])
            i += 2
            continue
        out.append(_ONES.get(w, w))
        i += 1
    return out


def fold_acronyms(words):
    """Fold a SPELLED acronym back to its canonical token on BOTH sides.

    Step B makes the TTS say "Mini C P M" instead of "MiniCPM". The ASR then
    transcribes the spoken form, so comparing against the written reference
    ('minicpm' vs 'mini c p m') would report a regression that is really a
    metric artifact. Folding both sides keeps WER measuring the voice.
    """
    try:
        import yaml
        with open(os.path.join(REPO, "config", "tts_lexicon.yaml")) as fh:
            ac = (yaml.safe_load(fh) or {}).get("acronyms") or {}
    except Exception:
        return words
    # longest spoken form first so "G P T So VITS" is not eaten piecemeal
    spoken = sorted(((v, k) for k, v in ac.items()), key=lambda kv: -len(kv[0]))
    out = list(words)
    i = 0
    while i < len(out):
        for form, canonical in spoken:
            toks = norm(form)
            if toks and out[i:i + len(toks)] == toks:
                out[i:i + len(toks)] = [norm(canonical)[0]]
                break
        i += 1
    return out


def matched_wer(ref, hyp):
    """WER with matched number AND acronym normalisation on both sides."""
    a = fold_acronyms(itn(norm(ref)))
    b = fold_acronyms(itn(norm(hyp)))
    return wer(" ".join(a), " ".join(b))


def wer(ref, hyp):
    r, h = norm(ref), norm(hyp)
    if not r:
        return 0.0
    d = list(range(len(h) + 1))
    for i, a in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, b in enumerate(h, 1):
            cur = d[j]
            d[j] = min(d[j - 1] + 1, prev + 1, prev + (a != b))
            prev = cur
    return d[len(h)] / len(r)


def synth_seeded(text, seed, params=None):
    """Synthesize with an explicit wire seed (bypasses the server's fixed one)."""
    payload = {"text": text, "voice": "qiqi", "fmt": "wav", "seed": int(seed)}
    if params:
        payload.update(params)
    req = urllib.request.Request(
        "http://127.0.0.1:9880/synthesize",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        return r.read()


def transcribe(wav, engine="parakeet"):
    if engine == "parakeet":
        return post_wav_asr(wav)
    # optional second ASR if one is configured
    if engine == "whisper" and _have("whisper"):
        path = "/tmp/_ttsq.wav"
        open(path, "wb").write(wav)
        out = subprocess.run(
            ["whisper", path, "--output_format", "txt", "--output_dir", "/tmp",
             "--model", "base", "--language", "en", "--fp16", "False"],
            capture_output=True, text=True, timeout=180)
        p = "/tmp/_ttsq.txt"
        return open(p).read().strip() if os.path.exists(p) else ""
    return ""


def _have(prog):
    return subprocess.run(["which", prog], capture_output=True).returncode == 0


def ref_clip_report():
    """Inspect the reference clips the engine clones from."""
    lib = os.path.expanduser("~/moonlight_voices/library/emotion_refs.json")
    out = {"library": lib, "voices": {}}
    try:
        data = json.load(open(lib))
    except Exception as e:
        return {"error": str(e)}
    for voice, refs in data.items():
        for emo, entry in (refs or {}).items():
            path = (entry or {}).get("path")
            info = {"prompt_text": (entry or {}).get("text")}
            if path and os.path.isfile(path):
                try:
                    import wave
                    w = wave.open(path)
                    info["duration_s"] = round(w.getnframes() / w.getframerate(), 2)
                    info["sample_rate"] = w.getframerate()
                    info["channels"] = w.getnchannels()
                    info["exists"] = True
                except Exception as e:
                    info["error"] = str(e)
            else:
                info["exists"] = False
            info["duration_ok_3_10s"] = bool(
                info.get("duration_s") and 3 <= info["duration_s"] <= 10)
            out["voices"].setdefault(voice, {})[emo] = info
    return out


def normalisation_probe():
    """What nlp_tts.normalize does to numbers/acronyms before synthesis."""
    p = os.path.join(REPO, "engines", "tts")
    sys.path.insert(0, p)
    try:
        import nlp_tts
    except Exception as e:
        return {"error": str(e)}
    probes = ["version 2.4", "twelve kilobytes", "3 seconds", "GPT-SoVITS",
              "llama.cpp", "MiniCPM", "Parakeet", "12:30", "1,200 items"]
    return {t: nlp_tts.normalize(t) for t in probes}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--temperature", type=float)
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--second-asr", action="store_true",
                    help="also transcribe with whisper if installed")
    ap.add_argument("--json", default=os.path.join(REPO, "logs", "tts_quality.json"))
    args = ap.parse_args()

    params = {}
    if args.temperature is not None:
        params["temperature"] = args.temperature
    if args.top_k is not None:
        params["top_k"] = args.top_k

    rows = []
    worst = []
    for bucket, sentences in BUCKETS.items():
        for text in sentences:
            per_seed = []
            for s in range(args.seeds):
                try:
                    wav = synth_seeded(text, 1000 + s * 37, params)
                    hyp = transcribe(wav)
                except Exception as e:
                    hyp = f"<error {e}>"
                w = wer(text, hyp)
                wm = matched_wer(text, hyp)   # step B: matched normalisation
                t = tail_recall(text, hyp)
                per_seed.append({"seed": 1000 + s * 37, "wer": w,
                                 "wer_matched": wm, "tail": t, "hyp": hyp})
            mw = sum(p["wer"] for p in per_seed) / len(per_seed)
            mm = sum(p["wer_matched"] for p in per_seed) / len(per_seed)
            mt = sum(p["tail"] for p in per_seed) / len(per_seed)
            rows.append({"bucket": bucket, "text": text, "wer": mw,
                         "wer_matched": mm, "tail": mt, "seeds": per_seed})
            worst.append((mm, bucket, text, per_seed))
            print(f"  raw {mw*100:5.1f}%  matched {mm*100:5.1f}%  "
                  f"tail {mt*100:3.0f}%  [{bucket:7}] {text[:38]}")

    def agg(bucket):
        sel = [r for r in rows if r["bucket"] == bucket]
        return (sum(r["wer_matched"] for r in sel) / len(sel),
                sum(r["tail"] for r in sel) / len(sel))

    summary = {}
    for b in BUCKETS:
        w, t = agg(b)
        summary[b] = {"wer": w, "tail": t}
        print(f"\n  BUCKET {b:8} WER {w*100:5.1f}%  tail {t*100:3.0f}%")
    overall_w = sum(r["wer"] for r in rows) / len(rows)
    overall_t = sum(r["tail"] for r in rows) / len(rows)
    print(f"  OVERALL        WER {overall_w*100:5.1f}%  tail {overall_t*100:3.0f}%")

    worst.sort(reverse=True)
    print("\n  worst 5 sentences:")
    for mw, b, text, ps in worst[:5]:
        print(f"   {mw*100:5.1f}% [{b}] {text[:44]}")
        print(f"          heard: {ps[0]['hyp'][:64]}")

    payload = {
        "seeds": args.seeds,
        "params": params,
        "summary": summary,
        "overall_wer": overall_w,
        "overall_tail": overall_t,
        "rows": rows,
        "ref_clips": ref_clip_report(),
        "normalisation": normalisation_probe(),
    }
    os.makedirs(os.path.dirname(args.json), exist_ok=True)
    with open(args.json, "w") as fh:
        json.dump(payload, fh, indent=2)
    print(f"\nwritten {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())