"""Braille moon — the living presence at the center of the new UI.

Every terminal cell is a 2x4 braille dot grid (Unicode 0x2800 block), so
the moon is rasterized at double horizontal / quadruple vertical
resolution. One disc, rendered with:

    phase       IDLE gibbous -> THINKING half -> SPEAKING full
    breathing   slow radius oscillation (a living thing at rest)
    audio rim   the silhouette displaces with FFT bands while speaking
    wake ripple an expanding ring hollows the disc as it passes
    maria       coherent-noise mottling on the lit surface
    halo        a sparse dim ring of dust around the disc

No boxes, no scanlines, no particles-for-particles'-sake. The moon IS
the interface; everything else is negative space.
"""
import datetime
import math

from ..cockpit.field import NOISE
from ..cockpit.state import State

# braille dot offsets: bit -> (dx, dy) within a cell
_DOTS = ((0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (0, 3), (1, 3))
# terminal cells are ~1:2 (w:h); squashes y so circles read as circles
ASPECT = 0.5

# ── real lunar phase ─────────────────────────────────────────────────
_SYNODIC = 29.53058867                       # days, new moon -> new moon
_NEW_MOON_EPOCH = datetime.datetime(
    2000, 1, 6, 18, 14, tzinfo=datetime.timezone.utc)


def lunar_phase(now=None):
    """Tonight's real moon. Returns (illumination 0..1, waxing bool).

    illumination 0 = new moon, 1 = full. waxing = growing toward full
    (right side lit in the northern hemisphere); waning flips it.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    days = (now - _NEW_MOON_EPOCH).total_seconds() / 86400.0
    frac = (days % _SYNODIC) / _SYNODIC      # 0 = new, 0.5 = full
    illum = (1.0 - math.cos(2 * math.pi * frac)) / 2.0
    return illum, frac < 0.5


def phase_name(now=None):
    """Human name for tonight's moon, e.g. 'waxing gibbous'."""
    illum, waxing = lunar_phase(now)
    if illum < 0.03:
        return "new moon"
    if illum > 0.97:
        return "full moon"
    if illum < 0.47:
        return "waxing crescent" if waxing else "waning crescent"
    if illum < 0.53:
        return "first quarter" if waxing else "last quarter"
    return "waxing gibbous" if waxing else "waning gibbous"


class DotBuffer:
    """A grid of braille cells, addressed per-dot with brightness levels."""

    __slots__ = ("cols", "rows", "dots", "lvl")

    def __init__(self, cols, rows):
        self.cols = max(1, cols)
        self.rows = max(1, rows)
        self.dots = [[0] * self.cols for _ in range(self.rows)]
        self.lvl = [[0] * self.cols for _ in range(self.rows)]

    def put(self, dx, dy, level):
        """Set one dot (dot-space coords) to a brightness level 1..4."""
        cx, cy = dx >> 1, dy >> 2
        if not (0 <= cx < self.cols and 0 <= cy < self.rows):
            return
        bit = 1 << _DOTS.index((dx & 1, dy & 3))
        self.dots[cy][cx] |= bit
        if level > self.lvl[cy][cx]:
            self.lvl[cy][cx] = level

    def cells(self):
        """Yield (x, y, char, level) for every non-empty cell."""
        for y in range(self.rows):
            row_d, row_l = self.dots[y], self.lvl[y]
            for x in range(self.cols):
                if row_d[x]:
                    yield x, y, chr(0x2800 + row_d[x]), row_l[x]


class Moon:
    """Renders the living moon into a DotBuffer each frame."""

    def render(self, buf, state, t, energy, spectrum, pulse, persona_speed=0.8,
               birth=1.0, persona=None, listening_energy=0.0, real_cover=None):
        dw = buf.cols * 2
        dh = buf.rows * 4
        cx, cy = dw / 2.0, dh / 2.0
        # radius in dot units, aspect-corrected so the disc is round.
        # Scaled by the Moon's REAL apparent size (distance from Earth):
        # perigee she swells, apogee she shrinks. size_scale ~0.86..1.14.
        from .moonpos import size_scale
        R = min(dw * 0.5, dh * ASPECT * 0.5) * 0.72 * size_scale()

        # ── breathing: a living thing at rest ──
        breathe = 1.0 + 0.018 * math.sin(t * 0.9)
        # state posture
        if state == State.LISTENING:
            breathe *= 0.965                      # leans in, attentive
        elif state == State.SPEAKING:
            breathe *= 1.0 + energy * 0.05        # projects with the voice
        R *= breathe
        R *= max(0.2, min(1.0, birth))            # fade-in on boot

        # ── phase: tonight's REAL moon, gently bent by state ──
        # illumination 0=new 1=full; waxing lights the right limb,
        # waning lights the left (northern hemisphere).
        illum, waxing = lunar_phase()
        bend = {State.SPEAKING: 0.12, State.LISTENING: 0.05,
                State.THINKING: 0.0, State.BUILDING: 0.02,
                State.ERROR: -0.25, State.PAUSED: -0.15}.get(state, 0.0)
        phase = max(0.03, min(1.0, illum + bend))
        # THINKING: the terminator slowly sweeps while reasoning
        if state == State.THINKING:
            phase = max(0.03, min(1.0, phase + 0.10 * math.sin(t * 1.4)))
        sign = 1.0 if waxing else -1.0           # which limb faces the sun
        # terminator sweeps from +R (new, nothing lit) to -R (full, all lit)
        term_x = (1.0 - 2.0 * phase) * R         # lit where sign*nx >= term_x

        # ── audio-reactive rim: 16 bands around the silhouette ──
        n_bands = max(1, len(spectrum))

        # ── cloud cover: the REAL sky over Jaipur when known, else noise ──
        # Real cover (open-meteo) drives how much of the face is veiled;
        # a coherent drifting field gives the clouds their texture. Offline,
        # a slow noise gate keeps the sky mostly clear with passing banks.
        if real_cover is not None:
            cloud_cover = max(0.0, min(1.0, real_cover * 1.15))
        else:
            cover_raw = NOISE.noise2(t * 0.02, 5.5)
            cloud_cover = max(0.0, (cover_raw - 0.62)) / 0.38

        # ── wake ripple state ──
        pr = pa = None
        if pulse:
            pr, pa = pulse

        # rasterize the disc
        max_dy = int(R / ASPECT) + 3
        max_dx = int(R) + 3
        iy0, iy1 = int(cy - max_dy), int(cy + max_dy)
        ix0, ix1 = int(cx - max_dx), int(cx + max_dx)
        for dy in range(max(0, iy0), min(dh, iy1 + 1)):
            ny = (dy - cy) * ASPECT               # aspect-corrected y
            for dx in range(max(0, ix0), min(dw, ix1 + 1)):
                nx = dx - cx
                d = math.hypot(nx, ny)
                if d > R * 1.02:
                    continue
                # rim displacement from the audio spectrum (SPEAKING)
                rr = R
                if spectrum and state == State.SPEAKING:
                    ang = math.atan2(ny, nx)
                    bi = int((ang + math.pi) / (2 * math.pi) * n_bands) % n_bands
                    rr += spectrum[bi] * R * 0.09
                if d > rr:
                    continue                      # outside the silhouette
                # wake ripple: a hollow ring expanding outward
                if pr is not None:
                    ring_r = pr * R * 1.7
                    if abs(d - ring_r) < R * 0.09:
                        continue                  # the ripple passes through
                # lit side of the terminator? (sign flips for waning)
                if sign * nx < term_x:
                    if d > rr * 0.965:            # dark limb edge still shows
                        buf.put(dx, dy, 1)
                        continue
                    # ── earthshine: the dark side faintly glows with light
                    # reflected from Earth. Strongest at crescent (Earth is
                    # nearly full as seen from the Moon), gone near full. ──
                    es = (1.0 - phase) * 0.9      # 0 at full, ~0.9 at new
                    if es > 0.12:
                        n = NOISE.fbm(nx * 0.09, ny * 0.09, t * 0.05, octaves=2)
                        eb = es * (0.55 + 0.45 * n) * birth
                        if eb > 0.30:
                            buf.put(dx, dy, 1)
                    continue
                # ── lit surface: maria mottling + center glow ──
                n = NOISE.fbm(nx * 0.09, ny * 0.09, t * 0.05, octaves=2)
                b = 0.60 + 0.40 * (1.0 - d / rr)          # brighter mid-disc
                b *= 0.78 + 0.34 * n                       # maria
                if state == State.SPEAKING:
                    b += energy * 0.22
                if state == State.ERROR:
                    # brief instability: the surface flickers
                    b += (NOISE.noise3(nx * 0.4, ny * 0.4, t * 6.0) - 0.5) * 0.5
                # ── cloud veil: a drifting bank dims the lit face ──
                if cloud_cover > 0.0:
                    cl = NOISE.fbm(nx * 0.05 + t * 0.35, ny * 0.05, 0.0, octaves=2)
                    veil = max(0.0, (cl - 0.45)) / 0.55 * cloud_cover
                    b *= 1.0 - veil * 0.75
                b *= birth
                lvl = 4 if b > 0.86 else (3 if b > 0.62 else 2)
                buf.put(dx, dy, lvl)

        # ── halo: sparse dust ring, only some of it lit ──
        halo_r = R * 1.16
        step = 5 if state in (State.SPEAKING, State.LISTENING) else 7
        for a in range(0, 360, step):
            th = math.radians(a) + t * 0.05 * persona_speed
            if NOISE.noise2(a * 0.31, t * 0.22) < 0.52:
                continue                          # only some grains lit
            hx = int(cx + math.cos(th) * halo_r)
            hy = int(cy + math.sin(th) * halo_r / ASPECT)
            if 0 <= hx < dw and 0 <= hy < dh:
                buf.put(hx, hy, 1)

        # ── ripple front glow (the wake ring's leading edge) ──
        if pr is not None and pa is not None:
            ring_r = pr * R * 1.7
            lvl = 3 if pa > 0.5 else 2
            for a in range(0, 360, 9):
                th = math.radians(a)
                hx = int(cx + math.cos(th) * ring_r)
                hy = int(cy + math.sin(th) * ring_r / ASPECT)
                if 0 <= hx < dw and 0 <= hy < dh:
                    buf.put(hx, hy, lvl)

        # ── starfield: the REAL sky over Jaipur at this moment ──
        # Bright naked-eye stars at their true azimuth/altitude, projected
        # onto the sky around the moon (az -> x, alt -> y). Stars never
        # fall on the disc or halo — the moon owns her sky. A few faint
        # noise stars fill the gaps so the sky isn't empty.
        #
        # Daylight: stars fade as the sky brightens — the real sky thins
        # brightest-first through twilight. The moon herself stays (a
        # daytime moon is real), but her stars do not.
        from .stars import visible_stars, asterism_segments
        from .planets import visible_planets
        from .moonpos import sky_darkness
        dark = sky_darkness()
        # limiting magnitude: full night shows mag 2.5; bright twilight
        # only Sirius-class (mag < -0.3)
        mag_limit = -1.5 + dark * 4.0
        clear_r = R * 1.28

        def _proj(az, alt):
            return (az / 360.0) * dw, dh * (1.0 - alt / 90.0) * 0.92

        # asterism lines first (under the stars): faint connective tissue.
        # Only in a properly dark sky — you never see them in twilight.
        if dark > 0.7:
            for az1, alt1, az2, alt2 in asterism_segments():
                x1, y1 = _proj(az1, alt1)
                x2, y2 = _proj(az2, alt2)
                dist = math.hypot(x2 - x1, (y2 - y1) * ASPECT)
                steps = max(2, int(dist / 3.0))
                for k in range(1, steps):
                    f = k / steps
                    lx = x1 + (x2 - x1) * f
                    ly = y1 + (y2 - y1) * f
                    if math.hypot(lx - cx, (ly - cy) * ASPECT) < clear_r:
                        continue                  # lines never cross her sky
                    buf.put(int(lx), int(ly), 1)

        for name, az, alt, mag in visible_stars():
            if mag > mag_limit:
                continue                          # washed out by daylight
            sx, sy = _proj(az, alt)
            if math.hypot(sx - cx, (sy - cy) * ASPECT) < clear_r:
                continue                          # keep the moon's sky clear
            tw = NOISE.noise2(az * 0.13, t * 0.4 * persona_speed)
            lvl = 3 if mag < 0.5 else 2           # brightest stars glow
            if tw < 0.35:
                lvl = max(1, lvl - 1)             # gentle twinkle
            buf.put(int(sx), int(sy), lvl)

        # ── planets: the wanderers, steady (they don't twinkle).
        # Bright enough to survive deep twilight — Venus is a daytime
        # legend. They fade only when the sky is fully bright.
        if dark > 0.15:
            for name, az, alt, mag in visible_planets():
                if mag > mag_limit + 1.0:
                    continue                      # planets last to go
                sx, sy = _proj(az, alt)
                if math.hypot(sx - cx, (sy - cy) * ASPECT) < clear_r:
                    continue
                lvl = 4 if mag < -1.0 else 3          # Venus/Jupiter blaze
                buf.put(int(sx), int(sy), lvl)
                buf.put(int(sx) + 1, int(sy), max(1, lvl - 2))   # a touch of width
        # faint background stars (the unseen multitude) — night only
        if dark > 0.5:
            n_faint = max(4, (dw * dh) // 400)
            for i in range(n_faint):
                sx = NOISE.noise2(i * 12.9898, 78.233) * dw
                sy = NOISE.noise2(i * 39.3468, 11.135) * dh
                if math.hypot(sx - cx, (sy - cy) * ASPECT) < clear_r:
                    continue
                tw = NOISE.noise2(i * 7.77, t * 0.35 * persona_speed)
                if tw < 0.68:
                    continue
                buf.put(int(sx), int(sy), 1)

        # ── shooting stars: rare streaks across the negative space ──
        # Deterministic schedule from the window index: one meteor every
        # ~14-26s, lasting ~0.7s. Bright head, fading tail, never crosses
        # the moon's sky. Night only — you can't see meteors in daylight.
        win_i = int(t / 18.0)
        seed = NOISE.noise2(win_i * 3.71, 91.17)
        if dark > 0.6 and seed > 0.42:            # ~58% of windows get one
            life = 0.7
            local = t - win_i * 18.0
            delay = 2.0 + seed * 9.0              # when in the window it fires
            p = (local - delay) / life
            if 0.0 <= p <= 1.0:
                # start point + direction from the window seed
                x0 = NOISE.noise2(win_i * 5.13, 17.7) * dw
                y0 = NOISE.noise2(win_i * 8.91, 43.3) * dh * 0.5  # upper sky
                ang = math.radians(20 + NOISE.noise2(win_i * 2.2, 66.6) * 40)
                dxm, dym = math.cos(ang), math.sin(ang)
                speed = dw * 0.45                 # dots crossed over the life
                hx = x0 + dxm * speed * p
                hy = y0 + dym * speed * p * ASPECT
                tail = 7
                for k in range(tail):
                    tx = int(hx - dxm * k * 2.2)
                    ty = int(hy - dym * k * 2.2 * ASPECT)
                    if math.hypot(tx - cx, (ty - cy) * ASPECT) < clear_r:
                        continue                  # never cross her sky
                    lvl = 3 if k == 0 else (2 if k < 3 else 1)
                    if 0 <= tx < dw and 0 <= ty < dh:
                        buf.put(tx, ty, lvl)

        # ── listening ripples: while the user speaks, the rim answers ──
        # Small concentric arcs contract inward with mic energy — she is
        # paying attention. Only visible in LISTENING with real voice.
        if state == State.LISTENING and listening_energy > 0.12:
            n_arcs = 1 + int(listening_energy * 2.5)
            for k in range(n_arcs):
                # arcs contract toward the disc, phased by time
                prog = ((t * 1.1 * persona_speed + k * 0.33) % 1.0)
                arc_r = R * (1.30 - prog * 0.22)
                lvl = 2 if listening_energy > 0.4 else 1
                # only the upper hemisphere arcs (ears toward the voice)
                for a in range(200, 340, 12):
                    th = math.radians(a)
                    hx = int(cx + math.cos(th) * arc_r)
                    hy = int(cy + math.sin(th) * arc_r / ASPECT)
                    if 0 <= hx < dw and 0 <= hy < dh:
                        buf.put(hx, hy, lvl)

        # ── zero_two's horns: two arcs rising from the crown ──
        if persona is not None and str(persona).endswith("ZERO_TWO"):
            for sgn in (-1, 1):
                for k in range(9):
                    h = k / 8.0
                    hx = cx + sgn * (0.30 + h * 0.16) * R
                    hy = cy - (0.88 + h * 0.42) * R / ASPECT
                    if 0 <= int(hx) < dw and 0 <= int(hy) < dh:
                        buf.put(int(hx), int(hy), 3 if h < 0.5 else 2)
