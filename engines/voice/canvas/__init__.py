"""Starlight Canvas: CPU-only Wayland overlay/document renderer.

The package keeps all GPU-sensitive toolkit imports in ``window.py`` so the
renderer and loopback server can run in the normal voice Python environment
without PyGObject or WebKitGTK installed.
"""
from __future__ import annotations

__all__ = ["renderer", "server", "window"]
