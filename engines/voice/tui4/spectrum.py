"""System output analyzer with a live spectrum and a short waterfall."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
import math

from rich.cells import cell_len
from rich.text import Text
from textual.widget import Widget

from ..ui_data import FFT_LOW, FFT_HIGH, FFT_FPS
from . import lightfield, theme


HISTORY = 3 * FFT_FPS
BANDS = 64


@dataclass(frozen=True)
class Frame:
    state: str = "starting"
    bars: tuple = ()
    peaks: tuple = ()
    history: tuple = ()


class Analyzer:
    """Use elapsed time for attack, release and peak decay, independent of UI polling."""

    def __init__(self):
        self.frame = Frame()
        self.history = deque(maxlen=HISTORY)
        self._time = self._stamp = None
        self._hold = []

    def update(self, sample, now):
        state, stamp, bins = sample
        if state != "live" or not bins:
            self.history.clear()
            self._time = self._stamp = None
            self.frame = Frame(state)
            return self.frame
        dt = 1/FFT_FPS if self._time is None else max(0., now - self._time)
        self._time = now
        if len(bins) != len(self.frame.bars):
            self.history.clear()
            self._hold = [0.] * len(bins)
            self._stamp = None
            base = peaks = (0.,) * len(bins)
        else:
            base, peaks = self.frame.bars, self.frame.peaks
        # Keep measured frames only. A slow or disconnected source cannot
        # keep painting the last frequency pattern into the history.
        if self._stamp != stamp:
            self._stamp = stamp
            self.history.append(bins)
        up, down = math.exp(-dt/.032), math.exp(-dt/.155)
        bars, caps = [], []
        for i, (level, old, peak) in enumerate(zip(bins, base, peaks)):
            # Perceptual height for quiet bands in two-row layouts. A fixed
            # curve leaves silence at zero and preserves relative ordering.
            target = math.sqrt(level)
            value = target + (old-target)*(up if target > old else down)
            if value < .002:
                value = 0.
            if value >= peak:
                peak = value
                self._hold[i] = now + .135
            elif now > self._hold[i]:
                peak = max(value, peak - 1.12*min(dt, now-self._hold[i]))
            bars.append(value)
            caps.append(peak)
        state = "live" if max(bars) or max(caps) else "quiet"
        self.frame = Frame(state, tuple(bars), tuple(caps), tuple(self.history))
        return self.frame


def scale(width):
    """Place labels on the same logarithmic axis as the mono FFT bands."""
    marks = [(FFT_LOW, "50 Hz"), (200, "200"), (1000, "1 kHz"),
             (3000, "3k"), (FFT_HIGH, "8 kHz")]
    if width < 38:
        marks = marks[::2]
    if width < 21:
        return "50–8k Hz"[:width]
    row = [" "] * width
    for freq, label in marks:
        x = math.log(freq / FFT_LOW) / math.log(FFT_HIGH / FFT_LOW)
        start = max(0, min(width-len(label), round(width*x-len(label)/2)))
        row[start:start+len(label)] = label
    return "".join(row)


def _tint(left, center, right, x):
    return theme.blend(center, left, 2*x) if x < .5 else theme.blend(right, center, 2*x-1)


@lru_cache(maxsize=32)
def _gradient(count, low, middle, high):
    return tuple(_tint(low, middle, high, i/max(1, count-1)) for i in range(count))


def _raster(width, height, frame, history, p):
    """Paint a wide, shallow RGB strip for a stable Kitty placement."""
    from PIL import Image, ImageDraw, ImageFilter
    bg = p["surface"]
    if history:
        bands = len(frame.bars)
        values = frame.history[-HISTORY:]
        pixels = bytes(round(255*sample) for row in values for sample in row)
        plane = Image.new("L", (bands, HISTORY))
        if values:
            plane.paste(Image.frombytes("L", (bands, len(values)), pixels), (0, HISTORY-len(values)))
        plane = plane.resize((width, height), Image.Resampling.BILINEAR)
        plane.putpalette(_heatmap(bg, p["lav"], p["cyan"], p["pink"], p["text"]))
        return plane.convert("RGB")

    # Fade the bases into the surface and leave a thin bright leading edge.
    # Caps hang for 135 ms on a falling signal. Never invent bars in silence.
    n = len(frame.bars)
    stride = width / n
    tones = _gradient(n, p["cyan"], p["lav"], p["pink"])
    ink = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(ink)
    bottom = height-2
    for x in range(0, width, max(1, round(stride))):
        draw.point((x, bottom), fill=p["faint"])
    highlights = []
    for i, (v, peak, tone) in enumerate(zip(frame.bars, frame.peaks, tones)):
        a, b = round(stride*(i+.14)), round(stride*(i+.86))-1
        top = bottom - round(v*(height-5))
        cap = bottom - round(peak*(height-5))
        if v > 0:
            draw.rectangle((a, top, b, bottom), fill=tone)
            highlights.append(((a, top, b, top), tone, 2))
        if cap < top-2:
            draw.line((a, cap, b, cap), fill=tone)
            highlights.append(((a, cap, b, cap), tone, 1))
    # A low-energy halo follows the measured bars. Composite the original
    # centers over it so small values and individual bands stay distinct.
    haze = ink.filter(ImageFilter.GaussianBlur(3))
    result = Image.blend(Image.new("RGB", ink.size, bg), haze, .43)
    mask = Image.linear_gradient("L").resize((1, height)).point(lambda x: 235-x*.63)
    result.paste(ink, mask=mask.resize(ink.size))
    draw = ImageDraw.Draw(result)
    for coords, tone, thickness in highlights:
        draw.line(coords, fill=tone, width=thickness)
    return result


@lru_cache(maxsize=16)
def _heatmap(bg, focus, mic, output, text):
    colors = (bg, theme.blend(focus, bg, .43), focus, mic, output, text)
    ramp = []
    for i in range(256):
        x = (i/255)**.76 * (len(colors)-1)
        k = min(int(x), len(colors)-2)
        ramp.extend(bytes.fromhex(theme.blend(colors[k+1], colors[k], x-k)[1:]))
    return ramp


def _text_plot(w, h, frame, history, p):
    """Full-color cell fallback when image placement is unavailable."""
    out = Text(no_wrap=True, overflow="crop")
    n = min(w, len(frame.bars))
    tones = _gradient(n, p["cyan"], p["lav"], p["pink"])
    lut = _heatmap(p["surface"], p["lav"], p["cyan"], p["pink"], p["text"]) if history else None
    for row in range(h):
        if row:
            out.append("\n")
        if history:
            stop = len(frame.history) - (h-1-row)*HISTORY//h
            rows = frame.history[max(0, stop-HISTORY//h):max(0, stop)]
        for col in range(n):
            a, b = col*len(frame.bars)//n, (col+1)*len(frame.bars)//n
            width = (col+1)*w//n - col*w//n
            tone = tones[col]
            if history:
                value = max((max(chunk[a:b]) for chunk in rows), default=0.)
                pos = round(value*255)*3
                tone = "#" + bytes(lut[pos:pos+3]).hex()
                glyph = "█" if value else " "
            else:
                units = round(8*h*max(frame.bars[a:b])) - (h-1-row)*8
                glyph = " ▁▂▃▄▅▆▇█"[max(0, min(8, units))]
                if units <= 0 and (h-1-row) < max(frame.peaks[a:b])*h <= (h-row):
                    glyph = "⎺"
            out.append(glyph*width, style=tone)
    return out


_MESSAGES = {"starting": "Connecting…", "missing": "CAVA missing",
             "unavailable": "Unavailable", "stopped": "Stopped",
             "stalled": "Signal lost", "quiet": "Silent", "live": "Live"}
RETRY_STATES = {"missing", "unavailable", "stalled"}


class SpectrumPanel(Widget):
    """Spectrum and waterfall share a monitor, history, and image placement."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.frame = Frame()
        self.history = self.paused = False
        self.canvas = lightfield.KittyCanvas()
        self._geometry = self._pending = self._job = None

    def on_click(self, event):
        if event.button == 1:
            event.stop()
            self.screen.query_one("#page-dash").action_spectrum_mode()

    def on_hide(self):
        self.release()

    def on_unmount(self):
        self.release()

    def release(self):
        if self._job:
            self._job.cancel()
        self._job = self._geometry = self._pending = None
        self.canvas.release(self.app)

    def _plot_geometry(self):
        w, h = self.size
        return w, max(1, h-1-int(h >= 4)), self.app.theme

    def present(self, frame, history, paused=False):
        previous = self.frame
        changed = self.history != history or self.paused != paused or previous.state != frame.state
        self.frame, self.history, self.paused = frame, history, paused
        if not changed and (frame == previous or (not history and
                (previous.bars, previous.peaks) == (frame.bars, frame.peaks))):
            return
        if not frame.bars or self._geometry != self._plot_geometry() or not self.canvas.sent:
            self.refresh()
            return
        # Only send changed pixels while the header and axes stay fixed.
        self._pending = (frame, history, theme.shell_pal(self.app))
        if self._job is None:
            self._job = asyncio.create_task(self._paint())
        if changed:
            self.refresh()

    def _encode(self, frame, history, p, geometry, update):
        w, h, _ = geometry
        img = _raster(min(1080, max(320, w*10)), h*20, frame, history, p)
        return self.canvas.upload(img, w, h, rgb=True, update=update)

    async def _paint(self):
        try:
            while self._pending:
                packet, self._pending = self._pending, None
                geometry = self._geometry
                payload = await asyncio.to_thread(self._encode, *packet, geometry, True)
                if (self.canvas.sent and self.frame.bars and self.history == packet[1]
                        and self._plot_geometry() == geometry and self.app._driver):
                    self.app._driver.write(payload)
        except (ImportError, OSError, ValueError):
            self.canvas.disabled = True
            self.release()
            self.refresh()
        finally:
            if self._job is asyncio.current_task():
                self._job = None

    def _header(self, w, p):
        status = "Paused" if self.paused else _MESSAGES[self.frame.state]
        title = "OUTPUT SPECTRUM" if w >= 55 else "OUTPUT"
        action = "Retry" if self.frame.state in RETRY_STATES else "Bars" if self.history else "History"
        switch = ("⇧V  " if w >= 37 else "") + action
        name = "OUTPUT HISTORY" if self.history and w >= 55 else title
        if w < 30:
            switch = ""
        t = Text(no_wrap=True, overflow="ellipsis")
        t.append("▥  " + name + "  ", style="bold "+p["cyan"])
        t.append(status, style=p["mint" if status == "Live" else "muted"])
        if self.history and self.frame.bars and w >= 55:
            t.append("  ·  Newest ↓", style=p["muted"])
        if t.cell_len + cell_len(switch) + 1 <= w:
            t.append(" "*(w-t.cell_len-cell_len(switch)))
            t.append(switch, style=p["lav"])
        t.truncate(w, overflow="ellipsis")
        return t

    def render(self):
        w, h, _ = geometry = self._plot_geometry()
        p = theme.shell_pal(self.app)
        out = self._header(max(1, w), p)
        if w < 1 or self.size.height < 2:
            return out
        out.append("\n")
        if not self.frame.bars:
            if self.canvas.sent:
                self.release()
            hint = ("Install cava to use the spectrum" if self.frame.state == "missing"
                    else "Waiting for system audio…" if self.frame.state == "starting"
                    else "Check output · Click to retry")
            out.append(hint[:w], style=p["muted"])
            return out
        if self.canvas.available(self.app):
            try:
                if geometry != self._geometry:
                    if self._job:
                        self._job.cancel()
                        self._job = self._pending = None
                    same_size = self._geometry and geometry[:2] == self._geometry[:2]
                    data = self._encode(self.frame, self.history, p, geometry, same_size)
                    self.app._driver.write(data)
                    self.canvas.sent = True
                    self._geometry = geometry
                for i, line in enumerate(lightfield._place(w, h, self.canvas.image_id, p["surface"])):
                    if i:
                        out.append("\n")
                    for segment in line:
                        out.append(segment.text, style=segment.style)
            except (ImportError, ValueError, OSError):
                self.canvas.disabled = True
                self.release()
        if not self.canvas.sent:
            out.append_text(_text_plot(w, h, self.frame, self.history, p))
        if self.size.height >= 4:
            out.append("\n" + scale(w), style=p["muted"])
        return out
