"""Procedural opening titles. Imported only by the Kitty rendering worker."""
from __future__ import annotations

from math import cos, sin, pi, tau

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps


def ease(x):
    x = min(1., max(0., x))
    return x*x*(3 - 2*x)


def _bloom(x, width):
    return 1 / (1 + (x/width)**2)


def _clouds(size, rng):
    """Layer octaves of smooth noise once, off the animation path."""
    w, h = size
    field = np.zeros((h, w), np.float32)
    for i, gain in enumerate((.44, .32, .22, .15, .11, .08, .05)):
        nh = 4 << i
        noise = rng.standard_normal((nh, max(4, nh*w//h)), dtype=np.float32)
        field += gain*np.asarray(Image.fromarray(noise).resize(size, Image.Resampling.BICUBIC))
    return field


# Stroked paths on a 12 by 10 design grid, including the breaks in A and G.
_LETTERS = {
    "S": [[(12, 0), (1.5, 0), (0, 1.5), (0, 3.6), (1.4, 5), (10.6, 5),
           (12, 6.4), (12, 8.5), (10.5, 10), (0, 10)]],
    "T": [[(0, 0), (12, 0)], [(6, 0), (6, 10)]],
    "A": [[(0, 10), (6, 0), (12, 10)], [(4.3, 7.3), (10.4, 7.3)]],
    "R": [[(0, 10), (0, 0), (10.5, 0), (12, 1.4), (12, 4), (10.5, 5.5),
           (0, 5.5)], [(7, 5.5), (12, 10)]],
    "L": [[(0, 0), (0, 10), (12, 10)]],
    "I": [[(0, 0), (0, 10)]],
    "G": [[(12, 0), (1.8, 0), (0, 1.8), (0, 8.2), (1.8, 10), (12, 10),
           (12, 5.4), (6, 5.4)]],
    "H": [[(0, 0), (0, 10)], [(0, 5), (12, 5)], [(12, 0), (12, 10)]],
}


def _letters(w, h):
    # Supersample the bevels, then retain the mask for the light sweep.
    scale = min(w*.74/146, h*.0092)
    size = (round(146*scale)+10, round(12*scale)+10)
    mask = Image.new("L", (size[0]*4, size[1]*4))
    draw = ImageDraw.Draw(mask)
    pen = 0.
    for letter in "STARLIGHT":
        for path in _LETTERS[letter]:
            pts = [(round(20+4*scale*(pen+x)), round(20+4*scale*(y+1))) for x, y in path]
            draw.line(pts, 255, max(4, round(4*scale*1.03)), joint="curve")
        pen += 6.25 + (0 if letter == "I" else 12)
    return mask.resize(size, Image.Resampling.LANCZOS)


# The launch scene is graded after the moving overlays, including the
# letters and their flare. Build the transfer table once per scene.
_GRADES = {
    "moonlight": ("#030718", "#4F9CFF", "#FFF0CE", 8, 95),
    "zero-two": ("#100307", "#F3224F", "#FFF7F4", 10, 113),
    "pitch-black": ("#000000", "#686868", "#FFFFFF", 41, 130),
}


class Horizon:
    """A fixed astronomical scene with a moving flight through the foreground."""

    def __init__(self, size, rose=False, signature=""):
        self.w, self.h = w, h = size
        self.rose = rose
        self.grade = None
        if signature in _GRADES:
            black, mid, white, floor, knee = _GRADES[signature]
            ramp = Image.frombytes("L", (256, 1), bytes(range(256)))
            self.grade = ImageOps.colorize(ramp, black, white, mid, floor, 255, knee).tobytes()
            rose = False
        self.cx, self.cy = w/2, h*.348
        self.radius = r = min(.189*h, .16*w)
        rng = np.random.default_rng(604)
        x = (np.arange(w, dtype=np.float32)[None, :] - self.cx)/r
        y = (np.arange(h, dtype=np.float32)[:, None] - self.cy)/r
        d = np.hypot(x, y)
        a = np.arctan2(y, x)
        clouds = _clouds(size, rng)
        # A crescent of hot plasma, lensing around a dark disc.
        fog = np.maximum(.04, .93 + clouds)
        band = y + .21*x + .14*np.sin(2.3*x)
        nebula = _bloom(band+.33*clouds, .48)*fog*_bloom(x, 4.)
        rim = d-1.
        corona = (_bloom(rim, .052)*1.7 + _bloom(rim, .21)*.55 + _bloom(rim, .68)*.22)
        corona *= (.62 + .54*np.maximum(0., -np.sin(a+.23))) * (.68 + fog*.4)
        corona *= np.clip(1+rim*13, 0, 1)
        at_edge = _bloom(rim, .013)*3 + _bloom(rim-.056, .006)*.3
        # The far surface is occluded by the disc. The near sheet bends
        # toward the viewer and crosses the lower portion of the eclipse.
        tilt = {"moonlight": .32, "zero-two": -.26, "pitch-black": 0.}.get(signature, .16)
        plane = y+tilt*x-.11
        bend = .40*_bloom(x, 1.12)
        sheet = plane-bend
        threads = .54+.32*np.sin(172*sheet + 3.4*np.sin(22*sheet+2*x)) + .14*np.cos(126*sheet)
        hot = (_bloom(sheet, .022)*2.85 + _bloom(sheet-.07, .1)*threads*1.4 +
               _bloom(sheet+.051, .013)*.86 + _bloom(sheet+.04, .26)*.26)
        hot *= _bloom(x, 2.1)*np.clip(1.3-.032*x*x, 0, 1)
        if signature == "zero-two":
            hot += _bloom(sheet-.16, .018)*_bloom(x, 1.9)*1.26
        elif signature == "moonlight":
            crescent = np.hypot(x-.31, y+.19) - 1.
            corona += np.clip(crescent*4, 0, 1)*np.clip(-rim*8, 0, 1)*1.85
        back = _bloom(plane+.15, .014)*_bloom(x, 2.65)*np.clip(rim*10, 0, 1)
        # A second planet's night side separates the sky from the title.
        horizon = (y-1.45) - .018*x*x
        atmosphere = _bloom(horizon, .026)*1.5 + _bloom(horizon, .13)*.54
        atmosphere *= _bloom(x, 2.5)
        sky = np.clip(.5 - horizon*r*.52, 0, 1)
        land = (.03+.14*_bloom(horizon, .38))*fog*_bloom(x, 4.)
        space = (.018+.25*nebula + .20*_bloom(d, 2.)*fog)*np.clip(6*rim, 0, 1)
        cool, warm = ((.21, .67, 1.), (1., .31, .65)) if rose else ((.13, .63, 1.), (.81, .36, 1.))
        mix = .5+.48*np.tanh(x*.7+.23*np.sin(a*2))
        out = np.empty((h, w, 3), np.uint8)
        for c in range(3):
            tint = cool[c]*(1-mix) + warm[c]*mix
            light = (space + corona + hot + .53*back)*tint
            light += (at_edge + .45*hot)*(.52+.48*tint)
            light = light*sky + (atmosphere + land*(1-sky))*tint
            out[:, :, c] = np.clip((3, 6, 16)[c] + 250*(1-np.exp(-light)), 0, 255)
        self.sky = Image.fromarray(out)
        sky_draw = ImageDraw.Draw(self.sky)
        for sx, sy, value in rng.random((int(w*h/395), 3)):
            ix, iy = int(sx*w), int(sy*h)
            if d[iy, ix] < 1.08 or not sky[iy, ix]:
                continue
            k = int(38 + 182*value**4)
            sky_draw.point((ix, iy), (int(.8*k), int(.9*k), k))
        self.word = _letters(w, h)
        self.haze = self.word.filter(ImageFilter.GaussianBlur(radius=max(2, h/80)))
        self.particles = rng.random((188, 3))
        self.black = Image.new("RGB", size, "#040712")
        self._guide()

    def _guide(self):
        """Fine navigation lines at the edges of the image."""
        w, h = self.sky.size
        draw = ImageDraw.Draw(self.sky)
        for side in (-1, 1):
            x = round(w*(.5+.467*side))
            for base in (int(.065*h), int(.935*h)):
                dy = 1 if base < h/2 else -1
                draw.line([(x-side*.042*w, base), (x-side*5, base), (x, base+dy*5),
                           (x, base+dy*.055*h)], (81, 125, 166))
                draw.line([(x-side*.056*w, base), (x-side*.046*w, base)], (120, 210, 255))
            for i in range(-6, 7):
                y = round(self.cy+i*h*.021)
                draw.line((x, y, x-side*(8 if i%3 == 0 else 3), y), (64, 106, 155))
            for i in range(3):
                y = self.cy+h*.225
                xx = x-side*(6*i)
                draw.line((xx, y, xx-side*3, y-4), (94, 151, 193))

    def _rings(self, draw, t):
        x, y, r = self.cx, self.cy, self.radius
        deploy = ease(t/.92)
        for k, (size, speed, length) in enumerate(((1.25, .17, 61), (1.41, -.10, 33))):
            rad = r*(size+.22*(1-deploy))
            for i in range(4):
                angle = i*pi/2 + speed*t + .29 + k*.61
                span = length*pi/180*deploy
                draw.arc((x-rad, y-rad, x+rad, y+rad), angle*180/pi, (angle+span)*180/pi,
                         (86, 157, 214) if k == 0 else (100, 105, 184))
                self._point(draw, x+rad*cos(angle), y+rad*sin(angle), 1.6, (180, 244, 255))
        for i in range(120):
            angle = tau*i/120
            if abs(sin(angle)) > .94 or abs(sin(angle)) < .20:
                continue
            dx, dy = r*cos(angle), r*sin(angle)
            end = 1.37 if i%5 == 0 else 1.325
            draw.line((x+dx*1.3, y+dy*1.3, x+dx*end, y+dy*end), (80, 132, 182))

    @staticmethod
    def _point(draw, x, y, r, ink):
        draw.ellipse((x-r, y-r, x+r, y+r), fill=ink)

    def frame(self, t):
        w, h, r = self.w, self.h, self.radius
        image = self.sky.copy()
        draw = ImageDraw.Draw(image, "RGBA")
        self._rings(draw, t)
        # Perspective projection of points approaching the camera, with
        # the longest exposure during the initial acceleration.
        speed = (1-ease((t-.24)/1.12))
        travel = .35*(1-speed) + .032*t
        for direction, z0, brightness in self.particles:
            z = (z0-travel) % 1.
            distance = r*(1.05 + 1.45*(1-z)**2 / (.09+z))
            angle = direction*tau
            dx, dy = cos(angle)*distance, sin(angle)*distance
            x, y = self.cx+dx, self.cy+dy
            if y > h*.65 or x < 0 or x >= w or y < 0:
                continue
            tail = .005 + speed*.18*(1-z)
            alpha = min(1., 5*(1-z), 6*z)*(.32+.68*brightness)
            draw.line((x-tail*dx, y-tail*dy, x, y), (171, 217, 255, int(225*alpha)))
        # A moving flare on the edge of the event horizon.
        theta = -2.62 + .74*ease(t/2.6) + .12*t
        x, y = self.cx+r*cos(theta), self.cy+r*sin(theta)
        for width, alpha in ((.22, 23), (.13, 40), (.068, 76), (.039, 180)):
            self._point(draw, x, y, width*r, (160, 221, 255, alpha))
        draw.line((x-r*.75, y, x+r*.75, y), (220, 247, 255, 121))
        draw.line((x, y-r*.13, x, y+r*.13), (221, 245, 255, 204))
        self._point(draw, x, y, .027*r, (255, 255, 255))
        # Light passes along a fixed-size logotype. No terminal reflow.
        appear = ease((t-.38)/.88)
        if appear:
            ww, wh = self.word.size
            left, top = (w-ww)//2, int(h*.827-wh*.5)
            light = Image.new("RGB", (ww, wh), (51, 133, 240))
            haze = self.haze if appear == 1 else self.haze.point(lambda v: int(v*appear))
            image.paste(light, (left, top), haze)
            pos = np.arange(ww, dtype=np.float32)/ww
            near = _bloom(pos - (t-.76)*.60, .13)
            color = np.array([187, 211, 255]) + near[:, None]*np.array([68, 44, 0])
            ink = Image.fromarray(color.astype(np.uint8)[None, :, :]).resize((ww, wh))
            mask = self.word if appear == 1 else self.word.point(lambda v: int(v*appear))
            image.paste(ink, (left, top), mask)
        if t < .53:
            image = Image.blend(self.black, image, .08+.92*ease(t/.53))
        if self.grade is not None:
            image = image.convert("L")
            image.putpalette(self.grade)
            image = image.convert("RGB")
        return image
