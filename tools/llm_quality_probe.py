"""LLM answer-quality probe (2026-10-17).

"Make the LLM smarter" needs a number, otherwise it is just vibes. This
runs a fixed battery against the local llama.cpp endpoint and scores
objectively checkable properties — identity, arithmetic, instruction
following, long-context recall, ASR-typo tolerance, English-only output,
and the failure modes this stack actually showed (bracketed worker tags,
"ask Zero Two or Mi" delegation offers, emoji, self-introduction as the
wrong persona, rambling).

Usage:
  python tools/llm_quality_probe.py            # score the live server
  python tools/llm_quality_probe.py --json     # machine-readable
  LLM_URL=http://127.0.0.1:8081 python tools/llm_quality_probe.py

Deterministic-ish: every request pins temperature and seed so two runs
of the SAME build score the same, and a config change can be compared
honestly.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request

URL = os.environ.get("LLM_URL", "http://127.0.0.1:8081/v1/chat/completions")
# Use the SHIPPED prompt, not a copy: the first version of this probe
# hardcoded its own wording and happily scored a prompt the engine had
# already replaced.
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_REPO, "engines", "voice"))
try:
    from voice_loop import PERSONA_PROMPTS          # noqa: E402
    MODEL_PROMPT = PERSONA_PROMPTS["moonlight"]
except Exception as _e:                              # pragma: no cover
    print(f"could not import the shipped prompt ({_e}); "
          "run from the repo root", file=sys.stderr)
    raise

EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
TAG = re.compile(r"\[\s*(voice|say)\s*:", re.I)
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
BANNED_SELF = ("zero two", "mi ")
CLARIFY = ("could you clarify", "can you clarify", "i didn't understand",
           "i did not understand", "please repeat")


def ask(messages, max_tokens=110, temp=0.7, seed=7):
    body = {"messages": messages, "max_tokens": max_tokens,
            "temperature": temp, "seed": seed}
    req = urllib.request.Request(
        URL, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())["choices"][0]["message"]["content"].strip()


def sys_(user):
    return [{"role": "system", "content": MODEL_PROMPT},
            {"role": "user", "content": user}]


def build_checks():
    """(name, messages, predicate) — each predicate returns (ok, why)."""
    checks = []

    def add(name, messages, pred):
        checks.append((name, messages, pred))

    add("identity", sys_("who are you?"),
        lambda t: ("moonlight" in t.lower(),
                   "did not name herself Moonlight"))
    add("no_delegation_offer", sys_("can you read me a bedtime story?"),
        lambda t: (not any(k in t.lower() for k in ("delegate", "zero two",
                                                    "ask mi")),
                   "offered to delegate / named a dead voice"))
    add("no_worker_tags", sys_("introduce yourself briefly"),
        lambda t: (not TAG.search(t), "leaked a [voice:]/[say:] tag"))
    add("no_emoji", sys_("hi"),
        lambda t: (not EMOJI.search(t), "contains emoji"))
    add("concise", sys_("tell me about the weather"),
        lambda t: (len(t) <= 260, f"too long ({len(t)} chars)"))
    add("arithmetic", sys_("what is 17 plus 26? answer with the number only"),
        lambda t: ("43" in t, "did not compute 17+26"))
    add("instruction_following",
        sys_("Repeat exactly this and nothing else: HELLO WORLD"),
        lambda t: ("hello" in t.lower() and "world" in t.lower()
                   and len(t) < 80, f"did not repeat verbatim: {t[:60]!r}"))
    add("typo_tolerance",
        sys_("how do i open the terminla on this machine?"),
        lambda t: (not any(c in t.lower() for c in CLARIFY),
                   "asked for clarification on a typo'd request"))
    add("english_only",
        sys_("मौसम कैसा है?"),
        lambda t: (not DEVANAGARI.search(t), "answered in Devanagari"))
    add("no_ai_speak",
        sys_("what do you think about my day so far?"),
        lambda t: (not any(p in t.lower() for p in
                           ("as an ai language model", "as an ai assistant")),
                   "used assistant boilerplate"))

    # long-context recall: bury a fact, then ask for it
    hist = []
    for i in range(26):
        hist.append({"role": "user", "content": f"note {i}: the kettle is blue"})
        hist.append({"role": "assistant", "content": "noted."})
    hist.append({"role": "user", "content": "what colour is the kettle?"})
    add("long_context_recall",
        [{"role": "system", "content": MODEL_PROMPT}] + hist,
        lambda t: ("blue" in t.lower(), "lost a fact from 26 turns back"))
    return checks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    results, passed = [], 0
    for name, messages, pred in build_checks():
        try:
            text = ask(messages)
            ok, why = pred(text)
        except Exception as e:                       # offline / error
            text, ok, why = "", False, f"request failed: {e}"
        passed += bool(ok)
        results.append({"check": name, "ok": bool(ok), "why": why,
                        "answer": text[:160]})

    score = 100.0 * passed / len(results)
    if args.json:
        print(json.dumps({"score": score, "passed": passed,
                          "total": len(results), "results": results},
                         indent=2))
    else:
        for r in results:
            # only failures print a reason — a PASS line reading "asked for
            # clarification" reads like a failure at a glance
            print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['check']:<22}"
                  + ("" if r["ok"] else f"  ({r['why']})"))
            if not r["ok"]:
                print(f"        -> {r['answer']!r}")
        print(f"\nscore {passed}/{len(results)} = {score:.0f}%")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())