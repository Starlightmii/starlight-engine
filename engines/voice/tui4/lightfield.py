"""Voice visualizers for native Kitty graphics and character-cell terminals."""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from io import BytesIO
from math import cos, sin, pi, tau
import os
import secrets
import time
import zlib

from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.strip import Strip

from .theme import blend

NAMES = {"prism": "Prism", "live": "Rings", "classic": "Classic", "sphere": "Sphere"}
MODES = tuple(NAMES)
PRISM_FPS = 30
STOPPED = ("idle", "error", "offline")
COLORS = {"idle": "muted", "offline": "muted", "wake": "amber", "error": "rose",
          "thinking": "lav", "speaking": "pink", "listening": "cyan"}


@dataclass(frozen=True)
class Reading:
    phase: str = ""
    metric: str = ""
    mic: str = ""
    agent: str = ""
    detail: str = ""
    levels: tuple[float, ...] = ()
    hearing: bool = False
    task_phase: str = ""


def posture(state, signal):
    """Use the task event, independent of the caption text and provider."""
    if state == "listening":
        return "hear" if signal.hearing else "listen"
    if state == "thinking":
        if signal.task_phase == "tool":
            return "tool"
        return "read" if signal.phase == "Transcribing" else "work"
    return {"speaking": "reply", "wake": "wait"}.get(state, state)


class Motion:
    """Blend live shapes on one clock, including when interrupted mid-morph."""
    def __init__(self):
        self.target = None
        self.weights = self.source = ()
        self.started = 0.

    def sample(self, mode, now, paused=False):
        if paused or not self.weights or mode in STOPPED or self.target in STOPPED:
            self.source = ()
        elif mode != self.target:
            self.source, self.started = self.weights, now
        self.target = mode
        self.weights = ((mode, 1.),)
        if self.source:
            fraction = max(0., (now - self.started) / .24)
            if fraction >= 1.:
                self.source = ()
            else:
                amount = fraction*fraction*(3 - 2*fraction)
                parts = {key: value*(1-amount) for key, value in self.source}
                parts[mode] = parts.get(mode, 0.) + amount
                # Bound shader work even if the task switches every frame.
                largest = sorted(parts.items(), key=lambda pair: -pair[1])[:3]
                total = sum(value for _, value in largest if value > .001)
                self.weights = tuple((key, value/total) for key, value in largest if value > .001)
        return self.weights


def _xy(a, r):
    return r * cos(a), r * sin(a)


def _arc(r, start=0., length=tau):
    n = max(3, int(35 * abs(length)))
    return [_xy(start + length*i/n, r) for i in range(n+1)]


def paths(p, t, state, signal, energy, rose=False):
    """The outer trace is a short history of input levels. Playback has no
    output RMS in /stats, so it uses expanding time markers instead."""
    ink = p[COLORS.get(state, "muted")]
    edge = p["pink"] if rose else p["lav"]
    if state == "thinking" and signal.task_phase == "tool":
        ink = p["mint"]
    elif state == "thinking":
        edge = p["cyan"]
    if state == "speaking":
        edge = p["lav"]
    bg = p["surface"]
    dim = blend(ink, bg, .30)
    if state in ("offline", "idle", "error"):
        for j in range(24):
            if state == "error" and j % 6 < 2:
                continue
            yield _arc(.79, j*tau/24, .14), ink, .012
        return

    # Calibration marks remain fixed. No pretend sound during silence.
    for i in range(72):
        a = i*tau/72
        major = i % 6 == 0
        yield [_xy(a, .954 if major else .977), _xy(a, .99)], (
            blend(ink, bg, .7) if major else dim), .007
    yield _arc(.903), dim, .005
    yield _arc(.645), dim, .005

    if state == "thinking" and signal.task_phase == "tool":
        for k in range(4):
            a = k*tau/4 + t*1.8
            yield _arc(.795, a-.86, .86), ink, .021
            yield _arc(.70, -a, .48), edge, .014
            yield [_xy(a, .795)], p["text"], .043
    elif state == "thinking":
        for k in range(3):
            a = k*tau/3 + t*1.8
            for j in range(12):
                yield (_arc(.795, a-1.55+j*.13, .135),
                       blend(ink, bg, .22+.07*j), .012+.001*j)
            yield [_xy(a, .795)], p["text"], .043
            yield _arc(.686, -a*.7 + k*tau/3, .51), edge, .01
    elif state in ("speaking", "wake"):
        for k in range(3):
            f = (t*.69 + k/3) % 1.
            yield _arc(.65 + .29*f), blend(ink, bg, .14+.86*sin(pi*f)), .014
        for k in range(2):
            yield _arc(.80, k*pi-t*.45, 1.35), ink, .015
    else:
        # Three fine filaments. Mic RMS changes their separation and
        # curvature. Only a positive speech gate brightens the outer sweep.
        amp = min(1., max(0., energy))
        if signal.hearing:
            amp = max(.12, amp)
        for k in (2, 1, 0):
            wave = []
            for i in range(241):
                a = tau*i/240
                v = (.032 + amp*.084)*sin(3*a+t*1.55+k*1.57)
                v += amp*.034*cos(7*a-t*2.2+k*2)
                wave.append(_xy(a, .777 + k*.017 + v))
            yield wave, (ink, blend(edge, ink, .75), blend(ink, bg, .42))[k], (.013, .009, .007)[k]
        if amp > .01:
            yield _arc(.902, -pi*.5-amp*pi, tau*amp), ink, .017
        # The history is ordered oldest to newest. Each mark is one
        # actual /stats sample, never duplicated by the animation clock.
        for i, value in enumerate(reversed(signal.levels[-24:])):
            if value < .01:
                continue
            a = .34 + i*(pi-.68)/23
            yield [_xy(a, .943), _xy(a, .943-.20*value)], blend(ink, bg, 1-i*.026), .009
        if signal.hearing:
            yield _arc(.66, -t*2.4, 1.85), p["text"], .012


def ring_strokes(p, t, state, signal, energy, rose, weights):
    if not weights or state in STOPPED:
        return list(paths(p, t, state, signal, energy, rose))
    strokes = []
    for mode, weight in reversed(weights):
        shape = {"work": "thinking", "tool": "thinking", "read": "thinking",
                 "reply": "speaking", "wait": "wake"}.get(mode, "listening")
        reading = Reading(levels=signal.levels, hearing=mode == "hear",
                          task_phase="tool" if mode == "tool" else "")
        for line, ink, width in paths(p, t, shape, reading, energy, rose):
            if weight < 1.:
                ink = blend(ink, p["surface"], weight)
            strokes.append((line, ink, width))
    return strokes


# Row/column marks defined by Kitty's Unicode placeholder protocol.
# Explicit column offsets keep the text cutout and overlapping dialogs safe.
_MARKS = tuple(chr(int(code, 16)) for code in """
0305 030D 030E 0310 0312 033D 033E 033F 0346 034A 034B 034C 0350 0351 0352 0357
035B 0363 0364 0365 0366 0367 0368 0369 036A 036B 036C 036D 036E 036F 0483 0484
0485 0486 0487 0592 0593 0594 0595 0597 0598 0599 059C 059D 059E 059F 05A0 05A1
05A8 05A9 05AB 05AC 05AF 05C4 0610 0611 0612 0613 0614 0615 0616 0617 0657 0658
0659 065A 065B 065D 065E 06D6 06D7 06D8 06D9 06DA 06DB 06DC 06DF 06E0 06E1 06E2
""".split())


def _cell_size():
    try:
        import fcntl
        import struct
        import termios
        rows, cols, x, y = struct.unpack("HHHH", fcntl.ioctl(1, termios.TIOCGWINSZ, bytes(8)))
        if x and y and cols and rows:
            return max(1, x/cols), max(1, y/rows)
    except (ImportError, OSError):
        pass
    return 10, 20


def layout(w, h, cell, prism):
    """Preserve circular geometry on terminals with rectangular cells."""
    cw, ch = cell
    side = min(w*cw, h*ch, len(_MARKS)*min(cw, ch))
    cols, rows = min(w, round(side/cw)), min(h, round(side/ch))
    aspect = 1.
    if prism and w >= cols*1.16:
        # Preserve space for both readouts whenever they already fit.
        limit = w-40 if w-cols >= 40 else w
        cols = min(limit, len(_MARKS), round(cols*1.55))
        aspect = max(1., cols*cw / max(1, rows*ch))
    return cols, rows, side, aspect


def raster(strokes, side, bg, aspect=1.):
    """Supersample narrow strokes and downsample in pixel space."""
    from PIL import Image, ImageDraw
    if isinstance(strokes, PrismFrame):
        from . import prism
        mode = prism.posture(strokes.state, strokes.signal)
        # Fine glints and filaments can move by less than a pixel per
        # frame. Integrate them over each output pixel on small panels.
        samples = min(256, round(side*1.5)) if side < 256 else side
        image = prism.render(samples, bg, mode, strokes.t, strokes.energy, strokes.rose,
                             strokes.spectrum, strokes.signature, strokes.weights)
        if aspect > 1.:
            image = prism.orbit(image, bg, mode, strokes.t, strokes.energy, aspect, strokes.rose,
                                strokes.spectrum, strokes.signature, strokes.weights)
        plate = "listen" if strokes.weights and mode not in STOPPED else mode
        image = prism.instrument(image, plate, strokes.rose, strokes.spectrum, strokes.signature)
        if samples != side:
            image = image.resize((int(side*aspect), side), Image.Resampling.LANCZOS)
        return image
    image = Image.new("RGB", (2*side, 2*side), bg)
    draw = ImageDraw.Draw(image)
    # Soft optical edge under the primary curves. Leave the centre and
    # the calibration ticks clear of haze.
    for line, color, weight in strokes:
        if weight >= .009 and len(line) > 20:
            xy = [((x+1)*side, (y+1)*side) for x, y in line]
            for spread, opacity in ((.073, .055), (.038, .12)):
                draw.line(xy, fill=blend(color, bg, opacity), width=max(3, round(side*spread)))
    for line, color, weight in strokes:
        xy = [((x+1)*side, (y+1)*side) for x, y in line]
        width = max(2, round(weight*side))
        if len(xy) == 1:
            x, y = xy[0]
            r = width*.5
            draw.ellipse((x-r, y-r, x+r, y+r), fill=color)
        else:
            draw.line(xy, fill=color, width=width, joint="curve")
    return image.resize((side, side), Image.Resampling.LANCZOS)


@lru_cache(maxsize=6)
def _place(cols, rows, image_id, bg):
    style = Style(color=f"#{image_id:06x}", bgcolor=bg)
    # Kitty infers the next column from the cell on its left when only
    # a row mark is present. Wide opening titles can exceed the table.
    def line(row):
        cell = "\U0010eeee" + row
        return "".join(cell + col for col in _MARKS[:cols]) + cell * max(0, cols - len(_MARKS))
    return [Strip([Segment(line(row), style)], cols) for row in _MARKS[:rows]]


class Transition:
    """Dissolve from the last pixels actually rendered, even on a quick reversal.

    Only a single renderer owns the images. Changes in size or theme get a
    fresh transition, so a cancelled encode cannot affect the new view.
    """

    def __init__(self):
        self.last = self.source = self.mode = None
        self.started = 0.

    def apply(self, frame, image, now, paused=False):
        from PIL import Image
        mode = posture(frame.state, frame.signal)
        if paused or mode in ("idle", "offline", "error") or (self.last and self.last.size != image.size):
            # Never prolong a live indication once capture has stopped.
            self.source = None
        elif mode != self.mode:
            self.source, self.started = self.last, now
        if self.source is not None:
            progress = min(1., max(0., (now - self.started) / .28))
            if progress < 1.:
                # Smoothstep has zero velocity at both ends.
                amount = progress*progress*(3 - 2*progress)
                image = Image.blend(self.source, image, amount)
            else:
                self.source = None
        self.last, self.mode = image, mode
        return image


class KittyCanvas:
    """One reusable virtual image. Textual handles placement, clipping and
    removal when switching pages, just as it does for ordinary cells."""
    def __init__(self):
        self.image_id = secrets.randbelow(0xe00000)+0x100000
        self.sent = self._uploaded = False
        self.disabled = False
        self.geometry = None
        self._job = self._pending = None
        self._transition = None
        self._deadline = 0.
        self._last = None

    def release(self, app):
        self._cancel()
        if self.sent and app._driver is not None:
            app._driver.write(f"\033_Ga=d,d=I,i={self.image_id},q=2\033\\")
        self.sent = self._uploaded = False
        self._last = None

    def _cancel(self):
        if self._job is not None:
            self._job.cancel()
            self._job = None
        self._pending = self._transition = None
        self._deadline = 0.

    @staticmethod
    def congested(app):
        # Textual's Linux writer blocks the entire UI on a full queue. Leave
        # space for input echoes and normal UI writes. Other drivers may
        # have no writer thread at all.
        writer = getattr(app._driver, "_writer_thread", None)
        queue = getattr(writer, "_queue", None)
        return queue is not None and queue.qsize() >= 3

    async def _paint(self, app):
        try:
            while self._pending is not None:
                # Wait *before* sampling the newest request. A delayed
                # writer must never build up a FIFO of obsolete images.
                if self.congested(app):
                    await asyncio.sleep(1 / PRISM_FPS)
                    continue
                remaining = self._deadline - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(remaining)
                    continue
                packet, self._pending = self._pending, None
                self._deadline = time.monotonic() + .85 / PRISM_FPS
                data = await asyncio.to_thread(self._encode, *packet, self._uploaded)
                if self._pending:
                    newer = self._pending[0]
                    if (self._pending[2] != packet[2] or self._pending[-1]
                            or (isinstance(newer, PrismFrame) and newer.state in STOPPED)):
                        continue
                if self.congested(app):
                    if self._pending is None:
                        self._pending = packet
                    continue
                if app._driver is not None and self.sent:
                    app._driver.write(data)
                    self._uploaded = True
        except (ImportError, OSError, ValueError, AttributeError):
            self.disabled = True
        finally:
            if self._job is asyncio.current_task():
                self._job = None

    def _encode(self, strokes, side, bg, cols, rows, aspect, transition=None, paused=False,
                update=False):
        # Keep the shader at its native sample resolution. Let Kitty scale
        # the final image once, avoiding a second resample and PNG inflation.
        bound = 304 if isinstance(strokes, PrismFrame) else 480
        image = raster(strokes, min(bound, max(96, round(side))), bg, aspect)
        if transition is not None and not strokes.weights:
            image = transition.apply(strokes, image, time.monotonic(), paused)
        return self.upload(image, cols, rows, rgb=update, update=update)

    def upload(self, image, cols, rows, *, rgb=False, update=False):
        """Build a single graphics update. The caller owns the terminal write."""
        if rgb:
            # Kitty accepts deflated RGB. Skip PNG filtering on wide frames.
            fmt = f"24,o=z,s={image.width},v={image.height}"
            payload = zlib.compress(image.tobytes(), 1)
        else:
            fmt = "100"
            buf = BytesIO()
            image.save(buf, "PNG", compress_level=1)
            payload = buf.getvalue()
        data = base64.b64encode(payload).decode("ascii")
        # Re-transmitting an image ID deletes its placements before all
        # chunks arrive. Edit the existing root frame instead. Kitty keeps
        # the previous pixels visible during the transfer. Every continuation
        # of a frame transfer must carry a=f (Kitty graphics protocol).
        if update:
            header = f"a=f,i={self.image_id},r=1,X=1,f={fmt},q=2,"
            continuation = f"a=f,i={self.image_id},q=2,"
        else:
            header = f"a=T,U=1,f={fmt},i={self.image_id},c={cols},r={rows},q=2,"
            continuation = ""
        chunks = []
        for i in range(0, len(data), 4096):
            more = int(i+4096 < len(data))
            chunks.append(f"\033_G{header}m={more};{data[i:i+4096]}\033\\")
            header = continuation
        return "".join(chunks)

    def available(self, app):
        return (not self.disabled and not app.is_headless and bool(app._driver)
                and os.environ.get("TERM") in ("xterm-kitty", "xterm-256color")
                and bool(os.environ.get("KITTY_WINDOW_ID"))
                and not any(os.environ.get(k) for k in ("TMUX", "STY", "NO_COLOR")))

    def render(self, app, w, h, strokes, bg):
        if not self.available(app):
            return None
        try:
            if self.geometry != (w, h):
                self.geometry = (w, h)
                self.cell = _cell_size()
            cols, rows, side, aspect = layout(w, h, self.cell, isinstance(strokes, PrismFrame))
            if cols < 8 or rows < 4:
                self.release(app)
                return None
            # The placement is independent of voice activity, color and
            # time. Recreate it only when its geometry or raster type changes.
            prism = isinstance(strokes, PrismFrame)
            placement = (cols, rows, side, aspect, prism)
            key = (placement, bg)
            if prism:
                key += (strokes.state, strokes.rose, strokes.spectrum, strokes.signature,
                        strokes.signal.phase, strokes.signal.hearing, strokes.signal.task_phase, strokes.weights,
                        None if strokes.state in STOPPED else (strokes.t, strokes.energy))
                if self.sent and self._last == key:
                    return _place(cols, rows, self.image_id, bg)
            packet = (strokes, side, bg, cols, rows, aspect)
            compatible = self.sent and self._last is not None and self._last[0] == placement
            paused = getattr(app, "motion_paused", False)
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None  # synchronous renderers and offline exports
            # An initial upload or resize can include a cold NumPy import.
            # On the threaded terminal driver let the writer drain first and
            # let Kitty resolve its Unicode placeholders when the image arrives.
            # Synchronous exporters still need the first image immediately.
            updating = compatible and bg == self._last[1]
            if not updating:
                self._cancel()
                self._uploaded = self._uploaded and compatible
                if prism:
                    self._transition = Transition()
            if loop and (updating or getattr(app._driver, "_writer_thread", None) is not None):
                self._pending = (*packet, self._transition, paused)
                if self._job is None:
                    self._job = loop.create_task(self._paint(app))
            else:
                app._driver.write(self._encode(*packet, self._transition, paused, self._uploaded))
                self._uploaded = True
            self.sent = True
            self._last = key
            return _place(cols, rows, self.image_id, bg)
        except (ImportError, OSError, ValueError, AttributeError):
            self.disabled = True
            return None


def dot_grid(strokes, w, h, background=None):
    """Sample thin strokes on a two-by-four dot grid per terminal cell."""
    masks = [[0]*w for _ in range(h)]
    colors = [[background]*w for _ in range(h)]
    bits = ((1, 8), (2, 16), (4, 32), (64, 128))
    for line, ink, weight in strokes:
        # Subcell resolutions can't separate the faintest concentric lines.
        if weight < .009 and (h < 18 or weight < .007):
            continue
        for x, y in line:
            px = min(w*2-1, max(0, int((x+1)*w)))
            py = min(h*4-1, max(0, int((y+1)*h*2)))
            masks[py//4][px//2] |= bits[py%4][px%2]
            colors[py//4][px//2] = ink
    for line, inks in zip(masks, colors):
        yield "".join(chr(0x2800+mask) if mask else " " for mask in line), inks


@lru_cache(maxsize=256)
def _ink(value):
    return Style(color=value)


def _dots(strokes, w, h, p):
    # Send contiguous spans. One Style + Segment per cell dominated large
    # terminal frames and produced repeated garbage-collection stalls.
    rows = []
    for line, inks in dot_grid(strokes, w, h, p["surface"]):
        segments = []
        start = 0
        for ink, run in groupby(inks):
            end = start + len(list(run))
            segments.append(Segment(line[start:end], _ink(ink)))
            start = end
        rows.append(Strip(segments, w))
    return rows


def _label(row, center, string, width, color, bold=False):
    if not string or width < 3:
        return row
    text = Text(" ".join(string.split()))
    text.truncate(width, overflow="ellipsis")
    n = cell_len(text.plain)
    start = max(0, center-n//2)
    return Strip.join([row.crop(0, start), Strip([Segment(text.plain, Style(color=color, bold=bold))], n),
                       row.crop(start+n)])


@dataclass(frozen=True)
class PrismFrame:
    state: str
    signal: Reading
    t: float
    energy: float
    rose: bool
    spectrum: tuple[str, ...] = ()
    signature: str = ""
    weights: tuple[tuple[str, float], ...] = ()


def spectrum(p):
    return tuple(p[key] for key in ("lav", "cyan", "pink", "mint", "amber", "rose"))


def _ribbons(p, t, state, signal, energy, width, height, weights=()):
    """A line drawing of the lens and orbit for character-cell terminals."""
    color = p[COLORS.get(state, "muted")]
    if state in ("idle", "offline", "error"):
        # Match the native Prism's still crescent and status symbol. Correct
        # for the 2:1 terminal cell so the lens stays round after a resize.
        rx = min(.68, 1.46 * height / width)
        ry = rx * width / (2 * height)
        if height >= 5 and width >= 12:
            shadow = blend(color, p["surface"], .44)
            for j in range(12):
                yield [(rx*x, ry*y) for x, y in _arc(1., j*tau/12, .47)], shadow, .01
            edge = blend(p["lav"] if state == "idle" else color, p["surface"], .83)
            yield [(rx*x, ry*y) for x, y in _arc(1., pi*.83, pi*.62)], edge, .015
            if height >= 9:
                yield [(rx*x, ry*y) for x, y in _arc(.87, pi*.91, pi*.39)], shadow, .01
                yield [(rx*x, ry*y) for x, y in _arc(1., .16, .67)], color, .01
                for a in (0, pi):
                    yield [(rx*x, ry*y) for x, y in _arc(1.18, a-.16, .32)], shadow, .01
        else:
            rx, ry = min(.7, max(rx, 3/width)), 1.35
        if state == "idle":
            for sign in (-1, 1):
                x = sign * max(1.25 / width, rx * .16)
                yield [(x, ry * y/40) for y in range(-11, 12)], color, .02
        elif state == "offline":
            yield [(rx * i/60, 0) for i in range(-16, 17)], color, .02
        else:
            for k in (1, -1):
                yield [(rx * i/60, ry * k*i/60) for i in range(-18, 19)], color, .02
        return
    weights = weights or ((posture(state, signal), 1.),)
    tones = {"work": "lav", "tool": "mint", "read": "lav", "wait": "amber",
             "hear": "cyan", "listen": "cyan", "reply": "pink"}
    color = p[tones[weights[0][0]]]
    total = weights[0][1]
    for key, amount in weights[1:]:
        total += amount
        color = blend(p[tones[key]], color, amount/total)
    # Terminal cells are roughly twice as high as they are wide.
    ry = min(.78, width/(2.25*height))
    rx = ry*2*height/width
    rim = blend(p["pink"], p["lav"], dict(weights).get("reply", 0.))
    if height >= 6 and width >= 16:
        tilt = {"zero-two": .28, "pitch-black": 0., "moonlight": -.32}.get(p.get("signature"), -.22)
        tilt += .06*sin(.58*t)
        for half in (0, 1):
            line = []
            for x, y in _arc(1., half*pi, pi):
                ox = min(.98, rx*1.73)*x
                oy = .31*ry*y + tilt*ox*width/(2*height)
                if not half or (ox/rx)**2+(oy/ry)**2 > 1.:
                    line.append((ox, oy))
            yield line, blend(color, p["surface"], .52), .01
        for quarter, tone in enumerate((rim, color, p["lav"], color)):
            arc = _arc(1., pi*quarter/2, pi/2)
            yield [(rx*x, ry*y) for x, y in arc], blend(tone, p["surface"], .72), .01
        yield [(rx*x, ry*y) for x, y in _arc(1., .45*t, .35)], p["text"], .014
    else:
        rx, ry = .98, 1.
    def displacement(mode, x, k):
        if mode == "read":
            return .54*((k-1)*.72 + .23*sin(5*x-t))
        if mode == "work":
            return .54*sin(x*8 - 2.5*t + k*2.09) * (.55 + .35*cos(4*x+t))
        if mode == "tool":
            return .34*(k-1) + .16*cos(12*x + (1 if k%2 else -1)*4*t)
        if mode in ("reply", "wait"):
            return .54*sin(10*abs(x)-t*4+k*1.1)
        amp = .25 + .56*energy
        return amp*sin(x*6+t*.83+k*1.44) * (.68+.32*cos(6*x-1.8*t))

    for k, tone in ((2, rim), (1, p["lav"]), (0, color)):
        curve = []
        for i in range(-100, 101):
            x = i/100
            v = 0.
            for mode, weight in weights:
                v += weight*displacement(mode, x, k)
            curve.append((rx*x, ry*(v*(1.-x*x)-.12*x)))
        yield curve, blend(tone, p["surface"], 1.-.18*k), .012


def _prism_rows(w, h, request, p, canvas, app):
    state, signal = request.state, request.signal
    color = p[COLORS.get(state, "muted")]
    art_height = max(1, h-1)
    rows = canvas.render(app, w, art_height, request, p["surface"]) if canvas else None
    if not rows:
        width = min(w, max(21, art_height*3), 80)
        height = min(art_height, max(1, width//2))
        strokes = _ribbons(p, request.t, state, signal, request.energy, width, height, request.weights)
        rows = _dots(strokes, width, height, p)
    name = (signal.phase or state).upper()
    caption = Text(name)
    caption.truncate(w, overflow="ellipsis")
    segments = [Segment(caption.plain, Style(color=color, bold=True))]
    # Keep the phase legible even when the available panel is very short.
    if (signal.metric and cell_len(name + signal.metric)+5 <= w
            and not (len(rows) >= 9 and w-rows[0].cell_length >= 40 and signal.metric == signal.mic)):
        segments.append(Segment("  ·  ", Style(color=p["muted"])))
        segments.append(Segment(signal.metric, Style(color=p["text"])))
    content = Strip(segments)
    pad = (w-content.cell_length)//2
    if pad >= 7:
        rule = Style(color=blend(color, p["surface"], .55))
        content = Strip.join([Strip([Segment("──╴  ", rule)]), content,
                              Strip([Segment("  ╶──", rule)])])
        pad -= 5
    label = Strip.join([Strip.blank(pad), content, Strip.blank(w-pad-content.cell_length)])
    return rows, label


def _voice_sides(rows, p, mid, left, width, state, signal):
    """Readouts beside the lens, kept outside Kitty's placeholder cells."""
    center = left//2
    right = width-center
    span = left-3
    for x, title, value, tone in ((center, "MIC INPUT", signal.mic, "cyan"),
                                  (right, "AGENT", signal.agent, "lav")):
        if len(rows) >= 15:
            edge = blend(p[tone], p["surface"], .43)
            n = min(20, span-2)
            rows[mid-5] = _label(rows[mid-5], x, "╭"+"─"*(n-5)+"╴╶━╸", n, edge)
            rows[mid+5] = _label(rows[mid+5], x, "╺━╴╶"+"─"*(n-5)+"╯", n, edge)
        rows[mid-3] = _label(rows[mid-3], x, title, span, p["muted"], True)
        rows[mid-1] = _label(rows[mid-1], x, value, span, p[tone], True)
    rows[mid+1] = _label(rows[mid+1], right, signal.detail, span, p["text"])
    # Two rows for measured history. Keep the newest sample at a fixed
    # position as the ring fills. Missing history is blank.
    count = min(24, span)
    samples = signal.levels[-count:]
    if samples:
        for k in (1, 0):
            trace = "".join(" ▁▂▃▄▅▆▇█"[max(0, min(8, round(v*15)+1-8*k))]
                            for v in samples).rjust(count)
            start = center-count//2
            row = rows[mid+2-k]
            bars = Strip([Segment(trace, Style(color=p["cyan" if k else "lav"]))])
            rows[mid+2-k] = Strip.join([row.crop(0, start), bars, row.crop(start+count)])
    if span >= 20:
        # Show the actual stage without implying prior stages completed.
        stage = {"listening": 0, "thinking": 2, "speaking": 3}.get(state)
        if signal.phase == "Transcribing":
            stage = 1
        names = ("MIC", "ASR", "AI", "OUT")
        parts = []
        for index, label in enumerate(names):
            if index:
                parts.append(Segment(" › ", Style(color=p["muted"])))
            active = index == stage
            tone = ("cyan", "cyan", "lav", "pink")[index] if active else "muted"
            parts.append(Segment(label, Style(color=p[tone], bold=active)))
        steps = Strip(parts)
        start = right-steps.cell_length//2
        row = rows[mid+3]
        rows[mid+3] = Strip.join([row.crop(0, start), steps, row.crop(start+steps.cell_length)])


def frame(w, h, t, state, energy, p, signal, rose=False, canvas=None, app=None,
          effect="live", weights=()):
    label = None
    if effect == "prism":
        request = PrismFrame(state, signal, t, energy, rose, spectrum(p), p.get("signature", ""), weights)
        rows, label = _prism_rows(w, h, request, p, canvas, app)
    else:
        strokes = ring_strokes(p, t, state, signal, energy, rose, weights)
        rows = canvas.render(app, w, h, strokes, p["surface"]) if canvas else None
        if not rows:
            rows = _dots(strokes, min(w, h*2, 80), min(h, max(1, w//2), 40), p)
    cols, height = rows[0].cell_length, len(rows)
    left, top = (w-cols)//2, (h-height)//2
    blank = Strip.blank(w)
    result = [blank]*h
    for i, row in enumerate(rows):
        result[top+i] = Strip.join([Strip.blank(left), row, Strip.blank(w-cols-left)])
    mid = top+height//2
    available = int(.56*cols)
    color = p[COLORS.get(state, "muted")]
    name = (signal.phase or state).upper()
    if available < cell_len(name):
        name = {"USING TOOL": "TOOL", "TRANSCRIBING": "ASR", "MIC PAUSED": "MUTED",
                "LISTENING": "LISTEN", "HEARING YOU": "HEARING",
                "GENERATING": "WRITING", "REASONING": "THINKING"}.get(name, name)
    extra = (signal.metric and height >= 10 and len(signal.metric) <= available
             and not (left >= 20 and signal.metric == signal.mic))
    if label is not None:
        result[-1] = label
    elif height >= 5:
        at = mid-1 if extra else mid
        result[at] = _label(result[at], w//2, name, available, color, True)
        if extra:
            result[mid+1] = _label(result[mid+1], w//2, signal.metric, available, p["text"])
    if left >= 20 and height >= 9 and effect == "prism":
        _voice_sides(result, p, mid, left, w, state, signal)
    elif left >= 20 and height >= 9:
        for center, title, value, subtitle, tone in (
                (left//2, "MICROPHONE", signal.mic, "", "cyan"),
                (w-left//2, "AGENT", signal.agent, signal.detail, "lav")):
            result[mid-2] = _label(result[mid-2], center, title, left-3, p["muted"])
            result[mid] = _label(result[mid], center, value, left-3, p[tone], True)
            result[mid+2] = _label(result[mid+2], center, subtitle, left-3, p["text"])
        if len(signal.levels) > 1:
            trace = "".join("▁▂▃▄▅▆▇█"[round(v*7)] for v in signal.levels[-min(24,left-4):])
            result[mid+2] = _label(result[mid+2], left//2, trace, left-3, p["cyan"])
    return result
