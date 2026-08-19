"""Visual Core — capability detection + fullscreen realtime app.

Launch: `starlight core` (or python -m engines.visual.core)

Progressive renderer (spec Part B): Kitty/Sixel → Braille → half-block → ASCII.
Detects terminal capability and picks the best canvas automatically.
"""

import os
import sys
import time

from .bus import BusAdapter
from .canvas import BrailleCanvas, HalfBlockCanvas
from . import hud
from .personas import get as get_persona
from .scenes import SceneEngine


def detect_renderer():
    """Pick best renderer for this terminal.

    Order: kitty graphics → sixel → braille (unicode) → half-block (ascii).
    Kitty/sixel image output is a future phase; today the engine renders
    braille (unicode terminals) or half-block (STARLIGHT_TUI_ASCII=1).
    """
    term = os.environ.get("TERM", "")
    if os.environ.get("STARLIGHT_TUI_ASCII") == "1":
        return "halfblock"
    if "kitty" in term:
        return "kitty"      # reserved — falls through to braille drawing
    if os.environ.get("TERM_PROGRAM") == "WezTerm":
        return "kitty"
    return "braille"


class VisualCore:
    """Fullscreen realtime visual engine."""

    def __init__(self, persona_name="moonlight"):
        self.bus = BusAdapter()
        self.persona = get_persona(persona_name)
        self.renderer = detect_renderer()
        self.canvas = None
        self.engine = None
        self._size = (0, 0)
        self.scene_override = None   # None = follow pipeline state
        self.show_hud = True

    def _fit(self, cols, rows):
        if self._size != (cols, rows):
            if self.renderer in ("braille", "kitty"):
                self.canvas = BrailleCanvas(cols, rows)
            else:
                self.canvas = HalfBlockCanvas(cols, rows)
            self.engine = SceneEngine(self.canvas, self.persona)
            self._size = (cols, rows)

    def frame(self, cols, rows, t, state):
        """Render one frame → list of row strings."""
        self._fit(cols, rows)
        if self.scene_override:
            state.stage = self.scene_override
        lines = self.engine.draw(t, state)
        if self.show_hud:
            hud.draw(self.canvas, t, state, self.persona)
            lines = self.canvas.render()
        return lines

    def run(self, fps=15):
        """Fullscreen loop with raw-mode exit on q/Ctrl+C."""
        import shutil
        import termios
        import tty

        sys.stdout.write("\x1b[2J\x1b[?25l")  # clear, hide cursor
        sys.stdout.flush()
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        t0 = time.time()
        try:
            tty.setcbreak(fd)
            import select
            scene_keys = {"1": "IDLE", "2": "LISTENING", "3": "THINKING",
                          "4": "SPEAKING", "5": "ERROR", "w": "WORLD",
                          "W": "WORLD", "b": "BOOT", "B": "BOOT",
                          "t": "TOOL", "T": "TOOL"}
            emo_keys = {"c": "calm", "y": "happy", "x": "excited",
                        "f": "focused", "s": "sad", "a": "alert"}
            while True:
                # keys: q quit · 1-5/w/b scene · 0 auto · h HUD · e unpins
                # emotion · c/y/x/f/s/a pin emotion
                r, _, _ = select.select([fd], [], [], 0)
                if r:
                    ch = os.read(fd, 1)
                    if ch in (b"q", b"Q", b"\x03"):
                        break
                    key = ch.decode("utf-8", "ignore")
                    if key in scene_keys:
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
                t = time.time() - t0
                lines = self.frame(cols, rows, t, state)
                # HUD text labels (geometry drawn in hud.py)
                emo_name = self.engine.emotion.current if self.engine else "calm"
                if self.show_hud and lines:
                    mood_tag = f" · {state.mood}" if state.mood != "calm" else ""
                    lbl = f" {state.stage} · {self.persona.name}{mood_tag} · {emo_name}"
                    lines[0] = (lbl + lines[0][len(lbl):]) if len(lines[0]) > len(lbl) else lines[0]
                    g = f"GPU {state.gpu_util:.0f}%  VRAM {state.vram_pct:.0f}%  RAM {state.ram_pct:.0f}%"
                    if len(lines[0]) > len(g) + 1:
                        lines[0] = lines[0][:cols - len(g)] + g[:cols - (cols - len(g))]
                out = ["\x1b[H"]
                out.extend(lines[:rows])
                auto = "AUTO" if not self.scene_override else self.scene_override
                emo_tag = emo_name if (self.engine and not self.engine.emotion.auto) else "auto"
                status = (f" {auto:<9} emo={emo_tag:<7} mode={state.mode}  "
                          f"rms={state.rms:.3f}  {self.renderer}   "
                          f"[1-5/w/b/t]scene [0]auto [c y x f s a]emo [e]auto-emo [h]hud [q]uit")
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
