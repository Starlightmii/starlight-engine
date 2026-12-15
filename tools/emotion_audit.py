#!/usr/bin/env python3
"""Step 5(f): replay detect() over the recent conversation log.

Writes every line that WOULD have been routed to an emotion to a CSV for
human review. This is the tool that would have caught the 'ugh' inside
'though' incident before it reached the speaker: that sentence appears in
the log, and it shows up here as a false positive.

    python3 tools/emotion_audit.py                 # last 500 lines
    python3 tools/emotion_audit.py --lines 2000 --out /tmp/audit.csv
"""
import argparse
import csv
import datetime
import json
import os
import sys
import importlib.util

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ER_PATH = os.path.join(REPO, "engines", "tts", "emotion_router.py")
DEFAULT_LOG = os.path.expanduser(
    "~/.hermes/moonlight-voice/conversations.jsonl")


def load_router():
    spec = importlib.util.spec_from_file_location("emotion_router_audit", ER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_log(path, limit):
    """[(ts, user_text, reply)] newest last, at most `limit` rows."""
    rows = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            user = d.get("text") or d.get("user") or d.get("input") or ""
            reply = d.get("response") or d.get("reply") or d.get("assistant") or ""
            ts = d.get("timestamp") or d.get("ts") or ""
            rows.append((ts, str(user), str(reply)))
    return rows[-limit:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", type=int, default=500)
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--out", default=os.path.join(REPO, "logs", "emotion_audit.csv"))
    args = ap.parse_args()

    ER = load_router()
    rows = read_log(args.log, args.lines)
    if not rows:
        print(f"emotion_audit: no conversation rows in {args.log}")
        return 0

    routed, tagged = [], 0
    for ts, user, reply in rows:
        for field, text in (("user", user), ("assistant", reply)):
            if not text:
                continue
            emo, _ = ER.detect(text)
            if emo is None:
                continue
            tagged += 1
            routed.append({
                "ts": ts,
                "field": field,
                "detected": emo,
                "auto_allowed_now": ER.auto_emotion_allowed("qiqi"),
                "text": " ".join(text.split())[:160],
            })

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    new = not os.path.exists(args.out) or os.path.getsize(args.out) == 0
    with open(args.out, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["ts", "field", "detected",
                                           "auto_allowed_now", "text"])
        if new:
            w.writeheader()
        w.writerows(routed)

    print(f"scanned {len(rows)} conversation lines ({len(rows)*2} texts)")
    print(f"would have routed an emotion: {len(routed)} "
          f"({tagged/len(rows)*2:.1f}% of texts)")
    print(f"auto_emotion allowed today: {ER.auto_emotion_allowed('qiqi')} "
          f"({ER.clips_for('qiqi','happy')} clip/emotion < "
          f"{ER.MIN_REFS_PER_EMOTION}) -> none of these will be spoken")
    print(f"written to {args.out}")
    for r in routed[:10]:
        print(f"  {r['detected']:10} {r['field']:9} {r['text'][:70]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())