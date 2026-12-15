"""Chunk-compute spike classifier (P1-4).

Reads journald JSON for starlight-asr (or any stream of {"evt":"chunk",...}
JSON lines) and classifies chunks whose total_ms exceeds a threshold:

  first_of_utterance  idx == 0 (utterance cold start)
  cold_after_idle    first chunk after >= --idle-cold s without any engine work
  gc                 a GC pause >= 5 ms ended within 500 ms before the chunk
  left_growth        left_frames is a new maximum for its stream (buffer still
                     filling toward the 70-frame window; shape growth)
  steady             none of the above (fallback / possible contention)

Usage:
  journalctl --user -u starlight-asr -o json --since "10 min ago" \
      | python tools/asr_chunk_analysis.py [--spike-ms 80] [--idle-cold 30]
"""
import argparse
import json
import sys


def parse_journal(line):
    try:
        d = json.loads(line)
    except ValueError:
        return None
    if not isinstance(d, dict) or "__REALTIME_TIMESTAMP" not in d:
        return None
    msg = d.get("MESSAGE")
    if isinstance(msg, list):
        msg = b"".join(msg).decode("utf-8", "replace")
    if not isinstance(msg, str) or '"evt": "chunk"' not in msg and '"evt":"chunk"' not in msg:
        return None
    i = msg.find("{")
    try:
        entry = json.loads(msg[i:])
    except ValueError:
        return None
    entry["_wall"] = int(d["__REALTIME_TIMESTAMP"]) / 1e6
    return entry


def pct(vals, p):
    if not vals:
        return None
    vals = sorted(vals)
    k = max(0, min(len(vals) - 1, int(round((p / 100.0) * (len(vals) - 1)))))
    return vals[k]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spike-ms", type=float, default=80.0,
                    help="classify chunks with total_ms >= this (default 80)")
    ap.add_argument("--idle-cold", type=float, default=30.0,
                    help="seconds of engine idleness that make the next chunk cold (default 30)")
    args = ap.parse_args()

    chunks = []
    for line in sys.stdin:
        e = parse_journal(line)
        if e is not None:
            chunks.append(e)
    if not chunks:
        print("no chunk events found")
        return
    chunks.sort(key=lambda c: (c["_wall"], c.get("idx", 0)))

    streams = {}
    prev_wall = None
    for c in chunks:
        utt = c.get("utt", "?")
        st = streams.setdefault(utt, {"max_left": -1, "rows": []})
        c["idle_before"] = (c["_wall"] - prev_wall) if prev_wall is not None else None
        prev_wall = c["_wall"]
        if c.get("left_frames", -1) > st["max_left"]:
            c["new_max_left"] = True
            st["max_left"] = c["left_frames"]
        else:
            c["new_max_left"] = False
        st["rows"].append(c)

    spikes = [c for c in chunks if c["total_ms"] >= args.spike_ms]
    buckets = {}
    for c in spikes:
        if c.get("idx") == 0:
            b = "first_of_utterance"
        elif c.get("idle_before") is not None and c["idle_before"] >= args.idle_cold:
            b = "cold_after_idle"
        elif (c.get("gc_since_ms", 1e9) < 500 and c.get("gc_pause_ms", 0) >= 5):
            b = "gc"
        elif c.get("new_max_left"):
            b = "left_growth"
        else:
            b = "steady"
        buckets.setdefault(b, []).append(c)

    print(f"chunks={len(chunks)} streams={len(streams)} "
          f"threshold={args.spike_ms}ms spikes={len(spikes)}")
    totals = [c["total_ms"] for c in chunks]
    encs = [c["enc_ms"] for c in chunks]
    print(f"all: total p50={pct(totals,50):.1f} p95={pct(totals,95):.1f} "
          f"max={max(totals):.1f}; enc p50={pct(encs,50):.1f} p95={pct(encs,95):.1f}")
    print("\nspike buckets:")
    for b in ("first_of_utterance", "cold_after_idle", "gc", "left_growth", "steady"):
        rows = buckets.get(b, [])
        if rows:
            print(f"  {b:18s} n={len(rows):3d} "
                  f"max={max(r['total_ms'] for r in rows):.1f}ms "
                  f"enc_max={max(r['enc_ms'] for r in rows):.1f}ms")

    print("\ntop spikes:")
    for c in sorted(spikes, key=lambda c: -c["total_ms"])[:12]:
        print(f"  utt={c.get('utt','?')[-8:]} idx={c.get('idx'):3d} "
              f"left={c.get('left_frames')} enc={c.get('enc_ms'):.1f} "
              f"dec={c.get('dec_ms'):.1f} total={c['total_ms']:.1f} "
              f"idle={c.get('idle_before',-1):.2f}s "
              f"gc_since={c.get('gc_since_ms','-')}")

    print("\nenc_ms by left_frames (first 12 buckets):")
    by_left = {}
    for c in chunks:
        by_left.setdefault(c.get("left_frames", -1), []).append(c["enc_ms"])
    for lf in sorted(by_left)[:12]:
        v = by_left[lf]
        print(f"  left={lf:3d} n={len(v):4d} enc p50={pct(v,50):.1f} "
              f"p95={pct(v,95):.1f} max={max(v):.1f}")


if __name__ == "__main__":
    main()
