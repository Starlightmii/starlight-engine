"""Chrome — hairline typography around the moon. No boxes anywhere.

Layout (full height):

    row 0      MOONLIGHT                    moonlight · online · 15:04:11
    row 1      ─ hairline (dim, only when wide enough)
    ...        (the moon owns the middle — negative space around it)
    status     listening…  (one word, centered, accent)
    hairline
    footer     wake 12 · turns 3 · last 1.2s        q quit · / cmd · f freeze
"""
import time

# color levels: 0 empty · 1 dim · 2 mid · 3 bright · 4 accent · 5 alert
STATE_WORD = {
    "IDLE": "",
    "LISTENING": "listening…",
    "THINKING": "thinking…",
    "SPEAKING": "speaking…",
    "BUILDING": "building…",
    "ERROR": "error",
    "PAUSED": "paused",
}


def _text(win, x, y, s, level, maxw=None):
    if maxw is not None:
        s = s[:maxw]
    for k, ch in enumerate(s):
        win.put(x + k, y, ch, level if ch != " " else 0)


def _hairline(win, y, x0, x1, level=1):
    for x in range(x0, x1):
        win.put(x, y, "─", level)


def draw_header(win, cols, persona, connected, clock=None, phase=None):
    left = "MOONLIGHT"
    _text(win, 1, 0, left, 4)
    clock = clock or time.strftime("%H:%M:%S")
    parts = [persona, "online" if connected else "offline"]
    if phase:
        parts.append(phase)
    parts.append(clock)
    right = " · ".join(parts)
    _text(win, max(0, cols - len(right) - 1), 0, right, 2 if connected else 1)
    if cols >= 60:
        _hairline(win, 1, 1, cols - 1, 1)


def draw_status(win, cols, row, state, last_transcript=""):
    """One word for the state, centered. The only loud thing besides the moon."""
    word = STATE_WORD.get(state, "")
    if word:
        lvl = 5 if state == "ERROR" else 4
        _text(win, (cols - len(word)) // 2, row, word, lvl)
    elif last_transcript:
        # idle: echo the last thing heard, very dim, centered, truncated
        frag = last_transcript[: min(46, cols - 4)]
        if frag:
            _text(win, (cols - len(frag)) // 2, row, f"“{frag}”", 1)


def draw_footer(win, cols, row, wakes, turns, last_ms, hint_mode=False):
    if cols >= 52:
        _hairline(win, row - 1, 1, cols - 1, 1)
    left = f"wake {wakes} · turns {turns}"
    if last_ms:
        left += f" · last {last_ms/1000:.1f}s"
    _text(win, 1, row, left, 1)
    right = "q quit · / cmd · f freeze · t talk · m metrics" if hint_mode else "q · / · f · t · m"
    _text(win, max(0, cols - len(right) - 1), row, right, 1)


def draw_command(win, cols, row, buf, active):
    """The single input line — appears only when summoned with /."""
    if active:
        _text(win, 1, row, "/ " + buf + "█", 2)
    else:
        _text(win, 1, row, "/", 1)


def draw_toast(win, cols, row, msg):
    """Transient centered message above the footer."""
    msg = msg[: cols - 4]
    _text(win, (cols - len(msg)) // 2, row, msg, 3)


def draw_transcript(win, cols, top, height, you, ai):
    """Minimal transcript overlay: the last exchange, no box, dim labels.

    Rendered over the moon's region when toggled with `t`.
    """
    if height < 2:
        return
    w = min(cols - 6, 72)
    x = (cols - w) // 2
    row = top
    if you:
        _text(win, x, row, "you", 1, 4)
        _text(win, x + 5, row, you[: w - 5], 2)
        row += 1
    if ai and row < top + height:
        _text(win, x, row, "moon", 4, 5)
        # wrap across the remaining rows
        words = ai.split()
        line = ""
        for wd in words:
            if len(line) + len(wd) + 1 > w - 6:
                if row < top + height:
                    _text(win, x + 6, row, line, 2)
                    row += 1
                line = wd
            else:
                line = (line + " " + wd).strip()
        if line and row < top + height:
            _text(win, x + 6, row, line, 2)
    if not you and not ai:
        _text(win, x, top, "nothing said yet", 1)
