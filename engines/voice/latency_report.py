#!/usr/bin/env python3
"""Per-turn stage latency from voice-loop [TIMELINE] journal lines.

Usage: python3 latency_report.py ["15 min ago"]
Columns are seconds relative to each turn's asr_start:
  fast_reply   when the fast path logged its response
  say          first tts_say_N (sentence handed to TTS)
  heard        first tts_done_N (TTS actually finished playing a sentence)
  e2e          loop_complete - asr_start
Print "python3 latency_report.py" with no args for a built-in self-check.
"""
import re
import subprocess
import sys

TL = re.compile(r"\[TIMELINE\] ([\d.]+)s ([\w]+)")


def events(since: str):
    out = subprocess.run(
        ["journalctl", "--user", "-u", "starlight-voice-loop",
         "--since", since, "--no-pager", "-o", "cat"],
        capture_output=True, text=True).stdout
    for m in TL.finditer(out):
        yield float(m.group(1)), m.group(2)


def turns(since: str):
    """Group timeline events into turns: asr_start .. loop_complete."""
    cur = None
    for t, ev in events(since):
        if ev == "asr_start":
            cur = {"start": t}
            continue
        if cur is None:
            continue
        base = cur.get("done", cur["start"])
        if ev == "asr_done":
            cur["done"] = t
            cur["asr"] = t - cur["start"]
        elif ev == "fast_reply" and "fast_reply" not in cur:
            cur["fast_reply"] = t - cur["start"]
        elif ev.startswith("tts_say") and "say" not in cur:
            cur["say"] = t - cur["start"]
        elif ev.startswith("tts_done") and "heard" not in cur:
            cur["heard"] = t - cur["start"]
        elif ev == "loop_complete":
            cur["e2e"] = t - cur["start"]
            yield cur
            cur = None


def main():
    if len(sys.argv) < 2:
        # self-check: minimal parser assertions (assert-based, no fixtures)
        src = "x [TIMELINE] 0.500s asr_start: {}\nx [TIMELINE] 1.200s asr_done: {}\nx [TIMELINE] 1.400s tts_say_0: {}\nx [TIMELINE] 2.600s tts_done_0: {}\nx [TIMELINE] 2.700s loop_complete: {}"
        ev = [ (float(m[0]), m[1]) for m in TL.findall(src) ]
        assert ev[0] == (0.5, "asr_start") and ev[-1] == (2.7, "loop_complete")
        print("self-check OK")
        return
    hdr = ("asr", "fast_reply", "say", "heard", "e2e")
    rows = list(turns(sys.argv[1]))
    if not rows:
        print("no turns in window")
        return
    print(f"{len(rows)} turns | " + " | ".join(f"{h:>10}" for h in hdr))
    for i, r in enumerate(rows):
        print(f"{i:>10} | " + " | ".join(f"{r.get(h, float('nan')):>10.2f}" for h in hdr))
    for h in hdr:
        vals = sorted(r[h] for r in rows if h in r)
        if vals:
            print(f"median {h:>10}: {vals[len(vals)//2]:.2f}s")


if __name__ == "__main__":
    main()
