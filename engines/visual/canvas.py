"""Dot-addressable terminal canvases.

BrailleCanvas: each character cell = 2×4 unicode braille dots → drawing
resolution of (cols*2) × (rows*4) pixels. The workhorse of the Visual Core.

HalfBlockCanvas: each cell = 1×2 pixels via ▀/▄/█ — ASCII-safe fallback
with half the vertical resolution.
"""

# Braille dot bit layout within one cell (2 wide × 4 tall):
#   (0,0)=0x01 (1,0)=0x08
#   (0,1)=0x02 (1,1)=0x10
#   (0,2)=0x04 (1,2)=0x20
#   (0,3)=0x40 (1,3)=0x80
_BRAILLE_BITS = (
    (0x01, 0x08),
    (0x02, 0x10),
    (0x04, 0x20),
    (0x40, 0x80),
)
_BRAILLE_BASE = 0x2800


class BrailleCanvas:
    """2×4 dot-per-cell canvas rendered as unicode braille characters."""

    def __init__(self, cols, rows):
        self.cols = max(1, cols)
        self.rows = max(1, rows)
        self.w = self.cols * 2
        self.h = self.rows * 4
        self.clear()

    def clear(self):
        self.grid = [[0] * self.cols for _ in range(self.rows)]

    def set_dot(self, x, y):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            cx, cy = x // 2, y // 4
            self.grid[cy][cx] |= _BRAILLE_BITS[y % 4][x % 2]

    def clear_dot(self, x, y):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            cx, cy = x // 2, y // 4
            self.grid[cy][cx] &= ~_BRAILLE_BITS[y % 4][x % 2]

    def clear_rect(self, x0, y0, x1, y1):
        """Erase all dots in a rectangle (dot coords, inclusive)."""
        for y in range(int(y0), int(y1) + 1):
            for x in range(int(x0), int(x1) + 1):
                self.clear_dot(x, y)

    def line(self, x0, y0, x1, y1):
        """Bresenham line in dot coordinates."""
        x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
        dx = abs(x1 - x0)
        dy = -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        steps = 0
        while steps < (self.w + self.h) * 2:  # safety bound
            self.set_dot(x0, y0)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy
            steps += 1

    def render(self):
        """Return list of row strings (braille characters)."""
        return ["".join(chr(_BRAILLE_BASE | cell) for cell in row)
                for row in self.grid]


class HalfBlockCanvas:
    """1×2 pixel-per-cell canvas using upper-half blocks (ASCII-safe path)."""

    def __init__(self, cols, rows):
        self.cols = max(1, cols)
        self.rows = max(1, rows)
        self.w = self.cols
        self.h = self.rows * 2
        self.clear()

    def clear(self):
        # each cell: 0=empty 1=top 2=bottom 3=full
        self.grid = [[0] * self.cols for _ in range(self.rows)]

    def set_dot(self, x, y):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            cy, half = y // 2, y % 2
            self.grid[cy][x] |= (1 if half == 0 else 2)

    def clear_dot(self, x, y):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            cy, half = y // 2, y % 2
            self.grid[cy][x] &= ~(1 if half == 0 else 2)

    def clear_rect(self, x0, y0, x1, y1):
        for y in range(int(y0), int(y1) + 1):
            for x in range(int(x0), int(x1) + 1):
                self.clear_dot(x, y)

    def line(self, x0, y0, x1, y1):
        x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
        dx = abs(x1 - x0)
        dy = -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        steps = 0
        while steps < (self.w + self.h) * 2:
            self.set_dot(x0, y0)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy
            steps += 1

    _CHARS = (" ", "▀", "▄", "█")

    def render(self):
        return ["".join(self._CHARS[cell] for cell in row) for row in self.grid]
