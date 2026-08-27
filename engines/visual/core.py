"""Visual Core — capability detection + fullscreen realtime app.

Launch: `starlight core` (or python -m engines.visual.core)

Progressive renderer (spec Part B): Kitty/Sixel → Braille → half-block → ASCII.
Detects terminal capability and picks the best canvas automatically.
"""

import os
import select
import sys
import time

from .bus import BusAdapter
from .canvas import BrailleCanvas, HalfBlockCanvas
from .events import EventAdapter
from . import hud
from .personas import get as get_persona, PERSONAS
from .pixel import KittyCanvas, SixelCanvas
from .scenes import SceneEngine

# §new Ctrl+P switcher — personas + visualizer renderers, live-applied
RENDERERS = ("auto", "kitty", "sixel", "braille", "halfblock")

_CFG = os.path.expanduser("~/.config/starlight/visual_core.json")


def _load_viz_prefs():
    """§new Persisted persona/visualizer from the last session."""
    try:
        import json
        with open(_CFG) as f:
            d = json.load(f)
        return d.get("persona"), d.get("renderer")
    except Exception:
        return None, None


def _save_viz_prefs(persona, renderer):
    try:
        import json
        os.makedirs(os.path.dirname(_CFG), exist_ok=True)
        with open(_CFG, "w") as f:
            json.dump({"persona": persona, "renderer": renderer}, f)
    except Exception:
        pass


def _probe(timeout=0.5):
    """Query terminal capabilities via escape queries on the real TTY.

    Sends DA1 (ESC[c) + window/cell pixel-size reports (CSI 14t / 16t) and
    collects responses. Returns (sixel: bool, win_px: (h,w)|None,
    cell_px: (h,w)|None).
    """
    sixel = False
    win_px = None
    cell_px = None
    try:
        fd_in = sys.stdin.fileno()
        fd_out = sys.stdout.fileno()
        import termios
        import tty
        old = termios.tcgetattr(fd_in)
        try:
            tty.setcbreak(fd_in)
            # drain pending input
            while select.select([fd_in], [], [], 0)[0]:
                os.read(fd_in, 4096)
            os.write(fd_out, b"\x1b[c\x1b[14t\x1b[16t")
            buf = b""
            deadline = time.time() + timeout
            while time.time() < deadline:
                r, _, _ = select.select([fd_in], [], [], 0.05)
                if r:
                    buf += os.read(fd_in, 4096)
                # done when we have DA1 + both size reports
                if buf.count(b"c") >= 1 and buf.count(b"t") >= 2:
                    break
            text = buf.decode("utf-8", "ignore")
            # DA1: ESC[?62;4;...c → ';4' means sixel
            import re
            m = re.search(r"\x1b\[\?([0-9;]*)c", text)
            if m and "4" in m.group(1).split(";"):
                sixel = True
            # window pixels: ESC[4;H;Wt
            m = re.search(r"\x1b\[4;(\d+);(\d+)t", text)
            if m:
                win_px = (int(m.group(1)), int(m.group(2)))
            # cell pixels: ESC[6;H;Wt
            m = re.search(r"\x1b\[6;(\d+);(\d+)t", text)
            if m:
                cell_px = (int(m.group(1)), int(m.group(2)))
        finally:
            termios.tcsetattr(fd_in, termios.TCSADRAIN, old)
    except Exception:
        pass
    return sixel, win_px, cell_px


def detect_renderer():
    """Pick best renderer for this terminal (spec §9 progressive rendering).

    Order: manual override → kitty graphics → sixel (DA1 probe) → braille
    → half-block (ASCII-safe).
    """
    manual = os.environ.get("STARLIGHT_RENDERER", "").lower()
    if manual in ("kitty", "sixel", "braille", "halfblock"):
        return manual
    if os.environ.get("STARLIGHT_TUI_ASCII") == "1":
        return "halfblock"
    term = os.environ.get("TERM", "")
    if "kitty" in term or os.environ.get("TERM_PROGRAM") == "WezTerm":
        return "kitty"
    if sys.stdin.isatty() and sys.stdout.isatty():
        sixel, _, _ = _probe()
        if sixel:
            return "sixel"
    return "braille"


class VisualCore:
    """Fullscreen realtime visual engine."""

    def __init__(self, persona_name="moonlight"):
        self.bus = BusAdapter()
        # §new restore last-session persona/visualizer (CLI arg wins)
        _p, _r = _load_viz_prefs()
        self.persona = get_persona(persona_name if persona_name != "moonlight"
                                   else (_p or persona_name))
        self.events = EventAdapter()
        self.renderer = detect_renderer()
        self.canvas = None
        self.engine = None
        self._size = (0, 0)
        self.scene_override = None   # None = follow pipeline state
        self.show_hud = True
        self.cell_px = None          # (cell_h, cell_w) in pixels, if probed
        self._last_ev_poll = 0.0
        # §new Ctrl+P switcher state
        self.palette_open = False
        self.palette_sel = 0
        self.renderer_override = None   # None = auto-detect
        if _r and _r in RENDERERS and _r != "auto":
            self.renderer_override = _r
            self.renderer = _r

    def _fit(self, cols, rows):
        if self._size != (cols, rows):
            if self.renderer == "kitty":
                sx, sy = self._dot_scale()
                self.canvas = KittyCanvas(cols, rows, self.persona.accent, sx, sy)
            elif self.renderer == "sixel":
                sx, sy = self._dot_scale()
                self.canvas = SixelCanvas(cols, rows, self.persona.accent, sx, sy)
            elif self.renderer == "braille":
                self.canvas = BrailleCanvas(cols, rows)
            else:
                self.canvas = HalfBlockCanvas(cols, rows)
            self.engine = SceneEngine(self.canvas, self.persona)
            self._size = (cols, rows)

    def _dot_scale(self):
        """Dot→pixel scale so the image fills the cell grid exactly."""
        if self.cell_px:
            ch, cw = self.cell_px
            return max(1, cw // 2), max(1, ch // 4)
        return 4, 4

    @property
    def pixel_mode(self):
        return self.renderer in ("kitty", "sixel")

    def _switch_persona(self, name):
        """§new Live persona switch — new skin + face, scene engine rebuilt."""
        self.persona = get_persona(name)
        self._size = (0, 0)          # force _fit rebuild (new canvas + engine)
        _save_viz_prefs(self.persona.name,
                        self.renderer_override or "auto")

    def _switch_renderer(self, mode):
        """§new Visualizer switch — auto/kitty/sixel/braille/halfblock."""
        if mode == "auto":
            self.renderer_override = None
            self.renderer = detect_renderer()
        else:
            self.renderer_override = mode
            self.renderer = mode
        self.cell_px = None
        if self.pixel_mode and sys.stdin.isatty():
            _, _, cell_px = _probe()
            self.cell_px = cell_px
        self._size = (0, 0)          # rebuild canvas on next frame
        _save_viz_prefs(self.persona.name,
                        self.renderer_override or "auto")

    def frame(self, cols, rows, t, state):
        """Render one frame → list of row strings (text renderers)."""
        self._fit(cols, rows)
        if self.scene_override:
            state.stage = self.scene_override
        lines = self.engine.draw(t, state)
        if self.show_hud:
            hud.draw(self.canvas, t, state, self.persona)
            lines = self.canvas.render()
        return lines

    def frame_pixel(self, cols, rows, t, state):
        """Render one frame → image escape string (kitty/sixel)."""
        self._fit(cols, rows)
        if self.scene_override:
            state.stage = self.scene_override
        self.engine.draw(t, state)
        if self.show_hud:
            hud.draw(self.canvas, t, state, self.persona)
        return self.canvas.render()

    def run(self, fps=15):
        """Fullscreen loop with raw-mode exit on q/Ctrl+C."""
        import shutil
        import termios
        import tty

        if not sys.stdin.isatty():
            print("  ✗ starlight core needs a real terminal (TTY).")
            print("    Run it directly in foot/your terminal, not piped.")
            return 1

        # probe cell pixel size for pixel renderers (before raw mode)
        if self.pixel_mode and sys.stdin.isatty():
            _, _, cell_px = _probe()
            self.cell_px = cell_px

        sys.stdout.write("\x1b[2J\x1b[?25l")  # clear, hide cursor
        sys.stdout.flush()
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        t0 = time.time()
        try:
            tty.setcbreak(fd)
            scene_keys = {"1": "IDLE", "2": "LISTENING", "3": "THINKING",
                          "4": "SPEAKING", "5": "ERROR", "w": "WORLD",
                          "W": "WORLD", "b": "BOOT", "B": "BOOT",
                          "t": "TOOL", "T": "TOOL"}
            emo_keys = {"c": "calm", "y": "happy", "x": "excited",
                        "f": "focused", "s": "sad", "a": "alert"}

            def _drain(first):
                """Read the rest of an escape sequence (20ms window)."""
                seq = first
                while True:
                    r2, _, _ = select.select([fd], [], [], 0.02)
                    if not r2:
                        return seq
                    seq += os.read(fd, 1)

            def _palette_items():
                items = [("persona", n) for n in PERSONAS]
                items += [("visualizer", r) for r in RENDERERS]
                return items

            def _apply_item(it):
                kind, name = it
                if kind == "persona":
                    self._switch_persona(name)
                    note = f"persona → {name}"
                else:
                    self._switch_renderer(name)
                    note = f"visualizer → {name}"
                sys.stdout.write(f"\x1b[{rows + 2};1H\x1b[K {note}   ")
                sys.stdout.flush()

            while True:
                # keys: q quit · 1-5/w/b/t scene · 0 auto · h HUD · e unpins
                # emotion · c/y/x/f/s/a pin emotion · p persona · v visualizer
                # Ctrl+P switcher menu
                r, _, _ = select.select([fd], [], [], 0)
                if r:
                    ch = os.read(fd, 1)
                    if ch in (b"q", b"Q", b"\x03"):
                        break

                    # ── Ctrl+P SWITCHER MODE ──────────────────────
                    if self.palette_open:
                        done = False
                        if ch == b"\x1b":
                            seq = _drain(ch)
                            if seq == b"\x1b[A":
                                self.palette_sel = max(0, self.palette_sel - 1)
                            elif seq == b"\x1b[B":
                                self.palette_sel = min(
                                    len(_palette_items()) - 1,
                                    self.palette_sel + 1)
                            else:                      # bare Esc → close
                                self.palette_open = False
                                done = True
                        elif ch in (b"\r", b"\n"):
                            items = _palette_items()
                            if items:
                                _apply_item(items[min(self.palette_sel,
                                                      len(items) - 1)])
                            self.palette_open = False
                            done = True
                        elif ch == b"\x10":
                            self.palette_open = False
                            done = True
                        elif ch in b"jk":
                            d = -1 if ch == b"k" else 1
                            n = len(_palette_items())
                            self.palette_sel = max(0, min(n - 1,
                                                          self.palette_sel + d))
                        if done:
                            sys.stdout.write("\x1b[2J\x1b[H")  # clear menu
                        # fall through: palette screen drawn below

                    # ── NORMAL KEYS ───────────────────────────────
                    elif True:
                        key = ch.decode("utf-8", "ignore")
                        if ch == b"\x10":          # Ctrl+P → switcher
                            self.palette_open = True
                            self.palette_sel = 0
                        elif key in ("p", "P"):     # quick persona cycle
                            names = list(PERSONAS)
                            cur = self.persona.name
                            nxt = names[(names.index(cur) + 1) % len(names)] \
                                if cur in names else names[0]
                            self._switch_persona(nxt)
                        elif key in ("v", "V"):     # quick visualizer cycle
                            modes = list(RENDERERS)
                            cur = self.renderer_override or "auto"
                            nxt = modes[(modes.index(cur) + 1) % len(modes)]
                            self._switch_renderer(nxt)
                        elif key in scene_keys:
                            self.scene_override = scene_keys[key]
                        elif key == "0":
                            self.scene_override = None
                        elif key in ("h", "H"):
                            self.show_hud = not self.show_hud
                        elif key == "e":
                            if self.engine:
                                self.engine.emotion.auto = True
                        elif key in emo_keys and self.engine:
                            self.engine.emotion.auto = False
                            self.engine.emotion.set(emo_keys[key])
                cols, rows = shutil.get_terminal_size((80, 24))
                rows -= 2  # status line + margin
                state = self.bus.poll()
                # event reactions (spec §19) — poll at 2 Hz, not every frame
                now = time.time()
                if now - self._last_ev_poll >= 0.5:
                    self._last_ev_poll = now
                    if self.engine:
                        for rx in self.events.poll():
                            self.engine.add_reaction(rx)
                t = time.time() - t0
                emo_name = self.engine.emotion.current if self.engine else "calm"
                auto = "AUTO" if not self.scene_override else self.scene_override
                emo_tag = emo_name if (self.engine and not self.engine.emotion.auto) else "auto"
                status = (f" {auto:<9} emo={emo_tag:<7} mode={state.mode}  "
                          f"rms={state.rms:.3f}  {self.renderer}   "
                          f"[1-5/w/b/t]scene [0]auto [c y x f s a]emo [e]auto-emo "
                          f"[p]persona [v]visualizer [Ctrl+P]menu [h]hud [q]uit")
                # §new Ctrl+P switcher overlay replaces the frame while open
                if self.palette_open:
                    items = _palette_items()
                    lines = ["", "  ❯ switch persona / visualizer",
                             "  ──────────────────────────────────"]
                    for i, (kind, name) in enumerate(items):
                        is_cur = ((kind == "persona"
                                   and name == self.persona.name)
                                  or (kind == "visualizer"
                                      and name == (self.renderer_override
                                                   or "auto")))
                        mark = " ●" if is_cur else ""
                        sel = "❯" if i == self.palette_sel else " "
                        lines.append(f" {sel} {kind:<11} {name}{mark}")
                    lines += ["", "  ↑↓/jk move · Enter apply · Esc close"]
                    sys.stdout.write("\x1b[2J\x1b[H" + "\n".join(lines)
                                     + "\x1b[J")
                    sys.stdout.flush()
                    time.sleep(1.0 / fps)
                    continue

                if self.pixel_mode:
                    # image + text overlay (labels + status line)
                    img = self.frame_pixel(cols, rows, t, state)
                    mood_tag = f" · {state.mood}" if state.mood != "calm" else ""
                    lbl = f" {state.stage} · {self.persona.name}{mood_tag} · {emo_name}"
                    g = f"GPU {state.gpu_util:.0f}%  VRAM {state.vram_pct:.0f}%  RAM {state.ram_pct:.0f}%"
                    out = [img, "\x1b[H", lbl,
                           f"\x1b[{rows + 1};1H", status[:cols]]
                    sys.stdout.write("".join(out))
                else:
                    lines = self.frame(cols, rows, t, state)
                    # HUD text labels (geometry drawn in hud.py)
                    if self.show_hud and lines:
                        mood_tag = f" · {state.mood}" if state.mood != "calm" else ""
                        lbl = f" {state.stage} · {self.persona.name}{mood_tag} · {emo_name}"
                        lines[0] = (lbl + lines[0][len(lbl):]) if len(lines[0]) > len(lbl) else lines[0]
                        g = f"GPU {state.gpu_util:.0f}%  VRAM {state.vram_pct:.0f}%  RAM {state.ram_pct:.0f}%"
                        if len(lines[0]) > len(g) + 1:
                            lines[0] = lines[0][:cols - len(g)] + g[:cols - (cols - len(g))]
                    out = ["\x1b[H"]
                    out.extend(lines[:rows])
                    out.append(status[:cols])
                    sys.stdout.write("\n".join(out) + "\x1b[J")
                sys.stdout.flush()
                time.sleep(1.0 / fps)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            sys.stdout.write("\x1b[?25h\x1b[2J\x1b[H")
            sys.stdout.flush()


def render_once(cols=80, rows=24, persona="moonlight", stage=None):
    """Headless single-frame render (for tests)."""
    core = VisualCore(persona)
    state = core.bus.poll()
    if stage:
        state.stage = stage
    t = 1.7
    return core.frame(cols, rows, t, state)


def main():
    persona = sys.argv[1] if len(sys.argv) > 1 else "moonlight"
    VisualCore(persona).run()


if __name__ == "__main__":
    main()
