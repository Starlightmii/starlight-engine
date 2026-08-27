"""Pipeline strip — permanent compact realtime status line.

    [MIC] -> [WAKE] -> [VERIFY] -> [ASR] -> [LLM] -> [TTS] -> [SPEAK]

Current stage highlighted (bright), inactive dim, complete positive (ok),
failed error (crit). Driven by AppState.stage_active / stage_done.
"""
from .state import PIPELINE, State

# Which pipeline stages count as "done" once we've moved past them.
_ORDER = {name: i for i, name in enumerate(PIPELINE)}


def draw_pipeline(win, reg, app_state, connected, rms=0.0):
    x, y, w = reg.x, reg.y, reg.w
    # clear the whole strip first so switching between the OFFLINE text and
    # the centered stage boxes never leaves stale glyphs behind
    for k in range(w):
        win.put(x + k, y, " ", 0)
    # live mic level meter on the far left (dances with capture RMS)
    blocks = "▁▂▃▄▅▆▇█"
    lvl = int(max(0, min(7, rms * 7)))
    win.put(x + 1, y, "MIC", 1)
    win.put(x + 5, y, blocks[lvl], 4 if lvl > 4 else 2)
    active = app_state.stage_active
    done = app_state.stage_done
    failed = app_state.stage_failed
    state = app_state.state

    # build the segments with their levels
    segs = []
    for name in PIPELINE:
        if name in failed:
            lvl, mark = 5, "✗"          # error
        elif name == active:
            lvl, mark = 4, "▶"          # active (accent)
        elif name in done or _past(name, active, state):
            lvl, mark = 3, "✓"          # complete (positive)
        else:
            lvl, mark = 1, "·"          # inactive (dim)
        segs.append((name, lvl, mark))

    # lay out: [MIC]→[WAKE]→... centered in the strip
    parts = []
    for name, lvl, mark in segs:
        parts.append((f"[{name}]", lvl, mark))
    arrow = "→"
    total_len = sum(len(p[0]) for p in parts) + (len(parts) - 1) * len(arrow)
    cx = x + max(0, (w - total_len) // 2)
    if not connected:
        # offline: whole strip dim with a clear marker
        text = "· · ·  OFFLINE — waiting for engine  · · ·"
        for k, ch in enumerate(text[:w]):
            win.put(x + k, y, ch, 1)
        return
    for i, (label, lvl, mark) in enumerate(parts):
        # draw the stage box
        for k, ch in enumerate(label):
            win.put(cx + k, y, ch, lvl)
        cx += len(label)
        # status mark just after the box
        win.put(cx, y, mark, lvl)
        cx += 1
        if i < len(parts) - 1:
            for k, ch in enumerate(arrow):
                win.put(cx + k, y, ch, 1)
            cx += len(arrow)


def _past(name, active, state):
    """A stage is implicitly complete if the active stage is later in the
    pipeline (or we're speaking/idle after a turn)."""
    if active is None:
        return state in (State.SPEAKING,) and name in ("MIC", "WAKE", "VERIFY", "ASR", "LLM")
    ai = _ORDER.get(active, -1)
    ni = _ORDER.get(name, 99)
    return ni < ai
