"""Scene engine — procedural scenes generated from live state.

Scenes: BOOT IDLE LISTENING THINKING SPEAKING ERROR WORLD
Each scene composes primitives; the persona skins color/motion.
The engine picks the scene from VisualState.stage and blends transitions.

WORLD: JARVIS-style radial interface — AI CORE center, subsystem nodes
(MIC ASR LLM TTS GPU NET) orbiting; connection lines illuminate when a
subsystem activates. Data becomes visual behavior.
"""

import math

from . import primitives as P
from .emotions import EmotionState
from .faces import get_face

SCENES = ("BOOT", "IDLE", "LISTENING", "THINKING", "SPEAKING", "ERROR",
          "WORLD", "TOOL")

# tool name → workflow category (spec §18 tool-execution scenes)
TOOL_CATEGORY = {
    "FILE": {"files", "read", "find", "filesize", "copy_file", "move_file",
             "rename_file", "delete_file", "make_dir", "open_path"},
    "NETWORK": {"fetch", "ip", "ping", "weather", "wifi", "wifi_scan",
                "network_scan", "web_search", "open_website", "search_on_site",
                "trends", "market"},
    "AGENT": {"agent", "forge_status", "self_build", "collect",
              "draft_proposals", "proposals"},
    "SYSTEM": {"cpu", "ram", "gpu", "disk", "uptime", "battery", "sysstatus",
               "services", "processes", "sys", "ports", "security",
               "crash_forecast", "growth", "kernel_version", "load_average"},
    "MEDIA": {"playing", "spotify_open", "spotify_play", "spotify_pause",
              "spotify_resume", "spotify_next", "spotify_prev",
              "spotify_shuffle", "recommend_music", "media", "volume",
              "brightness", "screenshot"},
}


def tool_category(name):
    """Map a tool name to its workflow category for scene rendering."""
    for cat, tools in TOOL_CATEGORY.items():
        if name in tools:
            return cat
    return "GENERIC"


class SceneEngine:
    def __init__(self, canvas, persona):
        self.cv = canvas
        self.persona = persona
        self.field = P.ParticleField(canvas.w, canvas.h, n=36)
        self.emotion = EmotionState("calm")
        self.face = get_face(persona)
        self.reactions = []          # transient event reactions (spec §19)
        self._boot_t0 = None
        self._last_stage = None
        self._trans_t0 = 0.0     # transition start time
        self.trans_dur = 0.6     # seconds to blend between scenes

    def add_reaction(self, reaction):
        """Queue a transient visual reaction (from EventAdapter)."""
        self.reactions.append(reaction)
        if len(self.reactions) > 8:   # bound the layer stack
            self.reactions.pop(0)

    # ── scenes ─────────────────────────────────────────────
    def draw(self, t, state):
        cv = self.cv
        p = self.persona
        cv.clear()
        stage = state.stage
        if stage not in SCENES:
            stage = "IDLE"

        # emotion follows pipeline state + persona mood (or stays pinned)
        self.emotion.follow(stage, getattr(state, "mood", None))
        emo = self.emotion.params()

        # scene transition tracking
        if stage != self._last_stage:
            self._trans_t0 = t
            self._last_stage = stage
        blend = min(1.0, (t - self._trans_t0) / self.trans_dur)

        # ambient particle field always present (consciousness)
        # emotion modulates drift + density
        self.field.step(0.08, (p.particle_drift + state.energy * 0.5) * emo["drift"])
        if emo["density"] >= 0.5:
            self.field.draw(cv)

        cx, cy = cv.w // 2, cv.h // 2
        base_r = min(cv.w, cv.h) // 3

        if stage == "BOOT":
            self._boot(t, state, cx, cy, base_r, emo)
        elif stage == "TOOL":
            self._tool(t, state, cx, cy, base_r, emo)
        elif stage == "WORLD":
            self._world(t, state, cx, cy, base_r, blend, emo)
        elif stage == "IDLE":
            self._idle(t, state, cx, cy, base_r, emo)
        elif stage == "LISTENING":
            self._listening(t, state, cx, cy, base_r, emo)
        elif stage == "THINKING":
            self._thinking(t, state, cx, cy, base_r, emo)
        elif stage == "SPEAKING":
            self._speaking(t, state, cx, cy, base_r, emo)
        elif stage == "ERROR":
            self._error(t, state, cx, cy, base_r, emo)
        else:
            self._idle(t, state, cx, cy, base_r, emo)

        # persona face at the core (spec §1/§8) — emotion + mood driven.
        # Sized per scene: full in voice scenes, small inside WORLD's core
        # ring, skipped in BOOT/TOOL (center belongs to the animation).
        # A clean zone is cleared behind the face so scene geometry
        # (rings/waves) doesn't clutter the expression.
        if stage == "ERROR":
            self.face.draw_glitch(cv, cx, cy, base_r, t)
        elif stage == "WORLD":
            fr = base_r * 0.24
            cv.clear_rect(cx - fr * 0.7, cy - fr * 0.7, cx + fr * 0.7, cy + fr * 0.7)
            self.face.draw(cv, cx, cy, fr, t, self.emotion.current, state)
        elif stage not in ("BOOT", "TOOL"):
            fr = base_r
            cv.clear_rect(cx - fr * 0.62, cy - fr * 0.55, cx + fr * 0.62, cy + fr * 0.55)
            self.face.draw(cv, cx, cy, fr, t, self.emotion.current, state)

        # transient event reactions on top (spec §19)
        self._draw_reactions(t, cx, cy, base_r)

        return cv.render()

    # ── event reactions (spec §19) ─────────────────────────
    def _draw_reactions(self, t, cx, cy, r):
        """Draw live transient reactions; prune dead ones."""
        cv = self.cv
        live = []
        for rx in self.reactions:
            if not rx.alive:
                continue
            live.append(rx)
            p = rx.progress          # 0→1
            fade = 1.0 - p           # intensity fades out
            if rx.kind == "burst":
                # expanding ring burst from center
                rr = r * 0.3 + p * r * 1.1
                P.ring(cv, cx, cy, rr, t, dash=0.0, segments=36)
            elif rx.kind == "ack":
                # double pulse ring (acknowledged)
                rr = r * 0.5 + p * r * 0.4
                P.ring(cv, cx, cy, rr, t, dash=0.0, segments=28)
                P.ring(cv, cx, cy, rr * 0.7, -t, dash=0.2, segments=20)
            elif rx.kind == "deny":
                # shrinking ring + X
                rr = r * (1.1 - p * 0.5)
                P.ring(cv, cx, cy, rr, t * 2, dash=0.3)
                d = r * 0.25 * fade
                cv.line(cx - d, cy - d, cx + d, cy + d)
                cv.line(cx - d, cy + d, cx + d, cy - d)
            elif rx.kind == "ripple":
                # horizontal ripple sweep across the frame
                x = int(p * cv.w)
                cv.line(x, 0, x, cv.h - 1)
                cv.line(x + 1, 0, x + 1, cv.h - 1)
            elif rx.kind == "converge":
                # arcs converging on center (LLM done)
                for i in range(4):
                    a = t * 3 + i * math.pi / 2
                    rr = r * (1.2 - p * 0.8)
                    P.arc(cv, cx, cy, rr, a, a + math.pi * 0.4, segments=12)
            elif rx.kind == "rings":
                # outward wave rings (TTS speaking)
                for i in range(2):
                    phase = (p + i * 0.5) % 1.0
                    rr = r * 0.4 + phase * r
                    P.ring(cv, cx, cy, rr, t, dash=0.0, segments=32)
            elif rx.kind == "cross":
                # sharp cross flash (interruption)
                d = r * 0.6 * fade
                cv.line(cx - d, cy, cx + d, cy)
                cv.line(cx, cy - d, cx, cy + d)
            elif rx.kind == "glitch":
                # jitter segments (error)
                import random
                for _ in range(6):
                    gx = random.randint(0, cv.w - 8)
                    gy = random.randint(0, cv.h - 1)
                    cv.line(gx, gy, gx + random.randint(3, 7), gy)
        self.reactions = live

    def _idle(self, t, state, cx, cy, r, emo):
        """Calm breathing ring + slow wave."""
        p = self.persona
        sp = emo["speed"]
        breathe = 1.0 + 0.06 * emo["amp"] * math.sin(t * p.pulse * sp * 2 * math.pi)
        P.ring(self.cv, cx, cy, r * breathe, t * sp, dash=p.ring_dash)
        P.ring(self.cv, cx, cy, r * 0.55 * breathe, -t * 0.7 * sp, dash=p.ring_dash * 1.5)
        amp = (3 + state.energy * 6) * emo["amp"]
        P.wave(self.cv, 2, self.cv.w - 2, cy, amp * p.energy_scale(state.energy) * 0.4,
               p.wave_freq, t * p.wave_speed * sp)

    def _listening(self, t, state, cx, cy, r, emo):
        """Open ring + live waveform tracking mic energy."""
        p = self.persona
        sp = emo["speed"]
        P.ring(self.cv, cx, cy, r, t * sp, dash=0.0)  # solid = open channel
        amp = (4 + state.energy * 14) * emo["amp"]
        P.wave(self.cv, 2, self.cv.w - 2, cy, amp, p.wave_freq * 1.5,
               t * p.wave_speed * 2 * sp, thickness=2)
        # input scanner
        P.scanner(self.cv, cx, cy, r + 4, t * 0.5 * sp)

    def _thinking(self, t, state, cx, cy, r, emo):
        """Rotating arcs + converging particles (processing)."""
        p = self.persona
        sp = emo["speed"]
        for i in range(3):
            a = t * (1.2 + i * 0.4) * sp * 2 * math.pi
            P.arc(self.cv, cx, cy, r - i * 5, a, a + math.pi * 0.7, segments=20)
        # pulsing core
        core_r = 4 + 3 * abs(math.sin(t * 3 * sp))
        P.ring(self.cv, cx, cy, core_r, t * sp)

    def _speaking(self, t, state, cx, cy, r, emo):
        """Radiating rings + output wave (her voice)."""
        p = self.persona
        sp = emo["speed"]
        # expanding rings
        for i in range(3):
            phase = (t * 0.8 * sp + i / 3) % 1.0
            rr = r * 0.4 + phase * r * 0.9
            P.ring(self.cv, cx, cy, rr, t * sp, dash=0.0, segments=40)
        amp = (5 + state.energy * 12) * emo["amp"]
        P.wave(self.cv, 2, self.cv.w - 2, cy, amp, p.wave_freq,
               t * p.wave_speed * 1.6 * sp, thickness=2)

    def _error(self, t, state, cx, cy, r, emo):
        """Sharp X + jitter ring."""
        sp = emo["speed"]
        P.ring(self.cv, cx, cy, r, t * 3 * sp, dash=0.4 * emo["sharp"])
        d = r * 0.5
        self.cv.line(cx - d, cy - d, cx + d, cy + d)
        self.cv.line(cx - d, cy + d, cx + d, cy - d)

    def _boot(self, t, state, cx, cy, r, emo):
        """Startup sequence: expanding rings + filling gauge arc."""
        if self._boot_t0 is None:
            self._boot_t0 = t
        bt = t - self._boot_t0
        prog = min(1.0, bt / 3.0)   # 3s boot
        sp = emo["speed"]
        # expanding power-on rings
        for i in range(3):
            phase = (bt * 0.6 * sp + i / 3) % 1.0
            rr = phase * r * 1.2
            if rr > 2:
                P.ring(self.cv, cx, cy, rr, t, dash=0.0, segments=32)
        # progress arc filling clockwise
        P.arc(self.cv, cx, cy, r * 0.5, -math.pi / 2,
              -math.pi / 2 + 2 * math.pi * prog, segments=40)
        # core dot growing
        core = 2 + int(prog * 6)
        P.ring(self.cv, cx, cy, core, t * sp)

    def _tool(self, t, state, cx, cy, r, emo):
        """Tool-execution scene (spec §18): workflow chain with traveling pulse.

        FILE    SEARCH → INDEX → RESULT
        NETWORK FETCH  → PARSE  → RESULT
        AGENT   PLAN   → EDIT   → TEST → PASS
        SYSTEM  SCAN   → READ   → REPORT
        MEDIA   QUERY  → PLAY
        """
        cv = self.cv
        sp = emo["speed"]
        tool = state.tool or {}
        name = tool.get("tool", "tool")
        status = tool.get("status", "running")
        cat = tool_category(name)
        steps = {
            "FILE": 3, "NETWORK": 3, "AGENT": 4,
            "SYSTEM": 3, "MEDIA": 2, "GENERIC": 2,
        }[cat]
        # horizontal workflow chain across the middle
        w = cv.w
        y = cy
        x0, x1 = int(w * 0.12), int(w * 0.88)
        xs = [x0 + (x1 - x0) * i / max(1, steps - 1) for i in range(steps)]
        # connecting lines
        for i in range(steps - 1):
            cv.line(xs[i] + 3, y, xs[i + 1] - 3, y)
        # progress: running → animated sweep; done → full; error → partial + X
        if status == "running":
            prog = (t * 0.7 * sp) % 1.2
            prog = min(1.0, prog)
        elif status == "done":
            prog = 1.0
        else:
            prog = 0.5
        lit = prog * (steps - 1)
        for i, x in enumerate(xs):
            if i <= lit:
                # completed/active node: diamond
                cv.set_dot(x, y - 2)
                cv.set_dot(x - 2, y)
                cv.set_dot(x + 2, y)
                cv.set_dot(x, y + 2)
                cv.set_dot(x, y)
            else:
                cv.set_dot(x, y)
                cv.set_dot(x + 1, y)
        # traveling pulse along the chain while running
        if status == "running":
            ph = (t * 1.2 * sp) % 1.0
            px = x0 + (x1 - x0) * ph
            cv.set_dot(px, y - 1)
            cv.set_dot(px, y + 1)
        # orbit ring around the workflow (containment field)
        P.ring(cv, cx, cy, int(r * 0.85), t * 0.2 * sp, dash=0.1)
        # error marker
        if status == "error":
            ex = xs[min(steps - 1, int(lit) + 1)] if lit < steps - 1 else xs[-1]
            cv.line(ex - 2, y - 6, ex + 2, y - 2)
            cv.line(ex - 2, y - 2, ex + 2, y - 6)

    def _world(self, t, state, cx, cy, r, blend=1.0, emo=None):
        """JARVIS-style radial interface: AI CORE + orbiting subsystem nodes.

        Connection lines from core to each node illuminate when that
        subsystem is active — data becomes visual behavior.
        """
        emo = emo or {"speed": 1.0, "amp": 1.0, "sharp": 1.0}
        sp = emo["speed"]
        cv = self.cv
        r = int(r * 1.15 * blend)
        # core: double ring + rotating scanner
        P.ring(cv, cx, cy, max(4, int(r * 0.28)), t * 0.4 * sp, dash=0.0)
        P.ring(cv, cx, cy, max(8, int(r * 0.42)), -t * 0.25 * sp, dash=0.15)
        P.scanner(cv, cx, cy, max(8, int(r * 0.42)), t * 0.35 * sp, sweep=0.2)
        # orbit guide
        P.ring(cv, cx, cy, r, t * 0.05 * sp, dash=0.08)
        # subsystem nodes around the orbit
        names = ("MIC", "ASR", "LLM", "TTS", "GPU", "NET")
        n = len(names)
        for i, name in enumerate(names):
            a = 2 * math.pi * i / n - math.pi / 2 + t * 0.06 * sp
            nx = cx + r * math.cos(a)
            ny = cy + r * math.sin(a)
            active = state.active.get(name, False)
            # connection line core→node (illuminated when active)
            if active:
                cv.line(cx, cy, nx, ny)
                # pulse traveling along the connection
                ph = (t * 1.5 * sp + i * 0.3) % 1.0
                px = cx + (nx - cx) * ph
                py = cy + (ny - cy) * ph
                cv.set_dot(px, py)
                cv.set_dot(px + 1, py)
            # node marker
            if active:
                # diamond
                cv.set_dot(nx, ny - 2)
                cv.set_dot(nx - 2, ny)
                cv.set_dot(nx + 2, ny)
                cv.set_dot(nx, ny + 2)
                cv.set_dot(nx, ny)
            else:
                cv.set_dot(nx, ny)
                cv.set_dot(nx + 1, ny)
