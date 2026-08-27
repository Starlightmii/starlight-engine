"""Moonlight OS v2 — a quiet presence.

Blank-slate terminal UI. One living moon rendered in braille dots; the
rest is typography and negative space. No boxes, no panels, no chrome.

    engines/voice/moon/
        __init__.py
        moon.py     braille dot-buffer + the moon renderer
        chrome.py   header / status / footer (hairline typography)
        app.py      loop, input, diff renderer, data wiring

The classic cockpit lives on at `starlight cockpit classic`.
"""
