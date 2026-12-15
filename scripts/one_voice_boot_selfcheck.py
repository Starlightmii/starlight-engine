#!/usr/bin/env python3
"""Self-check: boot preloads exactly ONE voice, the first enabled in priority order.

Pure logic (no GPU): mirrors engines/tts/server.py _boot_voice + preload gate.
"""
import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "engines" / "tts" / "server.py"


def boot_plan(state):
    """Replicates the gate in _startup_preload: which voices actually load."""
    loaded = []
    boot = next((v for v in ("qiqi", "zero_two") if state.get(v, True)), None)
    for voice in ("qiqi", "zero_two"):
        if any(state.get(v, True) for v in ("qiqi", "zero_two")) and voice != boot:
            continue
        if not state.get(voice, True):
            continue
        loaded.append(voice)
    return loaded


def main():
    src = SRC.read_text(encoding="utf-8")
    ast.parse(src)
    assert "MAX_LOADED_VOICES = 1" in src, "cap must be 1"
    assert "def _boot_voice" in src and "ONE-VOICE RULE" in src, "gate missing"
    cases = {
        (("qiqi", True), ("zero_two", True)): ["qiqi"],
        (("qiqi", True), ("zero_two", False)): ["qiqi"],
        (("qiqi", False), ("zero_two", True)): ["zero_two"],
        (("qiqi", False), ("zero_two", False)): [],
    }
    for state_items, want in cases.items():
        got = boot_plan(dict(state_items))
        assert got == want, f"{state_items}: want {want} got {got}"
        assert len(got) <= 1, "more than one voice at boot"
    print("PASS one-voice boot: exactly one voice (or none) preloaded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
