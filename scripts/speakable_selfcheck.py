#!/usr/bin/env python3
"""Self-check: TTS _speakable crash guard (engines/tts/server.py).

Reads MoonlightHandler._speakable from the source with AST (no exec, no GPU,
no torch import). Verifies:
  * it is decorated @staticmethod (a missing decorator made every /say raise
    TypeError because `self` was passed as an extra argument), and
  * the regex it applies, taken from the real source, classifies text correctly.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "engines" / "tts" / "server.py"


def find_speakable(tree: ast.Module) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_speakable":
            return node
    raise AssertionError("_speakable not found in server.py")


def extract_pattern(fn: ast.FunctionDef) -> tuple[str, int]:
    """Return (pattern, flags) of the re.sub call inside _speakable."""
    for node in ast.walk(fn):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "sub" and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            pattern = node.args[0].value
            flags = re.UNICODE
            for kw in node.keywords:
                if kw.arg == "flags" and isinstance(kw.value, ast.Attribute):
                    flags = getattr(re, kw.value.attr, re.UNICODE)
            return pattern, flags
    raise AssertionError("_speakable has no re.sub(pattern, ...) call")


def main() -> int:
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    fn = find_speakable(tree)
    decorators = [ast.unparse(d) for d in fn.decorator_list]
    if "staticmethod" not in decorators:
        print("FAIL _speakable is missing @staticmethod")
        return 1

    pattern, flags = extract_pattern(fn)
    cases = {
        "Hello there!": True,
        "你好": True,
        "Hi 2 u": True,
        "!!!": False,
        "🙂🙂": False,
        "───": False,
        "": False,
    }
    for text, want in cases.items():
        got = bool(re.sub(pattern, "", text, flags=flags).strip())
        if got != want:
            print(f"FAIL _speakable({text!r}) = {got}, want {want}")
            return 1
    print("PASS _speakable: @staticmethod present, regex classification correct")
    return 0


if __name__ == "__main__":
    sys.exit(main())
