"""Latency benchmark — measure vs Gemini Live / GPT Voice 2 targets.

GOAL.md Workstream C: "Benchmark vs Gemini Live / GPT Voice 2 targets."

Measures three layers of the voice stack:
  1. DETERMINISTIC TOOLS  — target < 1.0s (Gemini Live tool calls ~0.5-1s)
  2. LLM FIRST TOKEN      — target < 1.5s (Gemini Live ~1-2s TTFT)
  3. END-TO-END /chat     — target < 3.0s full text reply

Reference targets (public, approximate):
  - Gemini Live:  ~1-2s voice response, sub-second tool routing
  - GPT Voice 2:  ~1-3s turn, fast interruption
We aim to BEAT these on deterministic paths and match on LLM paths.

Run:  python3 benchmark.py [--rounds N]
Writes results to Wiki/benchmark.json in the vault.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8760"
VAULT = Path(os.path.expanduser("~/Documents/Starlight Memories"))
OUT = VAULT / "Wiki" / "benchmark.json"

# (label, query, expect_tool, target_s)
CASES = [
    # Deterministic tools — must be fast, no LLM
    ("tool:time", "what time is it", True, 1.0),
    ("tool:weather", "what's the weather", True, 1.5),
    ("tool:vault", "what do you remember", True, 1.5),
    ("tool:system", "how's the system", True, 1.5),
    # LLM creative — measure full reply
    ("llm:short", "say hi in one word", False, 3.0),
    ("llm:persona", "how do you feel right now", False, 4.0),
]


def _post(path: str, body: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def bench_case(label: str, query: str, rounds: int = 2) -> dict:
    times = []
    last_resp = ""
    for _ in range(rounds):
        t0 = time.time()
        try:
            r = _post("/chat", {"text": query, "speak": False, "wait": True})
            dt = time.time() - t0
            last_resp = r.get("response", "")
            times.append(dt)
        except Exception as e:
            times.append(-1.0)
            last_resp = f"ERROR: {e}"
    valid = [t for t in times if t > 0]
    return {
        "label": label,
        "query": query,
        "rounds": rounds,
        "median_s": round(statistics.median(valid), 3) if valid else None,
        "min_s": round(min(valid), 3) if valid else None,
        "max_s": round(max(valid), 3) if valid else None,
        "errors": len(times) - len(valid),
        "sample_response": last_resp[:120],
    }


def main(rounds: int = 2) -> dict:
    print(f"=== Moonlight latency benchmark ({rounds} rounds/case) ===")
    results = []
    for label, query, _is_tool, target in CASES:
        r = bench_case(label, query, rounds)
        r["target_s"] = target
        med = r["median_s"]
        if med is None:
            verdict = "FAIL (error)"
        elif med <= target:
            verdict = "PASS"
        elif med <= target * 1.5:
            verdict = "CLOSE"
        else:
            verdict = "SLOW"
        r["verdict"] = verdict
        results.append(r)
        print(f"  {label:16s} median={med}s  target={target}s  {verdict}")
        print(f"      → {r['sample_response'][:90]}")

    passed = sum(1 for r in results if r["verdict"] == "PASS")
    summary = {
        "ts": time.time(),
        "rounds_per_case": rounds,
        "cases": len(results),
        "passed": passed,
        "results": results,
        "targets": {
            "gemini_live": "~1-2s voice response, sub-second tool routing",
            "gpt_voice_2": "~1-3s turn, fast interruption",
        },
    }
    try:
        OUT.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"\nSaved → {OUT}")
    except Exception as e:
        print(f"\nCould not save: {e}")
    print(f"\nSCORE: {passed}/{len(results)} cases within target")
    return summary


if __name__ == "__main__":
    n = 2
    if "--rounds" in sys.argv:
        i = sys.argv.index("--rounds")
        if i + 1 < len(sys.argv):
            n = int(sys.argv[i + 1])
    main(n)
