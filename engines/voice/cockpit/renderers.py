"""Renderers — ASCII / WAVE / HOLO / CONSTRUCT over one pipeline.

    Scene -> Entity/Persona -> Visual Field -> [Renderer] -> Terminal

Every renderer rasterizes into a `Frame` (a cell buffer of glyph+level).
The app diffs consecutive frames and writes only changed cells to the
terminal (dirty-region rendering), which also yields the debug metrics
(changed cells, bytes/frame).

Color levels used across all renderers:
    0 empty · 1 dim · 2 mid · 3 bright · 4 accent(persona) · 5 alert
"""
import math
import random

from .field import NOISE
from .state import Mode, Persona, State

# Terminal cells are ~1:2 (width:height). Correct aspect by compressing y.
ASPECT = 0.5


# ── cell buffer ──────────────────────────────────────────────────────────
class Frame:
    """Glyph + level buffer with dirty-diff against the previous frame."""

    __slots__ = ("cols", "rows", "ch", "lv")

    def __init__(self, cols, rows):
        self.cols = max(1, cols)
        self.rows = max(1, rows)
        self.ch = [[" "] * self.cols for _ in range(self.rows)]
        self.lv = [[0] * self.cols for _ in range(self.rows)]

    def put(self, x, y, ch, level):
        if 0 <= x < self.cols and 0 <= y < self.rows and level > 0:
            # higher level wins so bright features are never buried
            if level >= self.lv[y][x]:
                self.ch[y][x] = ch
                self.lv[y][x] = level

    def line(self, x0, y0, x1, y1, ch, level):
        """Bresenham line in cell coordinates."""
        x0, y0, x1, y1 = int(x0), int(y0), int(x1), int(y1)
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        steps = 0
        limit = (self.cols + self.rows) * 2
        while steps < limit:
            self.put(x0, y0, ch, level)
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

    def diff(self, prev):
        """Yield (x, y, ch, level) for cells that changed vs prev."""
        if prev is None or prev.cols != self.cols or prev.rows != self.rows:
            for y in range(self.rows):
                for x in range(self.cols):
                    if self.lv[y][x]:
                        yield x, y, self.ch[y][x], self.lv[y][x]
            return
        for y in range(self.rows):
            row_ch, row_lv = self.ch[y], self.lv[y]
            p_ch, p_lv = prev.ch[y], prev.lv[y]
            for x in range(self.cols):
                if row_lv[x] != p_lv[x] or (row_lv[x] and row_ch[x] != p_ch[x]):
                    yield x, y, row_ch[x], row_lv[x]


# ── persona identity geometry (structure, not color) ────────────────────
# The face is a set of signed-distance primitives in normalized space
# (x in [-1,1], y in [-1,1] with ASPECT applied by callers). Identity
# features make each persona recognizable with the label hidden.

def _ell(x, y, cx, cy, rx, ry):
    return math.hypot((x - cx) / rx, (y - cy) / ry) - 1.0


class Identity:
    """Persona geometry: face SDF + extra features + motion character."""

    def __init__(self, persona):
        self.persona = persona
        self.horns = persona == Persona.ZERO_TWO
        self.halo = persona == Persona.MOONLIGHT
        # motion character
        if persona == Persona.ZERO_TWO:
            self.speed, self.sharp = 1.35, 1.0
        elif persona == Persona.MOONLIGHT:
            self.speed, self.sharp = 0.8, 0.35
        else:
            self.speed, self.sharp = 1.0, 0.5

    def face_sdf(self, x, y):
        """Negative inside the head silhouette."""
        head = _ell(x, y, 0.0, -0.05, 0.58, 0.66)
        if self.horns:
            # two horn cones rising from the crown — zero_two's signature
            for sgn in (-1, 1):
                hx = x - sgn * 0.34
                horn = abs(hx) * 2.6 + (y + 0.62) * 1.15
                if y < -0.30 and horn < 0.42:
                    head = min(head, -0.05)
        return head

    def eyes(self):
        """Eye centers + radii (high-priority features)."""
        return [(-0.22, -0.12, 0.10), (0.22, -0.12, 0.10)]

    def mouth(self):
        return (0.0, 0.22, 0.16)

    def eye_sdf(self, x, y):
        best = 1.0
        for cx, cy, r in self.eyes():
            best = min(best, _ell(x, y, cx, cy, r, r * 0.7))
        return best

    def mouth_sdf(self, x, y):
        mx, my, mr = self.mouth()
        return _ell(x, y, mx, my, mr, mr * 0.45)

    def features_sdf(self, x, y):
        """Negative inside eyes/mouth (drawn with priority brightness)."""
        return min(self.eye_sdf(x, y), self.mouth_sdf(x, y))


# The entity occupies this fraction of the viewport radius. The rest is
# INTENTIONAL NEGATIVE SPACE — the core must read as one object floating
# in a quiet field, not a mask filling the panel. All four renderers share
# this scale so mode switches feel like changing the material of the SAME
# object, not swapping demos.
ENTITY_SCALE = 0.80


# ── base renderer ────────────────────────────────────────────────────────
class BaseRenderer:
    name = "base"

    def __init__(self):
        self._rng = random.Random(7)

    def render(self, frame, scene, identity, field, budget, state, t):
        raise NotImplementedError

    # shared: project normalized coords into a viewport rect
    @staticmethod
    def _map(x, y, vx, vy, vw, vh, scale=1.0):
        cx, cy = vx + vw / 2, vy + vh / 2
        r = min(vw, vh / ASPECT) * 0.5 * scale
        return int(cx + x * r), int(cy + y * r * ASPECT)

    # shared: expanding wake-pulse ring (drawn by every mode so a wake
    # reads identically in ASCII/WAVE/HOLO)
    @staticmethod
    def _pulse_ring(frame, field, vx, vy, vw, vh):
        p = field.pulse()
        if not p:
            return
        radius, alpha = p
        cx, cy = vx + vw / 2, vy + vh / 2
        R = min(vw, vh / ASPECT) * 0.5 * radius
        lvl = 4 if alpha > 0.6 else (3 if alpha > 0.3 else 2)
        glyph = "○" if alpha > 0.5 else "·"
        # sparse ring: every 8° so it reads as a ripple, not a solid circle
        for a in range(0, 360, 8):
            th = math.radians(a)
            x = int(cx + math.cos(th) * R)
            y = int(cy + math.sin(th) * R * ASPECT)
            frame.put(x, y, glyph, lvl)

    # shared: lifelike eye blink — a brief close every few seconds.
    # Deterministic from field time so it's coherent, not random flicker.
    @staticmethod
    def _blinking(t, identity):
        # blink cycle: ~every 3.4s (persona-paced), eyes closed for ~0.14s
        period = 3.4 / max(0.5, identity.speed)
        phase = t % period
        return phase < 0.14


# ── ASCII mode ───────────────────────────────────────────────────────────
# Structural/luminance mapping: glyph chosen from a tone ramp by field
# density, features (eyes/mouth) preserved with priority bright glyphs.
RAMP = " .:-=+*#%@"


class AsciiRenderer(BaseRenderer):
    name = "ASCII"

    def render(self, frame, scene, identity, field, budget, state, t):
        vx, vy, vw, vh = self._viewport(frame)
        step = budget.resolution
        # half-radius of the viewport in cells (aspect-corrected)
        R = min(vw, vh / ASPECT) * 0.5
        # state-driven radial scale: LISTENING contracts, SPEAKING expands
        sc = field.radial_scale(state)
        jit = field.rim_jitter(state)
        for gy in range(vy, vy + vh, step):
            for gx in range(vx, vx + vw, step):
                # normalized coords; divide by ENTITY_SCALE so the entity
                # occupies ~80% of the radius and the rest is negative space
                nx = (gx - (vx + vw / 2)) / (R * ENTITY_SCALE * sc)
                ny = (gy - (vy + vh / 2)) / (R * ASPECT * ENTITY_SCALE * sc)
                # ERROR: coherent rim shake (controlled, not horror-corruption)
                if jit > 0.4:
                    nx += (NOISE.noise2(gy * 0.35, t * 3.0) - 0.5) * 0.05 * jit
                head = identity.face_sdf(nx, ny)
                if head > 0.14:
                    continue                       # outside: clean negative space
                # ── features first (highest priority, always readable) ──
                eye = identity.eye_sdf(nx, ny)
                mouth = identity.mouth_sdf(nx, ny)
                if eye < -0.30:
                    # periodic blink: eyes close to a line briefly (alive)
                    if self._blinking(t, identity):
                        if abs(ny + 0.12) < 0.045:
                            frame.put(gx, gy, "─", 3)
                        continue
                    frame.put(gx, gy, "@", 4)
                    continue
                if mouth < -0.30:
                    # mouth opens with audio energy while speaking
                    if state == State.SPEAKING:
                        glyph = "O" if field.energy > 0.45 else ("o" if field.energy > 0.18 else "=")
                        frame.put(gx, gy, glyph, 4 if field.energy > 0.45 else 3)
                    else:
                        frame.put(gx, gy, "=", 3)
                    continue
                # ── crisp silhouette rim (1 cell wide) ──
                if abs(head) <= 0.07:
                    frame.put(gx, gy, "+", 3)
                    continue
                # ── interior: SPARSE structural shading, not a solid fill ──
                if head < 0:
                    d = field.scalar(nx * 1.4, ny * 1.4, state, scale=1.0)
                    # brighter toward the rim so the form reads as volume
                    edge = max(0.0, min(1.0, -head * 1.6))
                    lum = d * 0.45 + edge * 0.55
                    # threshold -> intentional holes / negative space inside
                    if lum < 0.34:
                        continue
                    idx = int(lum * (len(RAMP) - 1))
                    glyph = RAMP[max(2, idx)]
                    level = 3 if lum > 0.70 else 2
                    frame.put(gx, gy, glyph, level)
        # halo (moonlight): a faint, sparse arc — never competes with the core
        if identity.halo:
            self._halo(frame, identity, field, state, vx, vy, vw, vh, t)
        # wake pulse ripple
        self._pulse_ring(frame, field, vx, vy, vw, vh)

    def _halo(self, frame, identity, field, state, vx, vy, vw, vh, t):
        cx, cy = vx + vw / 2, vy + vh / 2
        R = min(vw, vh / ASPECT) * 0.5
        r = R * ENTITY_SCALE * 1.12
        for a in range(0, 360, 10):                 # sparse: every 10°
            th = math.radians(a) + t * 0.12 * identity.speed
            x = cx + math.cos(th) * r
            y = cy + math.sin(th) * r * ASPECT - vh * 0.05
            if NOISE.noise2(a * 0.13, t * 0.4) > 0.55:   # only some lit
                frame.put(int(x), int(y), "·", 1)

    @staticmethod
    def _viewport(frame):
        # centered viewport with breathing room around the entity
        vw = int(frame.cols * 0.80)
        vh = int(frame.rows * 0.84)
        vx = (frame.cols - vw) // 2
        vy = (frame.rows - vh) // 2
        return vx, vy, vw, vh


# ── WAVE mode ────────────────────────────────────────────────────────────
# Five wave classes (per the audit): PRIMARY silhouette, STRUCTURAL face,
# DETAIL eyes/mouth, ATMOSPHERIC surround, PARTICLE field. Filaments are
# polylines advected through the coherent flow field — curved, diagonal,
# varying in amplitude/brightness/length, depth-ordered. NOT scanlines.

class WaveRenderer(BaseRenderer):
    name = "WAVE"

    def render(self, frame, scene, identity, field, budget, state, t):
        vx, vy, vw, vh = self._viewport(frame)
        R = min(vw, vh / ASPECT) * 0.5
        # ── silhouette-following contour filaments ──
        # Each filament traces a level-set of the face SDF, so the waves
        # wrap the entity and it stays recognizable while they move.
        n_contours = max(4, budget.waves)
        for i in range(n_contours):
            frac = (i + 0.5) / n_contours
            # level from just inside the rim out past the silhouette
            level = -0.55 + frac * 0.95          # -0.55 .. +0.40
            depth = 1.0 - abs(level) * 0.6       # near-rim = brighter
            # each contour owns an FFT band -> dances to its own frequency
            band = field.band(i, n_contours)
            self._contour(frame, identity, field, budget, state, t,
                          level, depth, i, band, vx, vy, vw, vh, R)
        # ── a few free diagonal filaments for motion (NOT horizontal) ──
        n_free = max(2, budget.waves // 3)
        for i in range(n_free):
            self._free_filament(frame, identity, field, budget, state, t,
                                i, vx, vy, vw, vh, R)
        # particles disabled until the wave structure reads well (brief:
        # "do not add more particles until the underlying structure is good")
        # wake pulse ripple
        self._pulse_ring(frame, field, vx, vy, vw, vh)

    def _contour(self, frame, identity, field, budget, state, t,
                 level, depth, seed, band, vx, vy, vw, vh, R):
        """Trace one level-set of the face SDF as a curved filament.

        `band` is this contour's FFT band value (0..1) — it modulates the
        undulation amplitude and brightness so each contour dances to its
        own frequency range.
        """
        rng = random.Random(seed * 7919 + 13)
        # start angle around the entity; march along the contour
        a0 = rng.random() * math.pi * 2
        steps = 60
        phase = rng.random() * math.pi * 2
        freq = 1.2 + rng.random() * 1.6
        spd = identity.speed
        # brightness by depth + state + audio band
        base = 3 if depth > 0.7 else (2 if depth > 0.4 else 1)
        if state == State.SPEAKING:
            base = min(4, base + 1)
        if band > 0.55:
            base = min(4, base + 1)              # hot band -> brighter filament
        px = py = None
        drawn = 0
        max_draw = int(steps * (0.5 + depth * 0.5))   # variable length
        for s in range(steps):
            if drawn >= max_draw:
                break
            a = a0 + s * 0.11
            # base radius for this level (approx inverse of the SDF)
            rad = self._radius_for(identity, level, a)
            if rad is None:
                px = py = None
                continue
            # coherent undulation: displace along the normal, not per-frame jitter
            wob = math.sin(s * 0.5 * freq + phase + t * 1.6 * spd)
            wob *= 0.05 * (1.0 + field.energy * 1.8 + band * 1.6)
            # state-driven radial response: whole contour breathes with state
            sc = field.radial_scale(state)
            rad = rad * (1.0 + wob) * sc
            x = math.cos(a) * rad
            y = math.sin(a) * rad
            sx, sy = self._map(x, y, vx, vy, vw, vh, scale=ENTITY_SCALE)
            if px is not None and py is not None and abs(sx - px) + abs(sy - py) <= 3:
                glyph = "·" if base <= 1 else ("~" if base == 2 else "≈")
                frame.line(px, py, sx, sy, glyph, base)
                drawn += 1
            px, py = sx, sy

    def _radius_for(self, identity, level, angle):
        """Approximate radius where face_sdf == level along `angle`."""
        # march outward from center until we cross the level
        prev = None
        for r in [k * 0.04 for k in range(1, 40)]:
            x = math.cos(angle) * r
            y = math.sin(angle) * r
            v = identity.face_sdf(x, y)
            if prev is not None and (prev - level) * (v - level) <= 0:
                return r
            prev = v
        return None

    def _free_filament(self, frame, identity, field, budget, state, t,
                       seed, vx, vy, vw, vh, R):
        """A short diagonal filament drifting through the flow field."""
        rng = random.Random(seed * 104729 + 7)
        # seed on a ring around the entity, move diagonally (not horizontal)
        a0 = rng.random() * math.pi * 2
        x = math.cos(a0) * 1.1
        y = math.sin(a0) * 1.1
        bias = rng.random() * math.pi * 2          # diagonal bias direction
        phase = rng.random() * math.pi * 2
        px = py = None
        for s in range(26):
            ang = field.flow(x, y, state)
            # blend flow with a diagonal bias so paths aren't horizontal bars
            ang = ang * 0.5 + bias * 0.5
            perp = ang + math.pi / 2
            wave = math.sin(s * 0.5 + phase + t * 1.4 * identity.speed)
            x += math.cos(ang) * 0.05 + math.cos(perp) * wave * 0.02
            y += math.sin(ang) * 0.05 + math.sin(perp) * wave * 0.02
            if abs(x) > 1.5 or abs(y) > 1.5:
                break
            sx, sy = self._map(x, y, vx, vy, vw, vh, scale=ENTITY_SCALE)
            if px is not None:
                frame.line(px, py, sx, sy, "·", 1)
            px, py = sx, sy

    @staticmethod
    def _viewport(frame):
        vw = int(frame.cols * 0.84)
        vh = int(frame.rows * 0.86)
        vx = (frame.cols - vw) // 2
        vy = (frame.rows - vh) // 2
        return vx, vy, vw, vh


# ── HOLO mode ────────────────────────────────────────────────────────────
# Semantic 3D-ish point field. Entity forms map to 3D point clouds; the
# sphere is a primitive, not the identity. Depth -> brightness/size,
# surface flow via coherent noise, subtle orbital field.

class HoloRenderer(BaseRenderer):
    name = "HOLO"

    def render(self, frame, scene, identity, field, budget, state, t):
        vx, vy, vw, vh = self._viewport(frame)
        cx, cy = vx + vw / 2, vy + vh / 2
        # ENTITY_SCALE keeps the object the same apparent size across modes
        R = min(vw, vh / ASPECT) * 0.5 * ENTITY_SCALE * 0.85
        R *= field.radial_scale(state)          # state breathes the hologram
        rot = scene.camera["rot"] + t * 0.35 * identity.speed
        zoom = scene.camera["zoom"]
        ents = scene.visible_entities() or []
        # collect points from all entities, depth-sort, then draw far->near
        pts = []
        for e in ents:
            pts.extend(self._entity_points(e, identity, budget, t))
        # orbital field: a sparse ring of satellites (subtle, budget-gated)
        if budget.effects > 0.5:
            pts.extend(self._orbitals(identity, t, budget))
        pts.sort(key=lambda p: p[2])           # far (negative z) first
        cosr, sinr = math.cos(rot), math.sin(rot)
        f = 3.2                                   # perspective focal length
        for x, y, z, size, kind in pts:
            # rotate around Y axis
            rx = x * cosr + z * sinr
            rz = -x * sinr + z * cosr
            # surface flow: coherent displacement (subtle, budget-gated)
            if budget.effects > 0.3:
                fl = field.flow(x, y, state) * 0.02 * budget.effects
                rx += math.cos(fl) * 0.02
                y += math.sin(fl) * 0.02
            d = f / (f + rz * zoom)               # perspective
            sx = int(cx + rx * R * d * zoom)
            sy = int(cy + y * R * d * zoom * ASPECT)
            # front/back brightness from z
            front = (rz + 1.0) / 2.0              # 0 back .. 1 front
            lvl = 3 if front > 0.66 else (2 if front > 0.33 else 1)
            if kind == "feature":
                lvl = 4                            # eyes/horns: accent
            # soft size variation: near+large gets a bigger glyph
            glyph = "·"
            if size > 1.4 and front > 0.5:
                glyph = "∙"
            elif size > 2.2 and front > 0.7:
                glyph = "•"
            frame.put(sx, sy, glyph, lvl)
        # faint glow pass under the core (cheap, budget-gated)
        if budget.glow > 0.6:
            self._glow(frame, cx, cy, R, budget.glow)
        # wake pulse ripple
        self._pulse_ring(frame, field, vx, vy, vw, vh)

    def _entity_points(self, e, identity, budget, t):
        """Sample an entity's form into 3D points (x, y, z, size, kind).

        The 'core' form is a STRUCTURED hologram: latitude wireframe rings
        (clear 3D read) + persona identity features, not a uniform random
        sphere. Structure stays obvious even with all effects disabled.
        """
        pts = []
        rng = random.Random(hash(e.id) & 0xFFFF)
        form = e.form
        if form == "core":
            r = 0.62 * e.scale
            # ── latitude rings: structured wireframe, controlled density ──
            n_rings = 7
            for k in range(n_rings):
                ph = math.acos(1 - 2 * (k + 0.5) / n_rings)   # even spacing
                ring_r = math.sin(ph)
                yy = math.cos(ph) * 0.95
                n_pts = max(8, int(26 * ring_r))               # denser at equator
                for j in range(n_pts):
                    th = j / n_pts * math.pi * 2
                    x = r * ring_r * math.cos(th)
                    z = r * ring_r * math.sin(th)
                    pts.append((x + e.x, yy * r + e.y, z + e.z,
                                0.8 + ring_r, "body"))
            # ── one equator accent ring (brighter, defines the form) ──
            for j in range(30):
                th = j / 30 * math.pi * 2
                pts.append((r * math.cos(th) + e.x, e.y,
                            r * math.sin(th) + e.z, 1.8, "body"))
            pts.extend(self._identity_features(identity, e, rng))
        elif form == "head":
            r = 0.5 * e.scale
            for k in range(6):
                ph = math.acos(1 - 2 * (k + 0.5) / 6)
                ring_r = math.sin(ph)
                yy = math.cos(ph)
                for j in range(max(8, int(22 * ring_r))):
                    th = j / max(8, int(22 * ring_r)) * math.pi * 2
                    pts.append((r * ring_r * math.cos(th) + e.x,
                                yy * r + e.y,
                                r * ring_r * math.sin(th) + e.z,
                                0.8 + ring_r, "body"))
        elif form == "humanoid":
            # head sphere + torso capsule (structured rings)
            hr = 0.34 * e.scale
            for k in range(5):
                ph = math.acos(1 - 2 * (k + 0.5) / 5)
                rr = math.sin(ph)
                for j in range(max(6, int(16 * rr))):
                    th = j / max(6, int(16 * rr)) * math.pi * 2
                    pts.append((hr * rr * math.cos(th) + e.x,
                                math.cos(ph) * hr + 0.55 * e.scale + e.y,
                                hr * rr * math.sin(th) + e.z, 1.0, "body"))
            for k in range(6):
                yy = (k / 5 - 0.5) * 0.9 * e.scale
                rr = 0.26 * e.scale * (1.0 - abs(yy) * 0.3)
                for j in range(14):
                    th = j / 14 * math.pi * 2
                    pts.append((math.cos(th) * rr + e.x, yy + e.y,
                                math.sin(th) * rr + e.z, 1.0, "body"))
        elif form == "ring":
            r = 0.8 * e.scale
            for j in range(40):
                th = j / 40 * math.pi * 2
                pts.append((math.cos(th) * r + e.x, e.y,
                            math.sin(th) * r + e.z, 1.0, "body"))
        else:  # face / logo / object -> small structured cluster
            for k in range(4):
                yy = (k / 3 - 0.5) * 0.6 * e.scale
                for j in range(10):
                    xx = (j / 9 - 0.5) * 0.7 * e.scale
                    pts.append((xx + e.x, yy + e.y, e.z, 0.9, "body"))
        return pts

    def _identity_features(self, identity, e, rng):
        """Persona signature geometry (recognizable without the label)."""
        pts = []
        if identity.horns:
            # zero_two: two horn cones rising from the crown
            for sgn in (-1, 1):
                for k in range(26):
                    h = k / 26.0
                    x = sgn * (0.30 + h * 0.22) * e.scale
                    y = (0.45 + h * 0.55) * e.scale
                    jitter = (rng.random() - 0.5) * 0.03
                    pts.append((x + jitter + e.x, y + e.y,
                                (rng.random() - 0.5) * 0.08 + e.z,
                                1.2 + h, "feature"))
        if identity.halo:
            # moonlight: a halo ring floating behind the crown
            for k in range(40):
                th = k / 40.0 * math.pi * 2
                pts.append((math.cos(th) * 0.5 * e.scale + e.x,
                            0.62 * e.scale + math.sin(th) * 0.1 + e.y,
                            math.sin(th) * 0.5 * e.scale * 0.3 - 0.35 + e.z,
                            0.9, "feature"))
        # eyes: two bright clusters on the front hemisphere
        for sgn in (-1, 1):
            for k in range(10):
                pts.append((sgn * 0.22 * e.scale + (rng.random() - 0.5) * 0.05 + e.x,
                            -0.05 * e.scale + (rng.random() - 0.5) * 0.04 + e.y,
                            0.55 * e.scale + e.z, 1.6, "feature"))
        return pts

    def _orbitals(self, identity, t, budget):
        pts = []
        n = int(14 * budget.effects)
        for i in range(n):
            th = t * 0.5 * identity.speed + i * (math.pi * 2 / max(1, n))
            r = 1.05
            pts.append((math.cos(th) * r, math.sin(th * 0.9) * 0.18,
                        math.sin(th) * r, 0.7, "body"))
        return pts

    def _glow(self, frame, cx, cy, R, glow):
        # sparse faint halo dots around the core — never competes
        n = int(10 * glow)
        for i in range(n):
            th = NOISE.noise2(i * 3.3, 9.1) * math.pi * 2
            r = R * (1.15 + NOISE.noise2(i * 1.7, 4.4) * 0.3)
            frame.put(int(cx + math.cos(th) * r),
                      int(cy + math.sin(th) * r * ASPECT), "·", 1)

    @staticmethod
    def _viewport(frame):
        vw = int(frame.cols * 0.94)
        vh = int(frame.rows * 0.94)
        vx = (frame.cols - vw) // 2
        vy = (frame.rows - vh) // 2
        return vx, vy, vw, vh


# ── CONSTRUCT mode ───────────────────────────────────────────────────────
# A dedicated editor view of the scene graph: entities as labeled markers
# on a faint grid, selection highlighted, forms ghost-previewed.

class ConstructRenderer(BaseRenderer):
    name = "CONSTRUCT"

    def render(self, frame, scene, identity, field, budget, state, t):
        vx, vy, vw, vh = self._viewport(frame)
        cx, cy = int(vx + vw / 2), int(vy + vh / 2)
        R = min(vw, vh / ASPECT) * 0.4
        # faint editor grid (tertiary chrome) — sparse, never competes
        for gx in range(vx, vx + vw, 10):
            for gy in range(vy, vy + vh, 5):
                frame.put(gx, gy, "·", 1)
        # axes
        frame.line(cx, vy, cx, vy + vh - 1, "┆", 1)
        frame.line(vx, cy, vx + vw - 1, cy, "┄", 1)
        # entities as markers + ghost form
        for e in scene.visible_entities():
            ex = int(cx + e.x * R)
            ey = int(cy + e.y * R * ASPECT)
            sel = e.id == scene.renderer_state.get("selected")
            # ghost preview of the form
            self._ghost(frame, e, ex, ey, sel, t)
            # marker
            mark = "◆" if sel else "◇"
            frame.put(ex, ey, mark, 4 if sel else 3)
            label = e.label or e.id
            for k, ch in enumerate(label[:10]):
                frame.put(ex + 2 + k, ey, ch, 3 if sel else 2)
        # hint line at the bottom of the viewport
        hint = "a:add d:dup x:del h:hide u:undo r:redo s:save l:load c:clear"
        hx = max(vx, cx - len(hint) // 2)
        for k, ch in enumerate(hint):
            if hx + k < vx + vw:
                frame.put(hx + k, vy + vh - 1, ch, 1)

    def _ghost(self, frame, e, ex, ey, sel, t):
        lvl = 2 if sel else 1
        if e.form in ("core", "head"):
            r = int(4 * e.scale)
            for a in range(0, 360, 20):
                th = math.radians(a)
                frame.put(int(ex + math.cos(th) * r),
                          int(ey + math.sin(th) * r * ASPECT), "·", lvl)
        elif e.form == "ring":
            r = int(6 * e.scale)
            for a in range(0, 360, 12):
                th = math.radians(a)
                frame.put(int(ex + math.cos(th) * r),
                          int(ey + math.sin(th) * r * ASPECT), "·", lvl)
        elif e.form == "humanoid":
            frame.put(ex, ey - 2, "o", lvl)
            frame.line(ex, ey - 1, ex, ey + 1, "|", lvl)
        else:
            frame.put(ex - 1, ey, "[", lvl)
            frame.put(ex + 1, ey, "]", lvl)

    @staticmethod
    def _viewport(frame):
        return 0, 0, frame.cols, frame.rows


RENDERERS = {
    Mode.ASCII: AsciiRenderer(),
    Mode.WAVE: WaveRenderer(),
    Mode.HOLO: HoloRenderer(),
    Mode.CONSTRUCT: ConstructRenderer(),
}


def get_renderer(mode):
    return RENDERERS.get(mode, RENDERERS[Mode.WAVE])
