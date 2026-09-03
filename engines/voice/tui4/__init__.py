"""Starlight tui4 — Textual control surface for the voice engine.

Design law: docs/tui/monospace-tui-design-standard.md (vendored Mono
standard). Contributor entry point: docs/tui/CONTRIBUTING-UI.md.

Run:  python3 -m engines.voice.tui4          (from repo root, moonlight venv)
      python3 -m engines.voice.tui4 --no-login
"""
from __future__ import annotations

from .app import StarlightApp, main

__all__ = ["StarlightApp", "main"]
