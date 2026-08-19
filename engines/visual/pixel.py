"""Pixel canvases — Kitty graphics protocol + Sixel (spec §9 progressive rendering).

Same dot-addressable interface as BrailleCanvas (dot space w = cols*2,
h = rows*4, set_dot/line) so every scene + the HUD work UNCHANGED on top
of true pixel output. Each dot is scaled to an sx×sy pixel block so the
image fills the terminal's pixel area.

    KittyCanvas  → Kitty graphics protocol (kitty, WezTerm): PNG f=100
    SixelCanvas  → Sixel image protocol (foot, mlterm, xterm)

render() returns a single escape-sequence string that paints the image at
the top-left of the screen; the app overlays text labels afterwards.

Sparse design: scenes draw a few thousand dots per frame, so we store a
dot SET and expand to pixels only at encode time (never scan the full
framebuffer). ~5–10ms per frame in pure Python.
"""

import base64
import struct
import zlib


def _hex(c):
    """'#34D399' → (r, g, b)."""
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


class PixelCanvas:
    """Base sparse dot canvas at braille resolution, scaled to pixels."""

    def __init__(self, cols, rows, color="#34D399", sx=4, sy=4):
        self.cols = max(1, cols)
        self.rows = max(1, rows)
        self.w = self.cols * 2          # dot space (matches BrailleCanvas)
        self.h = self.rows * 4
        self.sx = max(1, sx)            # dot → pixel scale
        self.sy = max(1, sy)
        self.pw = self.w * self.sx      # pixel dimensions
        self.ph = self.h * self.sy
        self.color = _hex(color)
        self.dots = set()

    def clear(self):
        self.dots.clear()

    def set_dot(self, x, y, color=None):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            self.dots.add((x, y))

    def clear_dot(self, x, y, color=None):
        self.dots.discard((int(x), int(y)))

    def clear_rect(self, x0, y0, x1, y1):
        for y in range(int(y0), int(y1) + 1):
            for x in range(int(x0), int(x1) + 1):
                self.dots.discard((x, y))

    def line(self, x0, y0, x1, y1):
        """Bresenham line in dot coordinates."""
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

    def pixel_blocks(self):
        """Expand dots → pixel coords. Yields (px, py) for each lit pixel."""
        sx, sy = self.sx, self.sy
        for (x, y) in self.dots:
            bx, by = x * sx, y * sy
            for j in range(sy):
                for i in range(sx):
                    yield bx + i, by + j

    # subclasses implement render()


# ── PNG encoder (stdlib only, for the Kitty path) ────────────────────

def _png_chunk(tag, data):
    c = struct.pack(">I", len(data)) + tag + data
    c += struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return c


def _encode_png(w, h, rgb_buf):
    """RGB byte buffer → PNG bytes (no external deps)."""
    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)  # filter: none
        raw.extend(rgb_buf[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + _png_chunk(b"IEND", b""))


class KittyCanvas(PixelCanvas):
    """Kitty graphics protocol: PNG → base64 → chunked APC escapes."""

    def render(self):
        if not self.dots:
            return ""
        pw, ph = self.pw, self.ph
        buf = bytearray(pw * ph * 3)
        rgb = self.color
        for px, py in self.pixel_blocks():
            o = (py * pw + px) * 3
            buf[o] = rgb[0]
            buf[o + 1] = rgb[1]
            buf[o + 2] = rgb[2]
        png = _encode_png(pw, ph, buf)
        b64 = base64.b64encode(png).decode("ascii")
        out = ["\x1b[H"]
        chunk = 4096
        for i in range(0, len(b64), chunk):
            more = 1 if i + chunk < len(b64) else 0
            if i == 0:
                out.append(f"\x1b_Gf=100,a=T,t=d,c={pw},r={ph},m={more};{b64[i:i+chunk]}\x1b\\")
            else:
                out.append(f"\x1b_Gm={more};{b64[i:i+chunk]}\x1b\\")
        return "".join(out)


class SixelCanvas(PixelCanvas):
    """Sixel image protocol (foot, mlterm, xterm)."""

    def render(self):
        if not self.dots:
            return ""
        pw, ph = self.pw, self.ph
        r0, g0, b0 = self.color
        # quantize to 16 levels (single persona color → 1 register usually)
        key = (r0 >> 4, g0 >> 4, b0 >> 4)
        # group pixel columns by sixel band: band → {x: bitmask}
        bands = {}
        for px, py in self.pixel_blocks():
            band = py // 6
            bit = 1 << (py % 6)
            bmap = bands.setdefault(band, {})
            bmap[px] = bmap.get(px, 0) | bit
        # header: DCS q ; raster "Pan;Pad;Ph;Pv
        out = [f"\x1b[H\x1bPq\"1;1;{pw};{ph}"]
        out.append(f"#0;2;{r0 * 100 // 255};{g0 * 100 // 255};{b0 * 100 // 255}")
        for band in sorted(bands):
            bmap = bands[band]
            xs = sorted(bmap)
            # contiguous sweep with RLE (gaps emit '?' so positions hold)
            seq = []
            prev = None
            run = 0
            for x in range(xs[0], xs[-1] + 1):
                v = bmap.get(x, 0)
                if v == prev:
                    run += 1
                else:
                    if prev is not None:
                        seq.append((prev, run))
                    prev, run = v, 1
            if prev is not None:
                seq.append((prev, run))
            out.append("#0")
            for v, run in seq:
                ch = chr(63 + v)
                out.append(f"!{run}{ch}" if run > 1 else ch)
            out.append("$")
            out.append("-")
        out.append("\x1b\\")
        return "".join(out)
