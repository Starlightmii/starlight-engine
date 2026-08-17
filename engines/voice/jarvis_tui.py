#!/usr/bin/env python3
"""STARLIGHT Jarvis Core — terminal-native visualizer (no browser).

Renders a circular particle reactor in braille dots (2x4 px per cell) inside a
terminal window, driven live by the voice pipeline at 127.0.0.1:8760
(/debug/wake, /events, /last_result, /tts/playing).

Modes: [1] Jarvis (cyan)  [2] Ultron (ember)  [3] Wave (green)   [Q]uit
Run:  python3 jarvis_tui.py   (best in foot, ~110x42)
"""
import curses
import json
import math
import random
import threading
import time
import urllib.request

BASE = "http://127.0.0.1:8760"
FPS = 30

# ── shared live state ────────────────────────────────────
STATE = {
    "rms": 0.0, "peak": 0.0, "wake": 0.0, "wake_name": "",
    "status": "idle", "persona": "", "transcript": "", "response": "",
    "caption_until": 0.0, "cap_who": "", "cap_you": "", "cap_ai": "",
}
LOCK = threading.Lock()


def _get(path, timeout=2):
    try:
        with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def poller():
    last_complete_ts = None
    while True:
        wake = _get("/debug/wake")
        ev = _get("/events")
        res = _get("/last_result")
        playing = _get("/tts/playing")
        with LOCK:
            if wake:
                c = wake.get("capture", {}) or {}
                w = wake.get("wake", {}) or {}
                STATE["rms"] = c.get("rms", 0.0) or 0.0
                STATE["peak"] = c.get("peak", 0.0) or 0.0
                ls = w.get("last_scores", {}) or {}
                best, name = 0.0, ""
                for k, v in ls.items():
                    if isinstance(v, (int, float)) and v > best:
                        best, name = v, k
                STATE["wake"], STATE["wake_name"] = best, name
                vad = wake.get("vad", {}) or {}
                if playing and playing.get("tts_playing"):
                    STATE["status"] = "speaking"
                elif wake.get("post_wake"):
                    STATE["status"] = "thinking"
                elif vad.get("is_speaking") or STATE["rms"] > 0.02:
                    STATE["status"] = "listening"
                else:
                    STATE["status"] = "idle"
            if res:
                if res.get("persona"):
                    STATE["persona"] = res["persona"]
                if res.get("transcript"):
                    STATE["transcript"] = res["transcript"]
                if res.get("response"):
                    STATE["response"] = res["response"]
            if ev:
                for e in reversed(ev.get("events", [])):
                    if e.get("event") == "VoiceLoopComplete":
                        ts = e.get("ts") or e.get("t")
                        if ts != last_complete_ts:
                            last_complete_ts = ts
                            d = e.get("data", {}) or {}
                            STATE["cap_who"] = d.get("persona", "") or STATE["persona"]
                            STATE["cap_you"] = d.get("transcript", "")
                            STATE["cap_ai"] = d.get("response", "")
                            STATE["caption_until"] = time.time() + 7
                        break
        time.sleep(0.4)


# ── braille rendering ────────────────────────────────────
# dot bit for pixel offset (x in 0..1, y in 0..3)
DOT = [[0x01, 0x02, 0x04, 0x40],
       [0x08, 0x10, 0x20, 0x80]]

# modes: name -> (core_color, ring_color, particle_color, hud_color) as 256-palette idx
MODES = {
    "jarvis": (231, 51, 117, 31),
    "ultron": (231, 208, 214, 130),
    "wave":   (231, 84, 121, 29),
}
MODE_ORDER = ["jarvis", "ultron", "wave"]


class Particle:
    __slots__ = ("a", "r", "sp", "sz", "ph", "orb")

    def __init__(self):
        self.a = random.random() * math.tau
        self.r = 0.62 + random.random() * 0.5
        self.sp = (random.random() * 0.4 + 0.15) * (1 if random.random() < 0.5 else -1)
        self.sz = 1 if random.random() < 0.6 else 2
        self.ph = random.random() * math.tau
        self.orb = random.random() * 0.12


def run(stdscr):
    curses.curs_set(0)
    stdscr.nodelay(True)
    curses.use_default_colors()
    # pairs: 1-3 jarvis, 4-6 ultron, 7-9 wave, 10 hud dim, 11 caption, 12 title
    for i, mode in enumerate(MODE_ORDER):
        core, ring, part, hud = MODES[mode]
        curses.init_pair(1 + i * 3, core, -1)
        curses.init_pair(2 + i * 3, ring, -1)
        curses.init_pair(3 + i * 3, part, -1)
    curses.init_pair(10, 24, -1)
    curses.init_pair(11, 195, -1)
    curses.init_pair(12, 117, -1)

    threading.Thread(target=poller, daemon=True).start()

    parts = [Particle() for _ in range(90)]
    mode_idx = 0
    energy = 0.12
    t = 0.0
    dt = 1.0 / FPS

    def attr_for(color_id, bright):
        pair = mode_idx * 3 + (1 if color_id == 0 else 2 if color_id == 1 else 3)
        a = curses.color_pair(pair)
        if bright:
            a |= curses.A_BOLD
        return a

    while True:
        # ── input ──
        try:
            ch = stdscr.getch()
        except Exception:
            ch = -1
        if ch in (ord("q"), ord("Q")):
            break
        elif ch == ord("1"):
            mode_idx = 0
        elif ch == ord("2"):
            mode_idx = 1
        elif ch == ord("3"):
            mode_idx = 2

        rows, cols = stdscr.getmaxyx()
        if rows < 14 or cols < 40:
            stdscr.erase()
            stdscr.addstr(0, 0, "terminal too small — need ~110x42")
            stdscr.refresh()
            time.sleep(0.2)
            continue

        with LOCK:
            rms, peak = STATE["rms"], STATE["peak"]
            wake, wake_name = STATE["wake"], STATE["wake_name"]
            status, persona = STATE["status"], STATE["persona"]
            cap_show = time.time() < STATE["caption_until"]
            cap_who, cap_you, cap_ai = STATE["cap_who"], STATE["cap_you"], STATE["cap_ai"]

        # ── energy drive ──
        target = 0.12
        if status == "listening":
            target = 0.35 + rms * 6
        elif status == "thinking":
            target = 0.55
        elif status == "speaking":
            target = 0.8
        target = min(target + wake * 0.5, 1.0)
        energy += (target - energy) * 0.08
        t += dt

        # ── geometry (pixel space; braille cell = 2x4 px) ──
        hud_top, hud_bot = 4, 5  # rows reserved
        grid_rows = rows - hud_top - hud_bot
        W = cols * 2
        H = grid_rows * 4
        oy = hud_top * 4  # pixel y offset of grid top
        cx = W / 2.0
        cy = oy + H / 2.0
        R = min(W, H) * 0.30

        I = [[0.0] * W for _ in range(H)]      # intensity
        C = [[2] * W for _ in range(H)]        # color id

        def plot(px, py, inten, cid):
            x, y = int(px), int(py)
            if 0 <= x < W and 0 <= y < H and inten > I[y][x]:
                I[y][x] = inten
                C[y][x] = cid

        # waveform ring (underlay)
        amp = min(rms * W * 0.5, R * 0.4) + peak * R * 0.25
        pts = 200
        for i in range(pts):
            a = i / pts * math.tau
            rr = R * 0.95 + amp * math.sin(a * 9 + t * 6) + math.sin(a * 3 - t * 3) * 3 * energy
            plot(cx + math.cos(a) * rr, cy + math.sin(a) * rr, 0.35 + energy * 0.3, 1)

        # rotating segmented rings
        for k in range(3):
            rr = R * (0.72 + 0.16 * k)
            rot = t * (0.3 + 0.22 * k) * (-1 if k % 2 else 1)
            seg = 10 + 4 * k
            span = math.tau / seg * 0.6
            steps = max(int(rr * span), 4)
            for s in range(seg):
                a0 = s / seg * math.tau + rot
                for j in range(steps):
                    a = a0 + span * j / steps
                    inten = 0.4 + energy * 0.45
                    plot(cx + math.cos(a) * rr, cy + math.sin(a) * rr, inten, 1)
                    plot(cx + math.cos(a) * (rr + 1), cy + math.sin(a) * (rr + 1), inten * 0.6, 1)

        # particles
        for q in parts:
            q.a += q.sp * dt * (0.4 + energy * 1.6) * 2.2
            wob = math.sin(t * 1.8 + q.ph) * q.orb
            rr = R * (q.r + wob) * (0.9 + energy * 0.35)
            px, py = cx + math.cos(q.a) * rr, cy + math.sin(q.a) * rr
            inten = 0.35 + energy * 0.55
            plot(px, py, inten, 2)
            if q.sz > 1:
                plot(px + 1, py, inten * 0.8, 2)
                plot(px, py + 1, inten * 0.8, 2)
                plot(px + 1, py + 1, inten * 0.7, 2)

        # breathing core
        breathe = 1 + math.sin(t * 2.2) * 0.04 + energy * 0.12
        r_core = R * 0.42 * breathe
        bx0, bx1 = int(cx - r_core) - 1, int(cx + r_core) + 2
        by0, by1 = int(cy - r_core) - 1, int(cy + r_core) + 2
        for y in range(max(by0, 0), min(by1, H)):
            for x in range(max(bx0, 0), min(bx1, W)):
                d = math.hypot(x - cx, y - cy)
                if d < r_core:
                    plot(x, y, (1 - d / r_core) * (0.65 + 0.35 * energy), 0)

        # ── compose frame ──
        stdscr.erase()
        for grow in range(grid_rows):
            py0 = grow * 4
            line_runs = []
            cur_text, cur_attr = [], None
            for gcol in range(cols):
                px0 = gcol * 2
                bits = 0
                best_i, best_c = 0.0, 2
                for dx in range(2):
                    for dy in range(4):
                        x, y = px0 + dx, py0 + dy
                        if x < W and y < H:
                            v = I[y][x]
                            if v > 0.22:
                                bits |= DOT[dx][dy]
                            if v > best_i:
                                best_i, best_c = v, C[y][x]
                if bits:
                    attr = attr_for(best_c, best_i > 0.7)
                else:
                    attr = None
                if attr != cur_attr:
                    if cur_text:
                        line_runs.append(("".join(cur_text), cur_attr))
                    cur_text, cur_attr = [], attr
                cur_text.append(chr(0x2800 + bits) if bits else " ")
            if cur_text:
                line_runs.append(("".join(cur_text), cur_attr))
            x = 0
            for text, attr in line_runs:
                if attr is not None:
                    try:
                        stdscr.addstr(hud_top + grow, x, text, attr)
                    except curses.error:
                        pass
                x += len(text)

        # ── HUD ──
        def put(y, x, text, attr=curses.A_NORMAL):
            text = text[: max(cols - x - 1, 0)]
            try:
                stdscr.addstr(y, x, text, attr)
            except curses.error:
                pass

        title = "S T A R L I G H T"
        put(0, max((cols - len(title)) // 2, 0), title, curses.color_pair(12) | curses.A_BOLD)
        st = status.upper()
        put(1, max((cols - len(st)) // 2, 0), st, curses.color_pair(2 + mode_idx * 3) | curses.A_BOLD)
        put(0, 2, (persona or "—").upper(), curses.color_pair(10) | curses.A_BOLD)
        put(0, cols - 12, time.strftime("%H:%M:%S"), curses.color_pair(10))
        hud = MODES[MODE_ORDER[mode_idx]]
        metrics = (f"RMS {rms:.4f}  PEAK {peak:.3f}  WAKE {wake_name or '-'} {wake:.3f}  "
                   f"MODE {MODE_ORDER[mode_idx].upper()}")
        put(rows - 3, 2, metrics, curses.color_pair(10))
        put(rows - 1, 2, "[1] JARVIS  [2] ULTRON  [3] WAVE  [Q] QUIT", curses.color_pair(10))
        if cap_show and (cap_ai or cap_you):
            line = (f"{cap_who.upper()}: {cap_ai}" if cap_ai else f"YOU: {cap_you}")
            put(rows - 5, max((cols - len(line)) // 2, 0), line[:cols - 4],
                curses.color_pair(11) | curses.A_BOLD)

        stdscr.refresh()
        time.sleep(max(dt - 0.004, 0.001))


if __name__ == "__main__":
    try:
        curses.wrapper(run)
    except KeyboardInterrupt:
        pass
