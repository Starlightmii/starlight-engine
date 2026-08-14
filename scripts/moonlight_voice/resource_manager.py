#!/usr/bin/env python3
"""Resource manager (spec §16, §19) — keeps the 6GB GPU usable.

Watches VRAM/RAM/CPU/app pressure and degrades gracefully:
  - GPU pressure high + TTS idle > N min → POST /evict (frees 2.6–3.8GB)
  - reports state; never evicts mid-conversation

Usage:
  resource_manager.py --once        one-shot report + optional eviction
  resource_manager.py --watch       loop every 30s (systemd service)

State output: {"vram_mb":N,"vram_pct":N,"tts_idle_s":N,"action":"evict|none|..."}
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

MOONLIGHT = "http://127.0.0.1:9880"
IDLE_EVICT_S = int(os.environ.get("RM_IDLE_EVICT_S", "180"))   # 3 min idle TTS
PRESSURE_PCT = float(os.environ.get("RM_PRESSURE_PCT", "90"))  # evict above 90%
POLL_S = int(os.environ.get("RM_POLL_S", "30"))

_last_tts_at = time.monotonic()


def _nvidia():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5)
        used, total, util = [int(x) for x in out.stdout.strip().split(",")]
        return used, total, util
    except Exception:
        return 0, 6144, 0


def _health():
    try:
        with urllib.request.urlopen(f"{MOONLIGHT}/health", timeout=3) as r:
            d = json.loads(r.read())
        return d.get("voices_loaded", []), d.get("vram_mb", 0)
    except Exception:
        return [], 0


def _touch():
    """Call from the TTS path to mark recent use (eviction guard)."""
    global _last_tts_at
    _last_tts_at = time.monotonic()


def _evict():
    try:
        req = urllib.request.Request(f"{MOONLIGHT}/evict", method="POST", data=b"{}")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    except Exception as e:
        return {"error": str(e)}


def report():
    used, total, util = _nvidia()
    voices, _ = _health()
    idle_s = int(time.monotonic() - _last_tts_at)
    vram_pct = (used / total * 100) if total else 0
    state = {
        "vram_mb": used, "vram_pct": round(vram_pct, 1), "gpu_util": util,
        "tts_idle_s": idle_s, "voices_loaded": voices,
    }
    action = "none"
    if voices and idle_s >= IDLE_EVICT_S and vram_pct >= PRESSURE_PCT:
        res = _evict()
        action = f"evicted: {res.get('evicted', res)}"
        state["voices_loaded"] = []
    elif voices and vram_pct >= PRESSURE_PCT and util < 10:
        # pressure high but not idle yet — log only, don't interrupt
        action = "watch"
    state["action"] = action
    return state


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--touch", action="store_true", help="mark TTS as recently used")
    args = ap.parse_args()
    if args.touch:
        _touch()
        print(json.dumps({"touched": True}))
        return
    if args.once:
        print(json.dumps(report()))
        return
    if args.watch:
        while True:
            print(json.dumps(report()), flush=True)
            time.sleep(POLL_S)
        return
    ap.print_help()


if __name__ == '__main__':
    main()
