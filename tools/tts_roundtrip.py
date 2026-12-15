#!/usr/bin/env python3
"""TTS -> ASR round-trip harness: WER + last-3-word recall.

Used by step 4(e) (sampling A/B) and step 7 (self-test gate). Synthesizes a
fixed sentence set through :9880, transcribes each WAV with the ASR service
on :8780, and scores:

    WER          standard Levenshtein over words
    tail_recall  fraction of the last 3 words heard in order
                 (catches "truncated endings", which WER averages away)

No third-party deps on purpose - it has to run in the plain project venv.
"""
import argparse
import difflib
import json
import math
import re
import sys
import urllib.request

TTS = "http://127.0.0.1:9880"
ASR = "http://127.0.0.1:8780"

# Mixed deliberately: long clause, numbers, project names, short tail.
DEFAULT_SENTENCES = [
    "I'm feeling steady right now, vitality eighty nine is up, though part of me is resting in Jaipur.",
    "What would you like to talk about tonight?",
    "Opening the terminal now.",
    "The MiniCPM language model answered that question in under a second.",
    "Parakeet transcribed three thousand two hundred and forty four samples.",
    "Please set a reminder for seven fifteen in the morning.",
    "That is definitely, absolutely wrong.",
    "She said hello to Starlight and then she waited.",
]

WORD_RE = re.compile(r"[a-z0-9']+")


def norm(s):
    return WORD_RE.findall((s or "").lower())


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


def tail_recall(ref, hyp, n=3):
    """Did the LAST n words survive? Order matters - this is the check that
    catches a clause cut off mid-sentence."""
    r, h = norm(ref), norm(hyp)
    if not r:
        return 1.0
    tail = r[-n:]
    if len(h) < n:
        return 0.0
    matcher = difflib.SequenceMatcher(None, r, h)
    kept = 0
    for block in matcher.get_matching_blocks():
        rs, _re_, ln = block
        for k in range(ln):
            if rs + k >= len(r) - n:
                kept += 1
    return kept / n


def http_json(url, payload=None, timeout=180, raw=False):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return body if raw else json.loads(body)


def synthesize(text, voice="qiqi", params=None):
    payload = {"text": text, "voice": voice, "fmt": "wav"}
    if params:
        payload.update(params)
    return http_json(f"{TTS}/synthesize", payload, raw=True)


def transcribe(wav):
    out = http_json(f"{ASR}/v1/audio/transcriptions", None, timeout=120)
    return out if isinstance(out, str) else out.get("text", "")


def post_wav_asr(wav_bytes, filename="rt.wav"):
    """The ASR speaks the OpenAI-compatible API: multipart/form-data with a
    'file' field. A raw body returns 400 invalid_audio "file field is
    required", which silently scored 100% WER before this was fixed."""
    b = "----starlightrt7f3a"
    body = (
        f"--{b}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: audio/wav\r\n\r\n"
    ).encode() + wav_bytes + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(f"{ASR}/v1/audio/transcriptions",
                                 data=body,
                                 headers={"Content-Type":
                                          f"multipart/form-data; boundary={b}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        body = r.read()
    try:
        d = json.loads(body)
        return d.get("text", "") if isinstance(d, dict) else str(d)
    except Exception:
        return body.decode("utf-8", "replace")


def run(sentences, voice="qiqi", params=None, verbose=True):
    rows = []
    for text in sentences:
        try:
            wav = synthesize(text, voice, params)
            hyp = post_wav_asr(wav)
        except Exception as e:
            rows.append({"ref": text, "hyp": f"<error {e}>", "wer": 1.0,
                         "tail": 0.0})
            continue
        row = {"ref": text, "hyp": hyp, "wer": wer(text, hyp),
               "tail": tail_recall(text, hyp)}
        rows.append(row)
        if verbose:
            print(f"  WER {row['wer']*100:5.1f}%  tail {row['tail']*100:3.0f}%  "
                  f"| {text[:46]}")
            print(f"            heard: {hyp[:70]}")
    if rows:
        mw = sum(r["wer"] for r in rows) / len(rows)
        mt = sum(r["tail"] for r in rows) / len(rows)
    else:
        mw = mt = 1.0
    if verbose:
        print(f"  -> mean WER {mw*100:.1f}% | mean tail recall {mt*100:.0f}%")
    return {"wer": mw, "tail": mt, "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", default="qiqi")
    ap.add_argument("--json", help="write full results here")
    ap.add_argument("--temperature", type=float)
    ap.add_argument("--top-k", type=int)
    ap.add_argument("--repetition-penalty", type=float)
    ap.add_argument("--sentence", action="append")
    args = ap.parse_args()
    params = {}
    if args.temperature is not None:
        params["temperature"] = args.temperature
    if args.top_k is not None:
        params["top_k"] = args.top_k
    if args.repetition_penalty is not None:
        params["repetition_penalty"] = args.repetition_penalty
    sentences = args.sentence or DEFAULT_SENTENCES
    res = run(sentences, args.voice, params or None)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())