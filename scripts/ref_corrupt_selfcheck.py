#!/usr/bin/env python3
"""Self-check: TTS reload trigger (engines/tts/ref_guard.py).

Only a populated-but-zero-length reference may trigger a voice reload.
An empty prompt_cache (fresh engine) must NOT, or every request reloads the
voice (the ~7 s zombie loop that leaked VRAM to ~2.97 GB).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engines" / "tts"))
from ref_guard import ref_audio_corrupt  # noqa: E402


class Eng:
    def __init__(self, cache: object) -> None:
        self.prompt_cache = cache


CASES: list[tuple[str, Eng, bool]] = [
    ("empty cache is NOT corrupt", Eng(None), False),
    ("empty list is NOT corrupt", Eng({"refer_spec": []}), False),
    ("good 1s reference is NOT corrupt", Eng({"refer_spec": [(None, np.zeros(16000))]}), False),
    ("zero-length reference IS corrupt", Eng({"refer_spec": [(None, np.zeros(10))]}), True),
]


def main() -> int:
    ok = True
    for name, eng, want in CASES:
        got = ref_audio_corrupt(eng)
        print(("PASS " if got == want else "FAIL ") + name)
        ok = ok and got == want
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
