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
        return self.engine.draw(t, state)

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
            while True:
                # exit keys
                r, _, _ = select.select([fd], [], [], 0)
                if r:
                    ch = os.read(fd, 1)
                    if ch in (b"q", b"Q", b"\x03", b"\x1b"):
                        break
                cols, rows = shutil.get_terminal_size((80, 24))
                rows -= 2  # status line + margin
                state = self.bus.poll()
                t = time.time() - t0
                lines = self.frame(cols, rows, t, state)
                out = ["\x1b[H"]
                out.extend(lines[:rows])
                status = (f" {state.stage:<9} {self.persona.name}  "
                          f"mode={state.mode}  rms={state.rms:.3f}  "
                          f"renderer={self.renderer}   [q]uit")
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
