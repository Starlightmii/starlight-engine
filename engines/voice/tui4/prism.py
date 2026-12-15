"""Procedural light inside a curved glass surface for the live voice view.

The shader runs on a bounded, cached grid. Only the selected Kitty view
needs NumPy and Pillow. No GPU context or audio device is opened here.
"""
from __future__ import annotations

from functools import lru_cache
from math import cos, sin, tau

import numpy as np
from PIL import Image

from .lightfield import posture as posture


@lru_cache(maxsize=3)
def _grid(n):
    axis = (np.arange(n, dtype=np.float32) + .5) * (2 / n) - 1.
    x, y = axis[None, :], axis[:, None]
    r = np.hypot(x, y)
    a = np.arctan2(y, x)
    return x, y, r, a, np.clip((1 - r) * 7., 0, 1)


def _glow(distance, width):
    f = distance / width
    return 1. / (1. + f*f)


def _silk(d, width, phase):
    """A broad folded sheet with light collecting along its edge."""
    g = _glow(d, width)
    # Vary the spacing and convergence of the fine lines across the sheet.
    stripe = .5 + .5 * np.cos(87*d + 1.6*np.sin(23*d+phase) + phase)
    stripe *= stripe
    return (.17*g + .36*_glow(d, width*.38) + 1.28*_glow(d, width*.051)
            + .38*g*stripe*stripe)


# Light colours in the same order as the three sheets. The final tonemap
# lets a bright overlap turn into a white specular highlight.
_PALETTES = {
    "listen": ((.025, .82, 1.), (.20, .09, 1.), (.92, .24, .87)),
    "hear": ((.02, 1., .79), (.025, .31, 1.), (.44, .87, 1.)),
    "read": ((.29, .58, 1.), (.47, .23, 1.), (.7, 1., 1.)),
    "tool": ((.05, 1., .64), (.06, .51, .98), (.91, 1., .42)),
    "work": ((.54, .18, 1.), (.12, .36, 1.), (1., .30, .73)),
    "reply": ((1., .13, .48), (.39, .14, 1.), (1., .65, .24)),
    "wait": ((1., .62, .19), (.70, .26, .09), (1., .86, .43)),
    "idle": ((.30, .41, .58), (.19, .19, .36), (.55, .65, .78)),
    "offline": ((.24, .36, .42), (.16, .20, .30), (.49, .59, .70)),
    "error": ((1., .15, .25), (.58, .13, .39), (1., .55, .32)),
}


# The glass uses light emission, while the surrounding widgets use ink.
# Convert the six semantic colors to spectral weights once per theme/state.
_SHEETS = {
    "listen": (1, 0, 2), "hear": (3, 1, 0), "read": (1, 0, 3),
    "tool": (3, 1, 4), "work": (0, 1, 2), "reply": (2, 0, 4), "wait": (4, 2, 4),
    "error": (5, 2, 4),
}


@lru_cache(maxsize=96)
def _colors(mode, rose, spectrum=(), signature=""):
    # The three signature optics have their own emission curves. Keep the
    # active voice separate from the user's explicitly selected finish.
    if signature == "pitch-black":
        return ((.82,)*3, (.20,)*3, (.55,)*3)
    if signature == "moonlight" and mode not in ("error", "wait"):
        ice, blue, pearl = (.07, .64, 1.), (.09, .14, .96), (.98, .80, .49)
        if mode in ("hear", "tool"):
            ice = (.06, 1., .81)
        return (pearl, blue, ice) if mode == "reply" else (ice, blue, pearl)
    if signature == "zero-two" and mode not in ("error", "wait"):
        scarlet, rosewood, quartz = (1., .016, .06), (.61, .009, .105), (1., .32, .47)
        if mode in ("hear", "read", "tool"):
            quartz = (.035, .91, .69)
        return (quartz, rosewood, scarlet) if mode == "reply" else (scarlet, rosewood, quartz)
    colors = _PALETTES[mode]
    if spectrum and mode in _SHEETS:
        def emission(slot, original):
            rgb = bytes.fromhex(spectrum[slot].lstrip("#"))
            peak = max(1, max(rgb))
            return tuple(.74*(value/peak)**3.5 + .26*source
                         for value, source in zip(rgb, original))
        colors = tuple(emission(slot, color) for slot, color in zip(_SHEETS[mode], colors))
    if not signature and rose and mode in ("listen", "hear", "work"):
        return ((1., .34, .65), colors[1], colors[0])
    return colors


def _emission(weights, rose, spectrum, signature):
    if len(weights) == 1:
        return _colors(weights[0][0], rose, spectrum, signature)
    palettes = [(_colors(key, rose, spectrum, signature), amount) for key, amount in weights]
    return tuple(tuple(sum(colors[i][j]*amount for colors, amount in palettes)
                       for j in range(3)) for i in range(3))


@lru_cache(maxsize=3)
def _dust(n):
    """Stable points in the glass. Sample the passing light at each location."""
    rng = np.random.default_rng(410)
    radius = np.sqrt(rng.random(210)) * .72
    angle = rng.random(210) * tau
    px = (n * (.5 + .5*radius*np.cos(angle))).astype(int)
    py = (n * (.5 + .5*radius*np.sin(angle))).astype(int)
    return py, px, angle, rng.random(210)**3


def _flare(layer, x, y, n, px, py, strength):
    # Only the few pixels around a specular point need diffraction spikes.
    ix, iy = int((px+1)*n/2), int((py+1)*n/2)
    reach = max(1, n//11)
    xs = slice(max(ix-reach, 0), ix+reach+1)
    ys = slice(max(iy-reach, 0), iy+reach+1)
    dx, dy = x[:, xs] - px, y[ys, :] - py
    spot = _glow(dx, .012)*_glow(dy, .012)
    star = _glow(dx, .005)*_glow(dy, .050) + _glow(dy, .004)*_glow(dx, .066)
    layer[ys, xs] += strength*(2.4*spot + .95*star)


def _sheets(mode, t, amp, r, a, u, v, z):
    if mode in ("work", "wait"):
        # Twisting arms gather inward as an action runs.
        turn = a + 4.2*r - .88*t + .21*np.sin(6*r+1.5*t)
        width = .085 + .15*r
        first = _silk(r-.44-.25*np.cos(3*turn), width, turn*3)
        second = _silk(r-.53-.22*np.cos(3*turn+1.7), .18, 1.8*t)
        third = _silk(r-.30-.14*np.sin(3*turn-.85), .081, 0)
        third = third*np.minimum(r*7., 1.) + 1.8*_glow(r, .07)
    elif mode == "tool":
        # Two counter-rotating tracks. Their travelling highlights remain
        # distinct from the inward spiral used for model reasoning.
        teeth = .034*np.cos(6*a - 3*t)
        inner = .30 + .04*np.sin(4*a + 2*t)
        first = _silk(r-.54-teeth, .115, 2*t) * (.71+.45*np.cos(3*a-4*t))
        second = _silk(r-inner, .13, -t) * (.65+.52*np.sin(4*a+3*t))
        third = _glow(r-.54-teeth, .022)*np.maximum(0., np.cos(3*a-4*t))**6
        third += .7*_glow(r, .075)
    elif mode == "read":
        # The final spoken phrase is being resolved into text.
        sweep = v + .09*np.sin(4*u-2*t)
        first = _silk(sweep-.23*np.sin(t*1.45), .14, t+u*4)
        second = _silk(sweep+.27, .16, u*3)
        third = _silk(sweep-.36, .12, -t)
    elif mode == "reply":
        wave = r*1.36 + np.minimum(3*r, 1.)*(.07*np.cos(3*a-t) + .05*np.sin(5*a+1.3*t))
        f = np.sin(6.3*wave-3.3*t)
        first = _silk(.33*f, .14, t) * (.38+.62*r)
        second = _silk(v-.30*np.sin(4*u-1.8*t), .21, u*4+t)
        third = _silk(.32*np.sin(6.3*wave-3.3*t+.62), .124, t) * (.6+.5*np.cos(a+t)*np.minimum(4*r, 1.))
    else:
        # Turquoise voice ribbon and a pair of translucent backing folds.
        bend = .12*np.cos(5*v+t) + .08*np.sin(6*u+2*v-t)
        wave = (.245+.14*amp)*np.sin(u*4.36 - t + bend*3)
        voice = (.024+.135*amp)*np.sin(10*u+2.1*t)*np.cos(5*u-1.2*t)
        first = _silk(v-wave-voice+.12*z, .155+.05*amp, u*4+t)
        second = _silk(v+.32*np.sin(4*u+t*.78)-.04+bend, .225, v*5-t)
        third = _silk(v-.40+.23*np.cos(3.7*u+t*1.17)-bend, .15, u*3+t)
        first *= 1.12 + .54*amp + .30*np.cos(4*u-t)
        third *= .86 + .40*np.sin(4*u+t)
    return first, second, third


def render(side, bg, mode, seconds, level=0., rose=False, spectrum=(), signature="", weights=()):
    """Render one square RGB frame. Only the mic changes the input level.
    Playback uses expanding wavefronts because the engine reports time,
    not output amplitude.
    """
    n = min(side, 304)
    x, y, r, a, fade = _grid(n)
    quiet = mode in ("idle", "offline", "error")
    t = 0. if quiet else seconds
    weights = weights or ((mode, 1.),)
    mix = dict(weights)
    amp = min(1., max(0., level)) * (mix.get("hear", 0.) + .32*mix.get("listen", 0.))
    radius = .742 + .092*amp + .014*sum(mix.get(k, 0.) for k in ("hear", "listen", "reply"))
    radius += .023*sin(4.1*t)*mix.get("reply", 0.)
    wobble = .008 + .042*amp + .022*mix.get("reply", 0.) + .021*mix.get("work", 0.)
    if quiet:
        radius = .62
        wobble = 0.

    def silhouette(angle):
        return radius + wobble*(np.sin(3*angle+1.6*t) + .44*np.cos(5*angle-1.23*t))

    edge = silhouette(a)
    d = r - edge
    # View ray intersection with the front of the lens. Project the
    # sheets through it so they turn and compress near the silhouette.
    z = np.sqrt(np.clip(1-(r/edge)**2, 0, 1))
    mask = np.clip(.5 - d*n*.42, 0, 1)
    fresnel = (1 - z)**3
    yaw = -.30 + .17*sin(.81*t)
    u = (x*cos(yaw)+y*sin(yaw)) * (1.72-.60*z)
    v = (y*cos(yaw)-x*sin(yaw)) * (1.72-.60*z)
    if quiet:
        # A still, shaded crescent with a distinct symbol for each stop.
        first = .23*_glow(d+.077, .078) * (.5-.5*np.sin(a+.8))
        second = .18*z
        third = .10*_glow(d+.02, .037)
        if mode == "idle":
            symbol = np.maximum(abs(abs(x)-.068)-.024, abs(y)-.128)
        elif mode == "offline":
            symbol = np.maximum(abs(x)-.143, abs(y)-.021)
        else:
            symbol = np.maximum(abs(abs(x)-abs(y))-.026, abs(x)+abs(y)-.222)
        third = third + 1.9*np.clip(.5-symbol*n*.5, 0, 1)
    else:
        # Transform both patterns through the same moving lens. A mode
        # change never freezes the outgoing sheet or resets its phase.
        def layers(key):
            return _sheets(key, t, amp, r, a, u, v, z)
        first, second, third = layers(weights[0][0])
        if len(weights) > 1:
            base_weight = weights[0][1]
            first *= base_weight
            second *= base_weight
            third *= base_weight
            for key, amount in weights[1:]:
                one, two, three = layers(key)
                first += one*amount
                second += two*amount
                third += three*amount
    top = .5-.5*np.sin(a+.58+.4*sin(t))
    glint = .5+.5*np.cos(3*a-1.2*t+.45)
    for _ in range(3):
        glint *= glint
    rim = _glow(d, .006) * (.56+1.2*glint)
    rim += mask*(.61*fresnel + .10*_glow(d+.062, .045))
    halo = _glow(d, .085)*(.13+.40*glint) + .035*_glow(d, .32)
    if quiet:
        rim *= .32
        halo *= .25
    body = mask * (.40 + .60*z)
    first = first*body + (rim + halo)*top
    second = second*body + mask*(.023+.31*(1-z)) + .39*halo
    third = third*body + (rim + halo)*(1-top)
    # Narrow highlights and a white caustic where two colours converge.
    shine = rim*glint*.75 + first*second*.35 + third*first*.27
    if not quiet:
        # Reflected rim, thin outer film and point lights. The spacing
        # follows the actual input envelope, even between voice events.
        film = d - .048 - .027*np.sin(4*a-.72*t) - .030*amp
        reflection = _glow(film, .0045) * (.08 + .50*glint)
        first += reflection*top
        third += reflection*(1-top)
        second += .14*_glow(d+.06+.04*np.sin(3*a-t), .012)
        shine += .83*_glow(u+.44, .14)*_glow(v+.48, .03)*mask
        for k, strength in enumerate((1.5, .7, 1.1)):
            angle = .4*t - .15 + k*tau/3
            rr = silhouette(angle)
            _flare(shine, x, y, n, rr*cos(angle), rr*sin(angle), strength)
        spark = sum(mix.get(k, 0.) for k in ("work", "tool", "reply", "wait"))
        if spark:
            _flare(shine, x, y, n, 0., 0., 1.55*spark)
        dy, dx, phase, strength = _dust(n)
        twinkle = .58 + .40*np.cos(1.8*t + phase)
        shine[dy, dx] += strength*twinkle*(.37 + first[dy, dx])
    if not quiet and signature == "moonlight":
        # Shift the dark disc inside the silhouette. Its terminator follows
        # the curve of the glass while the voice passes across the front.
        offset = .23 + .018*cos(.61*t)
        limb = r*r - 2*offset*x + .25*y + offset*offset + .0156 - edge*edge
        crescent = mask*np.clip(limb*6., 0., 1.)
        first += crescent*(.22 + .62*fresnel)
        third = .61*third + .50*crescent*_glow(limb, .085)
        shine += .52*mask*_glow(limb, .009)*np.clip(-x + .42*y, 0., 1.)
    elif not quiet and signature == "zero-two":
        # Paired red arcs and a split reflection on the outer lens.
        slit = np.clip((abs(x)-.17)*6, 0., 1.)*np.clip((abs(y)-.24)*5, 0., 1.)
        first += 1.32*slit*_glow(d-.075, .012)
        third += .74*slit*_glow(d-.104, .005)
        shine *= .67
    elif not quiet and signature == "pitch-black":
        # A silver edge on smoked glass. Keep empty pixels exactly black.
        first *= .66
        second *= .66
        third *= .66
        shine *= .65
    base = bytes.fromhex(bg.lstrip("#"))
    pastel = sum(base) > 450
    colors = _emission(weights, rose, spectrum, signature)
    out = np.empty((n, n, 3), np.uint8)
    for i, (one, two, three) in enumerate(zip(*colors)):
        light = (one*first + two*second + three*third + shine)
        # Exponential exposure leaves headroom for very bright highlights.
        weight = 1. - np.exp(-1.3*light)
        if signature == "pitch-black":
            weight = np.maximum(0., (weight-.057)*1.06)
        if pastel:
            foundation = base[i] * (1-mask*.94)
            weight *= mask
        else:
            foundation = base[i]
        out[:, :, i] = np.clip(.5+foundation+(255.-foundation)*weight*fade, 0, 255)
        if signature == "pitch-black":
            out[:, :, 1:] = out[:, :, :1]
            break
    image = Image.fromarray(out)
    if n != side:
        image = image.resize((side, side), Image.Resampling.BICUBIC)
    return image


@lru_cache(maxsize=6)
def _instrument(width, side, tone, rose, spectrum, daylight, signature):
    """One antialiased navigation reticle per layout, outside the moving glass."""
    from PIL import ImageDraw

    palette = _colors(tone, rose, spectrum, signature)
    scale = 3
    plate = Image.new("RGBA", (width*scale, side*scale))
    draw = ImageDraw.Draw(plate)
    cx, cy = width*scale*.5, side*scale*.5
    rx = cy*.942
    if signature == "pitch-black":
        # Sparse index marks carry the silhouette out into negative space.
        for i in range(48):
            angle = i*tau/48
            dx, dy = cos(angle), sin(angle)
            reach = rx + (14 if i%6 == 0 else 5)
            draw.line((cx+rx*dx, cy+rx*dy, cx+reach*dx, cy+reach*dy),
                      (216, 216, 216, 125 if i%6 == 0 else 72), 3)
        return plate.resize((width, side), Image.Resampling.LANCZOS)
    for sign in (-1, 1):
        tint = palette[0 if sign < 0 else 2]
        ink = tuple(int(140*c if daylight else 85+170*c) for c in tint)
        # Recessed arcs with calibrated divisions. Leave a gap across
        # the tilted equator so the bright orbital plane can pass through.
        for top in (-1, 1):
            base = 180 if sign < 0 else 0
            direction = sign*top
            start, end = sorted((base+direction*29, base+direction*65))
            draw.arc((cx-rx, cy-rx, cx+rx, cy+rx), start, end, (*ink, 103), 2)
            for i in range(13):
                angle = (start+3*i)*tau/360
                dx, dy = cos(angle), sin(angle)
                a, b = rx+4, rx+(17 if i%4 == 0 else 9)
                draw.line((cx+a*dx, cy+a*dy, cx+b*dx, cy+b*dy), (*ink, 118), 3)
            if width/side < 1.2:
                continue
            if signature == "moonlight":
                # Small lunar phases at the corners and paired fine arcs.
                outer = rx*1.033
                draw.arc((cx-outer, cy-outer, cx+outer, cy+outer),
                         start+3, end-3, (249, 217, 153, 152), 2)
                x, y = cx+sign*(cx-55), cy+top*(cy-55)
                draw.ellipse((x-16, y-16, x+16, y+16), (255, 224, 168, 219))
                draw.ellipse((x-11, y-20, x+20, y+11), (0, 0, 0, 0))
                draw.line((x-sign*29, y, x-sign*54, y), (*ink, 126), 2)
                continue
            if signature == "zero-two":
                # Two nested registration chevrons flank the rotating arcs.
                x, y = cx+sign*(cx-31), cy+top*(cy-37)
                for gap in (0, 18):
                    off = x-sign*gap
                    draw.line([(off-sign*27, y), (off, y-top*35),
                               (off, y-top*63)], (255, 71, 102, 190), 6)
                draw.line((x-sign*67, y, x-sign*97, y), (91, 255, 216, 180), 4)
                continue
            # The same clipped corners and short index bars as the opening.
            x, y = cx + (cx-19)*sign, cy + (cy-30)*top
            draw.line([(x-sign*63, y), (x-sign*12, y), (x, y-top*12),
                       (x, y-top*49)], (*ink, 103), 3)
            draw.line((x-sign*87, y, x-sign*70, y), (*ink, 187), 4)
            for i in range(3):
                yy = y - top*(72+13*i)
                draw.line((x, yy, x-sign*8, yy), (*ink, 80), 3)
    star = (255, 173, 178) if signature == "zero-two" else (181, 216, 255)
    rng = np.random.default_rng(706)
    for x, y, power in rng.random((width*side//790, 3)):
        x, y = x*cx*2, y*cy*2
        if (x-cx)**2 + (y-cy)**2 < cy*cy:
            continue
        r = 1 + power**3
        draw.ellipse((x-r, y-r, x+r, y+r), (*star, int(47+128*power)))
        if power > .975:
            draw.line((x-7, y, x+7, y), (197, 234, 255, 140), 2)
            draw.line((x, y-8, x, y+8), (197, 234, 255, 140), 2)
    return plate.resize((width, side), Image.Resampling.LANCZOS)


def instrument(image, mode, rose, spectrum=(), signature=""):
    if image.height >= 128 and mode not in ("idle", "offline", "error"):
        # Keep the calibration plate fixed through changes in input energy.
        plate = _instrument(*image.size, mode, rose, spectrum, sum(image.getpixel((0, 0))) > 450, signature)
        image.paste(plate, mask=plate)
    return image


def orbit(image, bg, mode, t, energy, ratio, rose=False, spectrum=(), signature="", weights=()):
    """Extend the square glass into the available horizontal space."""
    side = image.height
    width = int(side*ratio)
    pad = (width-side)//2
    result = Image.new("RGB", (width, side), bg)
    result.paste(image, (pad, 0))
    if mode in ("idle", "offline", "error") or pad < side*.067:
        return result
    # A tilted equatorial plane. Only sample a narrow band around each
    # ellipse, with a soft falloff where it passes in front of the glass.
    out = np.array(result)
    # Only incoming audio opens the orbit wider. Never use the mic
    # to represent the output during a reply.
    weights = weights or ((mode, 1.),)
    amp = min(1., max(0., energy)) * dict(weights).get("hear", 0.)
    extent = min(1.34+.065*amp, ratio-.075)
    h = .26 + .049*cos(t*.58) + .048*amp
    tilt = -.23 + .084*sin(t*.59)
    if signature == "moonlight":
        tilt -= .115
        h += .066
    elif signature == "zero-two":
        tilt = .29 + .061*sin(t*.59)
        h *= .74
    elif signature == "pitch-black":
        tilt = .034*sin(t*.59)
        h *= .68
    x = (np.arange(width, dtype=np.float32)+.5-width*.5)*(2/side)
    u = x/extent
    v = np.sqrt(np.clip(1-u*u, 0, 1))
    offset = np.arange(-12, 13)[:, None]
    col = np.arange(width)
    colors = _emission(weights, rose, spectrum, signature)
    daylight = sum(bytes.fromhex(bg.lstrip("#"))) > 450
    for face in (-1, 1):
        depth = face*v
        y = x*tilt + h*depth
        py = side*.5*(1+y)
        iy = np.clip(np.floor(py).astype(int) + offset, 0, side-1)
        angle = np.arctan2(depth, u)
        dist = (iy.astype(np.float32)+.5-py)*2/side
        visibility = np.clip((x*x+y*y-.65)*12,0,1)
        if face == 1:
            visibility = .30+.70*visibility
        visibility *= np.clip((1-abs(u))*20, 0, 1)
        head = np.maximum(0, np.cos(2*angle-t*1.05))**18
        strength = (.36+.94*head)*visibility
        light = (.98*_glow(dist, .0048) + .18*_glow(dist, .026)
                 + .29*_glow(dist-.03*depth, .0035))*strength
        if signature == "zero-two":
            light += .68*_glow(dist+.042*depth, .007)*strength
        elif signature == "pitch-black":
            light = _glow(dist, .005)*strength
        for c in range(3):
            tone = (.5-.5*u)*colors[0][c] + (.5+.5*u)*colors[2][c]
            src = out[iy, col, c]
            if daylight:
                # Subtractive ink on porcelain backgrounds, luminous glass
                # where the ring crosses the dark interior.
                delta = np.where(src > 190, 116*tone-src, (255.-src)*(tone+.36*head))
                out[iy, col, c] = np.clip(src + delta*np.minimum(light, 1), 0, 255)
            else:
                out[iy, col, c] = src + (255-src)*np.clip(light*(tone+.36*head), 0, 1)
    return Image.fromarray(out)
