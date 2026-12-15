#!/usr/bin/env python3
"""Word error rate + vocab-term hit rate for fixture transcripts.

Usage:
  python tools/asr_wer.py REF HYP [--json]
REF and HYP may be literal text or paths to .txt files. Both sides go through
asr_service.textnorm.normalize (P2-3 written-form map applied to both).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engines"))

from asr_service import textnorm as T  # noqa: E402


def _resolve(value: str) -> str:
    path = Path(value)
    if path.exists() and path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference")
    parser.add_argument("hypothesis")
    parser.add_argument("--json", action="store_true", help="print JSON report")
    args = parser.parse_args()

    ref = _resolve(args.reference)
    hyp = _resolve(args.hypothesis)
    wr = T.wer_report(ref, hyp)
    tr = T.term_hit_rate(ref, hyp)

    if args.json:
        print(json.dumps({"wer": wr, "terms": tr}, indent=2))
        return 0

    wer_s = "n/a (empty reference)" if wr["wer"] is None else f"{wr['wer'] * 100:.2f}%"
    print(f"ref: {wr['ref_norm']}")
    print(f"hyp: {wr['hyp_norm']}")
    print(f"WER: {wer_s}  ({wr['errors']} errors / {wr['ref_words']} words: "
          f"{wr['substitutions']} sub, {wr['insertions']} ins, {wr['deletions']} del)")
    if tr["rate"] is None:
        print("vocab terms: none in reference")
    else:
        print(f"vocab-term hit rate: {tr['rate'] * 100:.0f}% "
              f"({len(tr['hit'])}/{tr['total']}) — in ref: {', '.join(tr['terms_in_ref'])}")
        if tr["missing"]:
            print(f"  missing from hyp: {', '.join(tr['missing'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
