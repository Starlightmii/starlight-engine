"""Moonlight OS v2 — a quiet presence.

Blank-slate terminal UI. One living moon rendered in braille dots; the
rest is typography and negative space. No boxes, no panels, no chrome.

    engines/voice/moon/
        __init__.py
        moon.py     braille dot-buffer + the moon renderer
        chrome.py   header / status / footer (hairline typography)
        app.py      loop, input, diff renderer, data wiring

The classic cockpit lives on at `starlight cockpit classic`.

Persona choice persists across sessions in
~/.hermes/starlight/moon_persona (written on change, read on boot).
"""
import os

PERSONA_FILE = os.path.expanduser("~/.hermes/starlight/moon_persona")


def load_persona(default="moonlight"):
    try:
        with open(PERSONA_FILE) as f:
            p = f.read().strip()
            return p or default
    except Exception:
        return default


def save_persona(name):
    try:
        os.makedirs(os.path.dirname(PERSONA_FILE), exist_ok=True)
        with open(PERSONA_FILE, "w") as f:
            f.write(str(name).lower())
    except Exception:
        pass
