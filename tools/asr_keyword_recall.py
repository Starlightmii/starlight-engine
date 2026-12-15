"""Step 6(d): keyword recall gate for ASR phrase boosting.

Synthesizes short clips that CONTAIN the project names, transcribes them,
and reports how many come back correctly. Boosting should raise recall on
exactly those tokens without hurting ordinary sentences (checked separately
with the round-trip WER harness).

    python3 tools/asr_keyword_recall.py
"""
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                ".."))
from tools.tts_roundtrip import (post_wav_asr, synthesize, wer,  # noqa: E402
                                norm, tail_recall)

# Each probe embeds a term in a natural carrier sentence.
PROBES = [
    ("Starlight", "Starlight, are you there?"),
    ("Moonlight", "Moonlight, what time is it?"),
    ("GPT-SoVITS", "The GPT-SoVITS voice is ready."),
    ("llama.cpp", "llama.cpp is serving the model."),
    ("MiniCPM", "MiniCPM answered that one."),
    ("Parakeet", "Parakeet is transcribing now."),
    ("Nemotron", "Nemotron was the old model."),
    ("OmniRoute", "OmniRoute proxies the request."),
]
# Plain sentences with no project terms: boosting must not distort these.
NEUTRAL = [
    "What would you like to talk about tonight?",
    "Opening the terminal now.",
    "That is definitely wrong.",
]


def recall_of(term, hyp):
    """Was the term heard back, ignoring case/punctuation?

    Ordered SUBSEQUENCE match, not `in` on a list: `['moonlight'] in
    ['moonlight','what']` is False because `in` compares ELEMENTS, which is
    why the first run of this harness reported 0% recall on perfect audio.
    """
    t, h = norm(term), norm(hyp)
    if not t:
        return False
    i = 0
    for w in h:
        if i < len(t) and w == t[i]:
            i += 1
    return i == len(t)


def main():
    hits, rows = 0, []
    for term, text in PROBES:
        try:
            hyp = post_wav_asr(synthesize(text, "qiqi"))
        except Exception as e:
            hyp = f"<error {e}>"
        ok = recall_of(term, hyp)
        hits += ok
        rows.append((term, ok, hyp))
        print(f"  {'HIT ' if ok else 'MISS'} {term:12} | {hyp[:60]}")
    kw = hits / len(PROBES)

    print("\n  neutral sentences (boosting must not hurt these):")
    nwers = []
    for text in NEUTRAL:
        hyp = post_wav_asr(synthesize(text, "qiqi"))
        w = wer(text, hyp)
        nwers.append(w)
        print(f"    WER {w*100:5.1f}%  {text[:40]} -> {hyp[:44]}")
    mw = sum(nwers) / len(nwers)
    print(f"\n  keyword recall {kw*100:.0f}% ({hits}/{len(PROBES)}) | "
          f"neutral mean WER {mw*100:.1f}%")
    return 0 if kw >= 0.75 and mw < 0.25 else 1


if __name__ == "__main__":
    raise SystemExit(main())