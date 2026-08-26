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

    def features_sdf(self, x, y):
        """Negative inside eyes/mouth (drawn with priority brightness)."""
        best = 1.0
        for cx, cy, r in self.eyes():
            best = min(best, _ell(x, y, cx, cy, r, r * 0.7))
        mx, my, mr = self.mouth()
        best = min(best, _ell(x, y, mx, my, mr, mr * 0.45))
        return best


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


# ── ASCII mode ───────────────────────────────────────────────────────────
# Structural/luminance mapping: glyph chosen from a tone ramp by field
# density, features (eyes/mouth) preserved with priority bright glyphs.
RAMP = " .:-=+*#%@"


class AsciiRenderer(BaseRenderer):
    name = "ASCII"

    def render(self, frame, scene, identity, field, budget, state, t):
        vx, vy, vw, vh = self._viewport(frame)
        step = budget.resolution
        speed = identity.speed
        for gy in range(vy, vy + vh, step):
            for gx in range(vx, vx + vw, step):
                # normalized coords with aspect correction
                nx = (gx - (vx + vw / 2)) / (min(vw, vh / ASPECT) * 0.5)
                ny = (gy - (vy + vh / 2)) / (min(vw, vh / ASPECT) * 0.5 * ASPECT)
                r = math.hypot(nx, ny)
                if r > 1.25:
                    continue
                head = identity.face_sdf(nx, ny)
                feat = identity.features_sdf(nx, ny)
                # features win: bright, stable, readable when paused
                if feat < -0.35:
                    frame.put(gx, gy, "@", 4 if state == State.SPEAKING else 3)
                    continue
                if head < 0:
                    # interior: tone ramp from coherent field density
                    d = field.scalar(nx * 1.6, ny * 1.6, state, scale=1.0)
                    # structural bias: brighter toward silhouette edge
                    edge = max(0.0, min(1.0, -head * 2.2))
                    lum = d * 0.55 + edge * 0.45
                    idx = int(lum * (len(RAMP) - 1))
                    glyph = RAMP[max(1, idx)]
                    level = 3 if lum > 0.66 else (2 if lum > 0.33 else 1)
                    frame.put(gx, gy, glyph, level)
                elif head < 0.16:
                    # silhouette rim — crisp outline
                    frame.put(gx, gy, "+", 2)
        # halo (moonlight) as a faint arc behind the head
        if identity.halo:
            self._halo(frame, identity, field, state, vx, vy, vw, vh, t)

    def _halo(self, frame, identity, field, state, vx, vy, vw, vh, t):
        cx, cy = vx + vw / 2, vy + vh / 2
        r = min(vw, vh / ASPECT) * 0.5 * 0.92
        for a in range(0, 360, 4):
            th = math.radians(a) + t * 0.15 * identity.speed
            x = cx + math.cos(th) * r
            y = cy + math.sin(th) * r * ASPECT - vh * 0.06
            if NOISE.noise2(a * 0.1, t * 0.5) > 0.35:
                frame.put(int(x), int(y), "·", 1)

    @staticmethod
    def _viewport(frame):
        # centered square-ish viewport inside the frame
        vw = int(frame.cols * 0.86)
        vh = int(frame.rows * 0.9)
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
        n_waves = budget.waves
        # depth-ordered filament seeds across wave classes
        filaments = []
        for i in range(n_waves):
            frac = i / max(1, n_waves - 1)
            if frac < 0.30:
                cls = "primary"
            elif frac < 0.55:
                cls = "structural"
            elif frac < 0.70:
                cls = "detail"
            else:
                cls = "atmospheric"
            depth = 0.25 + 0.75 * NOISE.noise2(i * 3.7, 0.5)
            filaments.append((depth, cls, i))
        filaments.sort()                       # far -> near
        for depth, cls, i in filaments:
            self._filament(frame, identity, field, budget, state, t,
                           cls, i, depth, vx, vy, vw, vh)
        # particle field around the object (tiny dots, sparse)
        self._particles(frame, identity, field, budget, state, t,
                        vx, vy, vw, vh)

    def _filament(self, frame, identity, field, budget, state, t,
                  cls, seed, depth, vx, vy, vw, vh):
        rng = random.Random(seed * 7919 + 13)
        cx, cy = vx + vw / 2, vy + vh / 2
        R = min(vw, vh / ASPECT) * 0.5
        # seed position by class
        if cls == "primary":
            ang = rng.random() * math.pi * 2
            x, y = math.cos(ang) * 0.62, math.sin(ang) * 0.62
            amp, steps, level = 0.9, 46, 3
        elif cls == "structural":
            x, y = (rng.random() - 0.5) * 0.9, (rng.random() - 0.5) * 0.9
            amp, steps, level = 0.6, 34, 2
        elif cls == "detail":
            ex, ey, _ = identity.eyes()[seed % 2]
            x, y = ex + (rng.random() - 0.5) * 0.2, ey + (rng.random() - 0.5) * 0.2
            amp, steps, level = 0.35, 22, 4
        else:  # atmospheric
            ang = rng.random() * math.pi * 2
            rad = 0.95 + rng.random() * 0.35
            x, y = math.cos(ang) * rad, math.sin(ang) * rad
            amp, steps, level = 0.5, 26, 1
        # per-filament character: varying frequency/phase/speed
        freq = 1.5 + rng.random() * 2.5
        phase = rng.random() * math.pi * 2
        spd = identity.speed * (0.6 + rng.random() * 0.8)
        tt = t * spd
        px = py = None
        drawn = 0
        max_len = int(steps * (0.6 + depth * 0.6))   # depth -> length
        for s in range(max_len):
            # flow-field advection in normalized space
            ang = field.flow(x, y, state)
            # wave undulation perpendicular to flow
            perp = ang + math.pi / 2
            wave = math.sin(s * 0.35 * freq + phase + tt * 2.0)
            pull_amp = 0.028 * amp * (1.0 + field.energy * 1.5)
            x += math.cos(ang) * 0.045 + math.cos(perp) * wave * pull_amp
            y += math.sin(ang) * 0.045 + math.sin(perp) * wave * pull_amp
            if abs(x) > 1.45 or abs(y) > 1.45:
                break
            sx, sy = self._map(x, y, vx, vy, vw, vh)
            if px is not None:
                # brightness: class level modulated by depth + audio
                b = level if (depth > 0.6 or cls == "detail") else max(1, level - 1)
                if field.energy > 0.5 and cls in ("primary", "detail"):
                    b = min(4, b + 1)
                glyph = "·" if b <= 1 else ("-" if b == 2 else "~")
                if cls == "detail":
                    glyph = "✦" if b >= 4 else "∙"
                frame.line(px, py, sx, sy, glyph, b)
                drawn += 1
            px, py = sx, sy

    def _particles(self, frame, identity, field, budget, state, t,
                   vx, vy, vw, vh):
        n = budget.particles
        for i in range(n):
            a = NOISE.noise3(i * 1.3, 7.7, t * 0.1 * identity.speed) * math.pi * 4
            rad = 0.8 + NOISE.noise2(i * 2.9, t * 0.2) * 0.6
            x, y = math.cos(a + i) * rad, math.sin(a + i) * rad
            sx, sy = self._map(x, y, vx, vy, vw, vh)
            frame.put(sx, sy, "·", 1)

    @staticmethod
    def _viewport(frame):
        vw = int(frame.cols * 0.92)
        vh = int(frame.rows * 0.92)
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
        R = min(vw, vh / ASPECT) * 0.42
        rot = scene.camera["rot"] + t * 0.35 * identity.speed
        zoom = scene.camera["zoom"]
        ents = scene.visible_entities() or []
        # collect points from all entities, depth-sort, then draw far->near
        pts = []
        for e in ents:
            pts.extend(self._entity_points(e, identity, budget, t))
        # orbital field: a sparse ring of satellites (subtle)
        if budget.effects > 0.3:
            pts.extend(self._orbitals(identity, t, budget))
        pts.sort(key=lambda p: p[2])           # far (negative z) first
        cosr, sinr = math.cos(rot), math.sin(rot)
        f = 3.2                                   # perspective focal length
        for x, y, z, size, kind in pts:
            # rotate around Y axis
            rx = x * cosr + z * sinr
            rz = -x * sinr + z * cosr
            # surface flow: coherent displacement along the surface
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
        if budget.glow > 0.4:
            self._glow(frame, cx, cy, R, budget.glow)

    def _entity_points(self, e, identity, budget, t):
        """Sample an entity's form into 3D points (x, y, z, size, kind)."""
        pts = []
        density = int(140 * e.density * max(0.3, budget.effects + 0.4))
        rng = random.Random(hash(e.id) & 0xFFFF)
        form = e.form
        if form == "core":
            # persona core: sphere + identity features
            for _ in range(density):
                th = rng.random() * math.pi * 2
                ph = math.acos(2 * rng.random() - 1)
                r = 0.62 * e.scale
                x = r * math.sin(ph) * math.cos(th)
                y = r * math.cos(ph) * 0.95
                z = r * math.sin(ph) * math.sin(th)
                pts.append((x + e.x, y + e.y, z + e.z,
                            0.8 + rng.random() * 1.6, "body"))
            pts.extend(self._identity_features(identity, e, rng))
        elif form == "head":
            for _ in range(density):
                th = rng.random() * math.pi * 2
                ph = math.acos(2 * rng.random() - 1)
                r = 0.5 * e.scale
                pts.append((r * math.sin(ph) * math.cos(th) + e.x,
                            r * math.cos(ph) + e.y,
                            r * math.sin(ph) * math.sin(th) + e.z,
                            0.8 + rng.random() * 1.4, "body"))
        elif form == "humanoid":
            # head + torso capsule
            for _ in range(density // 2):
                th = rng.random() * math.pi * 2
                ph = math.acos(2 * rng.random() - 1)
                r = 0.34 * e.scale
                pts.append((r * math.sin(ph) * math.cos(th) + e.x,
                            r * math.cos(ph) + 0.55 * e.scale + e.y,
                            r * math.sin(ph) * math.sin(th) + e.z,
                            1.0 + rng.random(), "body"))
            for _ in range(density // 2):
                yy = (rng.random() - 0.5) * 0.9 * e.scale
                th = rng.random() * math.pi * 2
                r = 0.26 * e.scale * (1.0 - abs(yy) * 0.3)
                pts.append((math.cos(th) * r + e.x, yy + e.y,
                            math.sin(th) * r + e.z, 1.0 + rng.random(), "body"))
        elif form == "ring":
            for _ in range(density):
                th = rng.random() * math.pi * 2
                r = 0.8 * e.scale
                pts.append((math.cos(th) * r + e.x,
                            (rng.random() - 0.5) * 0.05 + e.y,
                            math.sin(th) * r + e.z,
                            0.7 + rng.random(), "body"))
        else:  # face / logo / object -> small glyph cluster
            for _ in range(density // 2):
                x = (rng.random() - 0.5) * 0.7 * e.scale
                y = (rng.random() - 0.5) * 0.7 * e.scale
                pts.append((x + e.x, y + e.y,
                            (rng.random() - 0.5) * 0.3 + e.z,
                            0.8 + rng.random(), "body"))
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
        # faint editor grid (tertiary chrome)
        for gx in range(vx, vx + vw, 6):
            for gy in range(vy, vy + vh, 3):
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
