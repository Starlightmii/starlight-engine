#!/usr/bin/env python3
"""ANGER RETUNE (2026-09-21, Phase A item 4): promote real angry refs.

Problem: emotion_refs.json has NO 'angry' entry for either voice, so every
angry render rode the FALLBACK chain — qiqi-angry sounded scared (fearful
clip), hutao-angry sounded bored (disgusted clip). Root causes in the builder
(~/ab_3way/make_refs.py):
  - hutao HAS 4 angry-labeled slices (3 at >=0.99 conf: Elemental Burst 03,
    Vo card ingame easy 04, Vo card ingame hard 04) but they lost the
    confidence-weighted PARENT-CLIP majority rollup to other labels.
  - qiqi has 5 disgusted slices but only the Low_HP one has a resolvable
    fw.list text ("Danger."), so the builder's texts gate dropped them.

Promotes slice-level evidence directly (merge-only, atomic, backup first):
  - hutao: angry ref = highest-confidence angry slice with a real wav
    (>=1.5s floor: combat grunts are interjection refs, not sentences).
  - qiqi: disgusted ref from her 0.995-conf disgusted slice (feeds
    ALIAS_BY_VOICE['qiqi']['angry'] -> disgusted in emotion_router.py).

Never deletes or overwrites existing emotions.
Usage: python3 promote_angry_refs.py [--dry-run]
"""
import json
import os
import re
import shutil
import sys
import wave

CFG = "/home/starlight/gptsovits_models/run_configs_v2/configs"
WAVDIR = "/home/starlight/Projects/gptsovits-colab-emotion/data/{voice}/wav"
LIB = os.path.expanduser("~/moonlight_voices/library/emotion_refs.json")
# SoVITS enforces a HARD 3-10s ref range at inference (500s otherwise,
# verified 2026-09-21: all 4 hutao angry slices are 1.63-1.95s). Promoter
# floor matches the floor; sub-3s takes need a manual pad into
# library/refs_padded/ (see emotion_refs.json 'pad' provenance key).
MIN_DUR, MAX_DUR = 3.0, 10.0


def load_texts(voice):
    out = {}
    with open(f"{CFG}/{voice}_fw.list") as fh:
        for ln in fh:
            p = ln.rstrip("\n").split("|")
            if len(p) >= 4:
                out[os.path.basename(p[0])] = p[3].strip()
    return out


def wav_duration(path):
    try:
        with wave.open(path) as w:
            return w.getnframes() / w.getframerate()
    except Exception:
        return None


def slice_candidates(voice, slice_base):
    """emotion.jsonl slice basename -> candidate local wav basenames.

    Slice:  'VO Hu Tao Elemental Burst 03.wav_0000000000_0000062400.wav'
    Local:  'mi_train_VO Hu Tao Elemental Burst 03.ogg_0000000000_0000062400.wav'
    (fw.list confirms .ogg stems + mi_train_ prefix for hutao; qiqi uses
    qiqi_train_ — try every prefix, both .wav and .ogg stems).
    """
    m = re.match(r"^(.+)\.wav_(\d+)_(\d+)\.wav$", slice_base)
    if not m:
        return []
    stem, a, b = m.group(1), m.group(2), m.group(3)
    cands, seen = [], set()
    for pre in ("mi_train_", "qiqi_train_", f"{voice}_train_", ""):
        for cand in (f"{pre}{stem}_{a}_{b}.wav",
                     f"{pre}{stem}.ogg_{a}_{b}.wav"):
            if cand not in seen:
                seen.add(cand)
                cands.append(cand)
    return cands


def best_ref(voice, emotion, local, texts):
    """Highest-confidence <emotion> slice that resolves to wav + text."""
    rows = []
    with open(f"{CFG}/{voice}_emotion.jsonl") as fh:
        for ln in fh:
            r = json.loads(ln)
            if r.get("emotion", "").split("/")[-1] != emotion:
                continue
            rows.append((float(r.get("confidence", 0)),
                         os.path.basename(r["wav"])))
    rows.sort(reverse=True)
    for conf, slice_base in rows:
        for cand in slice_candidates(voice, slice_base):
            if cand not in local:
                continue
            f = os.path.join(WAVDIR.format(voice=voice), cand)
            d = wav_duration(f)
            if d is None or not (MIN_DUR <= d <= MAX_DUR):
                continue
            txt = texts.get(cand, "")
            if not txt:
                continue
            return {"path": f, "dur": round(d, 2), "text": txt}, conf, cand
    return None


def main():
    dry = "--dry-run" in sys.argv
    lib = json.load(open(LIB))
    backup = LIB + ".bak-anger-retune"
    if not dry and not os.path.exists(backup):
        shutil.copy2(LIB, backup)
        print(f"backup: {backup}")
    for voice, emotion in (("hutao", "angry"), ("qiqi", "disgusted")):
        if emotion in lib.get(voice, {}):
            print(f"[skip] {voice}/{emotion} already present")
            continue
        wdir = WAVDIR.format(voice=voice)
        local = set(os.listdir(wdir)) if os.path.isdir(wdir) else set()
        texts = load_texts(voice)
        hit = best_ref(voice, emotion, local, texts)
        if not hit:
            print(f"[miss] {voice}/{emotion}: no resolvable slice — left to fallback")
            continue
        entry, conf, cand = hit
        print(f"[promote] {voice}/{emotion}: {cand} (conf {conf:.3f}, "
              f"{entry['dur']}s) text={entry['text']!r}")
        if not dry:
            lib.setdefault(voice, {})[emotion] = entry
    if not dry:
        json.dump(lib, open(LIB, "w"), indent=1)
        print(f"written: {LIB}")
    for v in ("qiqi", "hutao"):
        print(v, "emos:", sorted(lib.get(v, {}).keys()))


if __name__ == "__main__":
    main()
