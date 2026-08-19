"""Persona face modules (spec §1/§8/§16) — procedural faces as engine plugins.

A face is drawn at the core of the scene: eyes + mouth generated from
emotion, mood, mic energy and time. No stored art — pure procedure:

    emotion  → eye shape (arc / circle / narrow / droop)
    mood     → expression bias (smile, sparkle, glare)
    energy   → mouth waveform while speaking
    time     → blinking, breathing, gaze drift

Personas skin the same face engine: Moonlight is soft + round,
Zero Two is sharp + angled with horn accents.
"""

import math
import random

from . import primitives as P


# emotion → eye style
#   open    : 0 closed … 1 wide
#   curve   : -1 frown-arc … +1 smile-arc (upper lid bend)
#   droop   : outer-corner droop (sad)
#   sharp   : angular vs round
EYE_STYLE = {
    "calm":    dict(open=0.75, curve=0.15, droop=0.0, sharp=0.2),
    "happy":   dict(open=0.65, curve=0.9,  droop=0.0, sharp=0.1),
    "excited": dict(open=1.0,  curve=0.4,  droop=0.0, sharp=0.2),
    "focused": dict(open=0.45, curve=0.0,  droop=0.0, sharp=0.5),
    "sad":     dict(open=0.55, curve=-0.3, droop=0.8, sharp=0.1),
    "alert":   dict(open=1.0,  curve=-0.1, droop=0.0, sharp=0.8),
}


class Face:
    """Procedural face: eyes + mouth at scene core."""

    # persona styling hooks
    eye_dx = 0.34        # eye offset x, fraction of face radius
    eye_dy = 0.18        # eye offset y (up)
    eye_w = 0.24         # eye half-width, fraction of face radius
    eye_h = 0.16         # eye half-height
    mouth_dy = 0.34      # mouth offset y (down)
    mouth_w = 0.22
    blink_every = 3.6    # seconds between blinks
    blink_dur = 0.13
    horns = False        # Zero Two horn accents
    lash = False         # eyelash flicks

    def __init__(self, persona):
        self.persona = persona
        self._blink_off = random.uniform(0, 2)

    # ── helpers ────────────────────────────────────────────
    def _blink(self, t):
        """1.0 open → 0.0 closed during a blink."""
        phase = (t + self._blink_off) % self.blink_every
        if phase < self.blink_dur:
            return abs(phase / self.blink_dur - 0.5) * 2   # close→open
        return 1.0

    def _gaze(self, t):
        """Slow gaze drift (dx, dy) in dot units."""
        return math.sin(t * 0.35) * 1.2, math.cos(t * 0.27) * 0.6

    # ── main draw ──────────────────────────────────────────
    def draw(self, cv, cx, cy, r, t, emo_name, state):
        """Draw the face centered at (cx, cy) within radius r."""
        st = EYE_STYLE.get(emo_name, EYE_STYLE["calm"])
        blink = self._blink(t)
        openness = st["open"] * blink
        gx, gy = self._gaze(t)
        breathe = 1.0 + math.sin(t * self.persona.pulse) * 0.02

        fr = r * breathe                      # face radius
        ex = fr * self.eye_dx
        ey = fr * self.eye_dy
        ew = fr * self.eye_w
        eh = fr * self.eye_h * max(0.06, openness)

        # ── eyes ──
        for side in (-1, 1):
            ecx = cx + side * ex + gx
            ecy = cy - ey + gy
            if openness < 0.12:
                # closed: simple line (blink / sad squeeze)
                cv.line(ecx - ew, ecy, ecx + ew, ecy)
                continue
            if st["curve"] > 0.6 and openness > 0.4:
                # happy smile-eyes: upward arc (∩)
                P.arc(cv, ecx, ecy + eh * 0.5, ew,
                      math.pi * 0.15, math.pi * 0.85, segments=14)
            elif st["sharp"] > 0.6:
                # alert/angular: diamond-ish eye
                cv.line(ecx - ew, ecy, ecx, ecy - eh)
                cv.line(ecx, ecy - eh, ecx + ew, ecy)
                cv.line(ecx + ew, ecy, ecx, ecy + eh * 0.6)
                cv.line(ecx, ecy + eh * 0.6, ecx - ew, ecy)
            else:
                # round/almond eye: upper + lower lid arcs
                droop = st["droop"] * eh * 0.5 * side
                P.arc(cv, ecx, ecy, ew, math.pi * 0.05, math.pi * 0.95,
                      segments=14)                       # upper lid
                P.arc(cv, ecx, ecy + droop * 0.3, ew * 0.9,
                      math.pi * 1.1, math.pi * 1.9, segments=12)  # lower
                # iris dot (looking toward gaze)
                cv.set_dot(int(ecx + gx * 0.8), int(ecy))
                cv.set_dot(int(ecx + gx * 0.8) + 1, int(ecy))
            if self.lash and side != 0:
                # outer lash flick
                lx = ecx + side * ew
                cv.line(lx, ecy - eh * 0.4, lx + side * 2, ecy - eh * 0.9)

        # ── horns (Zero Two) ──
        if self.horns:
            for side in (-1, 1):
                hx = cx + side * fr * 0.5
                hy = cy - fr * 0.62
                P.arc(cv, hx, hy, fr * 0.16,
                      math.pi * (0.6 if side < 0 else 0.1),
                      math.pi * (0.95 if side < 0 else 0.45), segments=8)

        # ── mouth ──
        my = cy + fr * self.mouth_dy + gy * 0.5
        mw = fr * self.mouth_w
        speaking = state.stage == "SPEAKING"
        energy = getattr(state, "energy", 0.0)
        if speaking and energy > 0.02:
            # talking waveform mouth
            P.wave(cv, int(cx - mw), int(cx + mw), int(my),
                   energy * fr * 0.16 + 0.5, 3.0, t * 6)
        elif st["curve"] > 0.5:
            # smile
            P.arc(cv, cx, my - fr * 0.06, mw * 0.8,
                  math.pi * 0.15, math.pi * 0.85, segments=12)
        elif st["curve"] < -0.2:
            # frown
            P.arc(cv, cx, my + fr * 0.12, mw * 0.7,
                  math.pi * 1.15, math.pi * 1.85, segments=12)
        elif openness < 0.12:
            pass  # blinking — no mouth change
        else:
            # neutral soft line
            cv.line(cx - mw * 0.5, my, cx + mw * 0.5, my)

    # ── error variant ──────────────────────────────────────
    def draw_glitch(self, cv, cx, cy, r, t):
        """Unstable face for ERROR stage — jittering X eyes + zigzag mouth."""
        fr = r * 0.9
        jx = random.uniform(-1.5, 1.5)
        jy = random.uniform(-1, 1)
        ex = fr * self.eye_dx
        ey = fr * self.eye_dy
        s = fr * 0.12
        for side in (-1, 1):
            ecx = cx + side * ex + jx
            ecy = cy - ey + jy
            cv.line(ecx - s, ecy - s, ecx + s, ecy + s)
            cv.line(ecx - s, ecy + s, ecx + s, ecy - s)
        my = cy + fr * self.mouth_dy
        x = cx - fr * self.mouth_w
        seg = fr * self.mouth_w / 3
        for i in range(3):
            y0 = my + (2 if i % 2 == 0 else -2)
            y1 = my + (-2 if i % 2 == 0 else 2)
            cv.line(x + seg * i, y0, x + seg * (i + 1), y1)


class MoonlightFace(Face):
    """Soft round eyes, gentle motion, lash flicks."""
    eye_w = 0.26
    eye_h = 0.18
    mouth_w = 0.20
    blink_every = 4.2
    lash = True


class ZeroTwoFace(Face):
    """Sharp angled eyes, horns, faster blinks, wider smile."""
    eye_dx = 0.38
    eye_w = 0.27
    eye_h = 0.14
    mouth_w = 0.26
    blink_every = 2.9
    horns = True


_FACES = {}


def get_face(persona):
    """Face module for a persona (cached)."""
    key = persona.name
    if key not in _FACES:
        cls = ZeroTwoFace if key == "zero_two" else MoonlightFace
        _FACES[key] = cls(persona)
    return _FACES[key]
