"""Starlight TUI v3 — Jarvis/Ultron futuristic control center.

Modules:
  theme    — persona color system + glyphs
  data     — background poller → snapshot + rolling history
  widgets  — braille arc-reactor, sparklines, gauges, frames
  commands — slash commands (v2 parity) + palette registry
  app      — the curses application
"""
from .app import main, App

__all__ = ["main", "App"]
