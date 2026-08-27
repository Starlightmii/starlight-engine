"""Starlight OS — the unified control deck.

A single terminal surface that OPERATES the whole Moonlight/Starlight
stack: live service board, real feature toggles (hot-written to
master.yaml), GPU gauges, event feed, and a command line — all wrapped
around the living moon. Two personas: Moonlight (calm cyan) and
Zero Two (sharp magenta).

    engines/voice/staros/
        __init__.py
        data.py      background poller -> immutable snapshot
        control.py   real actions (systemctl, POST /toggles, /turn, persona)
        panels.py    hairline panels: services, toggles, gpu, events
        app.py       layout, keys, command line, boot sequence, animation

Launch:  starlight os [moonlight|zero_two]
"""
