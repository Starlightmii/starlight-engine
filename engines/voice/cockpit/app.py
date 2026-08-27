"""MOONLIGHT OS / STARLIGHT VOICE — the cockpit application.

Terminal-native realtime AI cockpit. Architecture:

    Poller (tui3.data)  ->  snapshot
    snapshot            ->  AppState.on_event  (reactive state machine)
    Scene + Persona     ->  VisualField        (coherent, state-driven)
    VisualField         ->  Renderer           (ASCII/WAVE/HOLO/CONSTRUCT)
    Renderer            ->  Frame (cell buffer)
    Frame.diff(prev)    ->  only changed cells written to the terminal

The visual core is a RESERVED viewport; the input bar lives in the bottom
strip and never overlays it. Static panels are cheap text; the expensive
realtime visual is isolated behind the Frame diff (dirty-region rendering).

Keys:
    Ctrl+P  command palette        /        command input
    Tab     next focus             Shift+Tab prev focus
    Enter   open/zoom focused      Esc      back / cancel
    F12     toggle DEBUG           q        quit
"""
import curses
import time

from ..tui3.data import Poller, SpectrumFeed
from . import panels as P
from .commands import CommandSystem
from .field import VisualField
from .layout import Layout
from .pipeline import draw_pipeline
from .quality import QualityGovernor
from .renderers import Frame, get_renderer
from .scene import SceneGraph
from .state import (AppState, Mode, Persona, Quality, Scene, State,
                    STATE_TO_STAGE)

# ── color levels -> curses attrs ─────────────────────────────────────────
# 0 empty · 1 dim · 2 mid · 3 bright · 4 accent(persona) · 5 alert
PERSONA_HUE = {
    Persona.MOONLIGHT: curses.COLOR_CYAN,
    Persona.ZERO_TWO: curses.COLOR_MAGENTA,
    Persona.NONE: curses.COLOR_WHITE,
}
PERSONA_RGB = {
    Persona.MOONLIGHT: (80, 200, 255),
    Persona.ZERO_TWO: (255, 85, 180),
    Persona.NONE: (220, 220, 220),
}
_ACCENT_IDX = 16


class TermWin:
    """Thin wrapper mapping (x, y, ch, level) to curses with color pairs."""

    def __init__(self, stdscr):
        self.s = stdscr
        self.attrs = {}

    def init_colors(self, persona):
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except Exception:
            bg = curses.COLOR_BLACK
        truecolor = False
        try:
            truecolor = bool(curses.can_change_color()) and curses.COLORS >= 256
        except Exception:
            pass
        hue = PERSONA_HUE.get(persona, curses.COLOR_CYAN)
        if truecolor:
            try:
                r, g, b = PERSONA_RGB.get(persona, (80, 200, 255))
                curses.init_color(_ACCENT_IDX, r * 1000 // 255,
                                  g * 1000 // 255, b * 1000 // 255)
                accent_fg = _ACCENT_IDX
            except Exception:
                accent_fg = hue
        else:
            accent_fg = hue
        pairs = {
            1: (curses.COLOR_WHITE, curses.A_DIM),
            2: (curses.COLOR_WHITE, curses.A_NORMAL),
            3: (curses.COLOR_WHITE, curses.A_BOLD),
            4: (accent_fg, curses.A_BOLD),
            5: (curses.COLOR_RED, curses.A_BOLD),
        }
        self.attrs = {}
        idx = 1
        for level, (fg, attr) in pairs.items():
            try:
                curses.init_pair(idx, fg, bg)
                self.attrs[level] = curses.color_pair(idx) | attr
            except Exception:
                self.attrs[level] = attr
            idx += 1

    def set_accent(self, persona):
        """Re-point the accent pair when persona changes (truecolor morph)."""
        try:
            if curses.can_change_color():
                r, g, b = PERSONA_RGB.get(persona, (80, 200, 255))
                curses.init_color(_ACCENT_IDX, r * 1000 // 255,
                                  g * 1000 // 255, b * 1000 // 255)
        except Exception:
            pass

    def put(self, x, y, ch, level):
        if not ch:
            return
        if ch == " " or level <= 0:
            # writing a space (or clearing) erases the cell so shrinking
            # values don't leave stale trailing glyphs
            self.clear_cell(x, y)
            return
        try:
            self.s.addstr(y, x, ch[:1], self.attrs.get(level, 0))
        except curses.error:
            pass

    def clear_cell(self, x, y):
        """Erase one cell (used when a dirty cell becomes empty)."""
        try:
            self.s.addstr(y, x, " ")
        except curses.error:
            pass

    def hline(self, y, x, ch, n):
        try:
            self.s.hline(y, x, ch, n)
        except curses.error:
            pass

    def text(self, x, y, s, level, maxw=None):
        if maxw is not None:
            s = s[:maxw]
            # pad to the allocated width so a shrinking value erases its
            # stale tail (prevents ghost chars like "0%0%" / "upwn")
            s = s + " " * (maxw - len(s))
        for k, ch in enumerate(s):
            self.put(x + k, y, ch, level if ch != " " else 0)


# ── the app ──────────────────────────────────────────────────────────────
class CockpitApp:
    def __init__(self, persona="moonlight"):
        self.st = AppState()
        self.st.set_persona(persona)
        self.sg = SceneGraph()
        self.field = VisualField()
        self.gov = QualityGovernor(Quality.AUTO)
        self.events = P.EventAggregator()
        self.cmds = CommandSystem(self.st, self.sg, hooks={
            "health": self._health_line,
            "gpu": self._gpu_line,
            "logs": self._logs_line,
            "freeze": self._toggle_freeze,
            "spectrum": self._toggle_spectrum,
            "shot": self._save_shot,
        })
        self.poller = Poller(interval=0.4)
        self.spectrum = SpectrumFeed(bars=16)   # FFT feed (cava), degrades gracefully
        self.layout = None
        self.win = None
        self._prev_frame = None
        self._focus = "visual"
        self._zoom = None              # focused panel expanded
        self._palette_open = False
        self._palette_query = ""
        self._palette_sel = 0
        self._input_mode = False
        self._input_buf = ""
        self._status_msg = ""
        self._status_until = 0.0
        self._last_ts = time.time()
        self._boot_ts = time.time()      # session uptime for the topbar
        self._fps_ema = 30.0
        self._frame_ms_ema = 0.0
        self._last_wake_ts = 0.0
        self._last_turn_count = 0
        self._last_thinking = False
        self._last_speaking = False
        self._last_listening = False

    # ── lifecycle ──────────────────────────────────────────────────────
    def run(self):
        try:
            curses.wrapper(self._main)
        except KeyboardInterrupt:
            pass
        finally:
            self.poller.stop()
            self.spectrum.stop()

    def _main(self, stdscr):
        curses.curs_set(0)
        stdscr.nodelay(True)
        stdscr.keypad(True)
        try:
            curses.set_esc_delay(25)
        except Exception:
            pass
        self.win = TermWin(stdscr)
        self.win.init_colors(self.st.persona)
        self.poller.start()
        self.spectrum.start()
        # re-point the accent color whenever the persona changes (truecolor morph)
        self.st.observe(lambda kind, old, new:
                        self.win.set_accent(new) if kind == "persona" else None)
        self._notify("MOONLIGHT OS online — Ctrl+P palette, /help, F12 debug")
        while True:
            t0 = time.time()
            dt = min(0.1, t0 - self._last_ts)
            self._last_ts = t0
            try:
                if not self._tick(stdscr, dt, t0):
                    break
            except curses.error:
                pass
            # frame pacing ~30fps
            elapsed = time.time() - t0
            self._frame_ms_ema = self._frame_ms_ema * 0.9 + elapsed * 1000 * 0.1
            self.gov.observe_frame(self._frame_ms_ema)
            self.st.frame_ms = self._frame_ms_ema
            if elapsed > 0:
                inst = 1.0 / max(elapsed, 1e-4)
                self._fps_ema = self._fps_ema * 0.9 + min(inst, 120) * 0.1
            self.st.fps = self._fps_ema
            time.sleep(max(0.0, (1.0 / 30.0) - elapsed))

    # ── per-frame ──────────────────────────────────────────────────────
    def _tick(self, stdscr, dt, now):
        ch = stdscr.getch()
        while ch != -1:
            if not self._handle_key(ch):
                return False
            ch = stdscr.getch()

        snap = self.poller.get() or {}
        self._map_events(snap)
        self.st.tick()

        # advance the shared visual field with audio energy + FFT spectrum
        stats = snap.get("stats") or {}
        cap = stats.get("capture") or {}
        energy = min(1.0, (cap.get("rms") or 0.0) * 6.0)
        self.field.advance(dt, self.st.state, energy, self.spectrum.bars())

        # rebuild layout on resize
        rows, cols = stdscr.getmaxyx()
        if self.layout is None or self.layout.cols != cols or self.layout.rows != rows:
            self.layout = Layout(cols, rows)
            self._prev_frame = None      # force full repaint
            stdscr.erase()

        self._render(snap, now)
        return True

    # ── event mapping (runtime -> AppState) ────────────────────────────
    def _map_events(self, snap):
        stats = snap.get("stats") or {}
        wake = stats.get("wake") or {}
        thinking = snap.get("thinking") or {}
        tts = snap.get("tts") or {}
        vad = stats.get("vad") or {}
        perf = snap.get("perf") or {}

        # wake detection (rising edge on last wake timestamp)
        wts = wake.get("last_wake_ts") or wake.get("ts") or 0
        if wts and wts != self._last_wake_ts:
            self._last_wake_ts = wts
            self.st.on_event("wake")
            self.field.wake_pulse()      # expanding ripple from the entity
            self.events.push(time.time(), "ACTION", "WAKE",
                             wake.get("name", ""))

        # listening (VAD speech)
        listening = bool(vad.get("is_speaking"))
        if listening and not self._last_listening:
            self.st.on_event("asrstarted")
        self._last_listening = listening

        # thinking
        think = bool(thinking.get("active"))
        if think and not self._last_thinking:
            self.st.on_event("llmstarted")
            self.events.push(time.time(), "ACTION", "LLM", "thinking")
        self._last_thinking = think

        # speaking (TTS)
        tstate = tts.get("state") or ""
        speaking = tstate in ("speaking", "playing") or bool(tts.get("playing"))
        if speaking and not self._last_speaking:
            self.st.on_event("ttsstarted")
            self.events.push(time.time(), "ACTION", "TTS", "speaking")
        self._last_speaking = speaking

        # turn complete (rising turn count)
        tc = perf.get("turn_count") or 0
        if tc and tc != self._last_turn_count:
            if self._last_turn_count:
                self.st.on_event("turncomplete")
                turns = perf.get("turns") or []
                if turns:
                    tot = turns[-1].get("total_ms")
                    self.events.push(time.time(), "SUCCESS", "TURN",
                                     f"{tot:.0f}ms" if tot else "")
            self._last_turn_count = tc

        # runtime events feed (dedup/group handled by aggregator)
        for ev in (snap.get("events") or [])[-6:]:
            name = ev.get("event") or ev.get("type") or ""
            if not name:
                continue
            sev = self._severity(name)
            self.events.push(ev.get("timestamp") or time.time(), sev, name,
                             str(ev.get("data", ""))[:40])

        # sync pipeline stage from state
        self.st.stage_active = STATE_TO_STAGE.get(self.st.state)

    @staticmethod
    def _severity(name):
        n = name.lower()
        if any(k in n for k in ("error", "fail", "crit", "exception")):
            return "ERROR"
        if any(k in n for k in ("warn", "degrad")):
            return "WARN"
        if any(k in n for k in ("wake", "turn", "asr", "llm", "tts", "speak")):
            return "ACTION"
        if any(k in n for k in ("ready", "ok", "success", "complete")):
            return "SUCCESS"
        if any(k in n for k in ("debug", "trace")):
            return "DEBUG"
        return "INFO"

    # ── rendering ──────────────────────────────────────────────────────
    def _render(self, snap, now):
        L = self.layout
        win = self.win
        connected = bool(snap.get("connected"))

        self._draw_topbar(snap, connected)

        if self._zoom:
            self._draw_zoom(snap)
        else:
            self._draw_panels(snap)
            self._draw_visual(snap)

        # bottom strip
        stats = snap.get("stats") or {}
        cap = stats.get("capture") or {}
        rms = min(1.0, (cap.get("rms") or 0.0) * 6.0)
        draw_pipeline(win, L.pipeline, self.st, connected, rms)
        if L.transcript:
            P.draw_transcript(win, L.transcript, snap, self._focus == "transcript")
        self._draw_input(now)
        self._draw_hints()

        # overlays
        if self._palette_open:
            self._draw_palette()
        if self._status_msg and now < self._status_until:
            self._draw_status()
        elif self._status_msg:
            self._status_msg = ""

        # debug overlay (F12) — developer controls, hidden in normal mode
        if self.st.debug:
            self._draw_debug(snap)

        try:
            self.win.s.refresh()
        except curses.error:
            pass

    def _draw_topbar(self, snap, connected):
        L = self.layout
        win = self.win
        w = L.topbar.w
        gpu = snap.get("gpu") or {}
        util = gpu.get("util_pct")
        vram_u, vram_t = gpu.get("vram_used_mb"), gpu.get("vram_total_mb")
        left = "MOONLIGHT OS"
        win.text(1, 0, left, 4)
        # session uptime
        up = int(time.time() - self._boot_ts)
        up_s = f"{up//60}m{up%60:02d}s" if up >= 60 else f"{up}s"
        seg = (f" MODE:{self.st.mode.value}  STATE:{self.st.state.value} "
               f" FPS:{self.st.fps:.0f}  UP:{up_s}")
        if util is not None:
            seg += f"  GPU:{util:.0f}%"
        if vram_u is not None and vram_t:
            seg += f"  VRAM:{vram_u/1024:.2f}/{vram_t/1024:.2f}G"
        # right side: connection + persona + clock
        clock = time.strftime("%H:%M:%S")
        right = (f"{self.st.persona.value}  "
                 + ("● ONLINE" if connected else "○ OFFLINE")
                 + f"  {clock}")
        rlevel = 3 if connected else 1
        right_x = max(0, w - len(right) - 1)
        # pad the middle segment up to the right label so a shrinking value
        # (e.g. FPS:106 -> FPS:99) erases its stale tail instead of ghosting
        mid_w = max(0, right_x - (len(left) + 2))
        win.text(len(left) + 2, 0, seg, 2, maxw=mid_w)
        win.text(right_x, 0, right, rlevel)

    def _draw_panels(self, snap):
        L = self.layout
        win = self.win
        # inject histories for sparklines
        snap = dict(snap)
        snap["_gpu_hist"] = self.poller.gpu_hist
        snap["_lat_hist"] = self.poller.latency_hist
        snap["_spectrum"] = self.field.spectrum
        if L.vitals:
            P.draw_vitals(win, L.vitals, snap, self._focus == "vitals")
        if L.latency:
            P.draw_latency(win, L.latency, snap, self.st.state,
                           self._focus == "latency")
        if L.services:
            P.draw_services(win, L.services, snap, self._focus == "services")
        if L.events:
            P.draw_events(win, L.events, self.events, self._focus == "events")
        if L.performance:
            metrics = {"fps": self.st.fps, "frame_ms": self.st.frame_ms,
                       "debug": self.st.debug,
                       "changed_cells": self.st.changed_cells,
                       "bytes_per_frame": self.st.bytes_per_frame,
                       "particle_count": self.st.particle_count,
                       "wave_count": self.st.wave_count}
            P.draw_performance(win, L.performance, snap, metrics,
                               self._focus == "performance")
        if L.turn:
            self._draw_turn(win, L.turn, snap)

    def _draw_turn(self, win, reg, snap):
        inner = P.draw_frame(win, reg, "TURN", P.BORDER_TERTIARY, 1)
        if not inner:
            return
        x, y, w, h = inner
        perf = snap.get("perf") or {}
        turns = perf.get("turns") or []
        if not turns:
            P._putline(win, x, y, "no turns yet", 1, w)
            return
        last = turns[-1]
        tot = last.get("total_ms")
        P._putline(win, x, y, f"#{len(turns)}", 2, 6)
        if tot:
            P._putline(win, x + 7, y, f"{tot:.0f}ms", 2, 9)
        avg = perf.get("avg_total_ms")
        if avg and h > 1:
            P._putline(win, x, y + 1, f"avg {avg:.0f}ms", 1, 14)
            # turn-latency sparkline across recent turns
            vals = [t.get("total_ms") or 0 for t in turns[-12:] if t.get("total_ms")]
            if vals and w > 16:
                spark = P._sparkline(vals, 0, max(vals) * 1.15 or 1)
                P._putline(win, x + 15, y + 1, spark, 1, w - 15)

    def _draw_visual(self, snap):
        """Render the visual core into a Frame, diff, write changed cells."""
        L = self.layout
        reg = L.visual
        if reg.w < 8 or reg.h < 4:
            return
        renderer = get_renderer(self.st.mode)
        frame = Frame(reg.w, reg.h)
        from .renderers import Identity
        identity = Identity(self.st.persona)
        budget = self.gov.budget()
        t = self.field.t
        renderer.render(frame, self.sg, identity, self.field, budget,
                        self.st.state, t)
        # write only changed cells (dirty-region rendering)
        changed = 0
        nbytes = 0
        for x, y, ch, level in frame.diff(self._prev_frame):
            if level <= 0:
                self.win.clear_cell(reg.x + x, reg.y + y)   # erase ghosts
            else:
                self.win.put(reg.x + x, reg.y + y, ch, level)
            changed += 1
            nbytes += len(ch.encode("utf-8")) + 4   # glyph + escape overhead
        self._prev_frame = frame
        self.st.changed_cells = changed
        self.st.bytes_per_frame = nbytes
        self.st.particle_count = budget.particles
        self.st.wave_count = budget.waves
        # state/persona/scene label row under the visual (never on top of it)
        lab = (f" PERSONA:{self.st.persona.value}  SCENE:{self.st.scene.value} "
               f" STATE:{self.st.state.value}  MODE:{self.st.mode.value} "
               f" Q:{self.gov.label()}")
        self.win.text(L.corelabel.x + 1, L.corelabel.y, lab, 1,
                      L.corelabel.w - 2)

    def _draw_zoom(self, snap):
        """Focused panel expanded to the main area (Enter to zoom)."""
        L = self.layout
        win = self.win
        reg = L.main
        snap = dict(snap)
        snap["_gpu_hist"] = self.poller.gpu_hist
        snap["_lat_hist"] = self.poller.latency_hist
        z = self._zoom
        if z == "vitals":
            P.draw_vitals(win, reg, snap, True)
        elif z == "latency":
            P.draw_latency(win, reg, snap, self.st.state, True)
        elif z == "events":
            P.draw_events(win, reg, self.events, True)
        elif z == "performance":
            metrics = {"fps": self.st.fps, "frame_ms": self.st.frame_ms,
                       "debug": True,
                       "changed_cells": self.st.changed_cells,
                       "bytes_per_frame": self.st.bytes_per_frame,
                       "particle_count": self.st.particle_count,
                       "wave_count": self.st.wave_count}
            P.draw_performance(win, reg, snap, metrics, True)
        elif z == "transcript":
            P.draw_transcript(win, reg, snap, True)
        else:
            self._zoom = None
            self._draw_panels(snap)
            self._draw_visual(snap)
            return
        self.win.text(reg.x + 2, reg.y + reg.h - 1, "Esc to return", 1)

    def _draw_input(self, now):
        L = self.layout
        win = self.win
        reg = L.input
        # clear the line so toggling input mode / changing text leaves no ghosts
        for k in range(reg.w):
            win.put(reg.x + k, reg.y, " ", 0)
        prompt = ">" if self._input_mode else "/"
        win.text(reg.x, reg.y, prompt, 4, 1)
        text = self._input_buf if self._input_mode else ""
        if not self._input_mode:
            win.text(reg.x + 2, reg.y, "type / for commands · Ctrl+P palette", 1,
                     reg.w - 2)
        else:
            win.text(reg.x + 2, reg.y, text + "█", 2, reg.w - 2)

    def _draw_hints(self):
        L = self.layout
        win = self.win
        reg = L.hints
        if self._input_mode:
            hints = "Enter send · Tab complete · ↑↓ history · Esc cancel"
        elif self.st.mode == Mode.CONSTRUCT:
            hints = "a add · d dup · x del · h hide · u undo · r redo · s save · l load"
        else:
            hints = "1-4 mode · p persona · f freeze · Ctrl+P palette · / cmd · Tab focus · Enter zoom · F12 debug · q quit"
        # clear then write so mode-switching hint text never ghosts
        for k in range(reg.w):
            win.put(reg.x + k, reg.y, " ", 0)
        win.text(reg.x + 1, reg.y, hints, 1, reg.w - 2)

    def _draw_status(self):
        L = self.layout
        win = self.win
        msg = self._status_msg
        x = max(0, (L.cols - len(msg) - 4) // 2)
        y = L.input.y - 1 if L.input.y > 1 else 1
        win.text(x, y, f" {msg} ", 3, L.cols - x)

    def _draw_palette(self):
        L = self.layout
        win = self.win
        entries = self.cmds.palette_entries()
        q = self._palette_query.lower()
        if q:
            entries = [e for e in entries if q in e[0].lower() or q in e[1].lower()]
        if not entries:
            entries = [("(no match)", "", "")]
        self._palette_sel = max(0, min(self._palette_sel, len(entries) - 1))
        pw = min(46, L.cols - 4)
        ph = min(12, len(entries) + 2)
        px = (L.cols - pw) // 2
        py = max(1, (L.rows - ph) // 3)
        # frame
        P.draw_frame(win, type("R", (), {"x": px, "y": py, "w": pw, "h": ph})(),
                     "COMMAND PALETTE", P.BORDER_PRIMARY, 3)
        win.text(px + 2, py + 1, "> " + self._palette_query + "█", 2, pw - 4)
        for i, (label, cmd, desc) in enumerate(entries[:ph - 3]):
            yy = py + 2 + i
            sel = i == self._palette_sel
            win.text(px + 2, yy, label, 4 if sel else 2, pw - 4)
            if desc:
                win.text(px + pw - len(desc) - 2, yy, desc, 1)

    def _draw_debug(self, snap):
        """F12 developer overlay — experimental controls, hidden normally."""
        L = self.layout
        win = self.win
        lines = [
            f"DEBUG  fps={self.st.fps:.1f} frame={self.st.frame_ms:.1f}ms",
            f"cells={self.st.changed_cells} bytes/f={self.st.bytes_per_frame} "
            f"parts={self.st.particle_count} waves={self.st.wave_count}",
            f"quality={self.gov.label()} factor={self.gov.factor:.2f}",
            f"state={self.st.state.value} stage={self.st.stage_active} "
            f"done={sorted(self.st.stage_done)}",
            "F12 hide · /debug toggle",
        ]
        y = L.topbar.y + 1
        for i, ln in enumerate(lines):
            win.text(1, y + i, ln, 1, L.cols - 2)

    # ── keyboard ───────────────────────────────────────────────────────
    def _handle_key(self, ch):
        # palette captures keys while open
        if self._palette_open:
            return self._palette_key(ch)
        # input mode captures keys while active
        if self._input_mode:
            return self._input_key(ch)

        if ch in (3, 17):                      # Ctrl+C / Ctrl+Q
            return False
        if ch == 16:                            # Ctrl+P
            self._palette_open = True
            self._palette_query = ""
            self._palette_sel = 0
            return True
        if ch == curses.KEY_F12 or ch == 283:   # F12
            self.st.toggle_debug()
            self._notify(f"debug {'ON' if self.st.debug else 'off'}")
            return True
        if ch == ord("/"):
            self._input_mode = True
            self._input_buf = "/"
            return True
        if ch == ord("q"):
            return False
        if ch == ord("\t"):
            self._cycle_focus(1)
            return True
        if ch == curses.KEY_BTAB or ch == 353:
            self._cycle_focus(-1)
            return True
        if ch in (curses.KEY_ENTER, 10, 13):
            if self._focus != "visual":
                self._zoom = self._focus
            return True
        if ch == 27:                            # Esc
            if self._zoom:
                self._zoom = None
            return True
        # quick keys: 1-4 render mode, p persona cycle, f freeze
        if ch in (ord("1"), ord("2"), ord("3"), ord("4")):
            mode = [Mode.ASCII, Mode.WAVE, Mode.HOLO, Mode.CONSTRUCT][ch - ord("1")]
            self.st.set_mode(mode)
            self._notify(f"mode → {mode.value}")
            return True
        if ch == ord("p"):
            order = [Persona.MOONLIGHT, Persona.ZERO_TWO, Persona.NONE]
            i = order.index(self.st.persona) if self.st.persona in order else 0
            p = order[(i + 1) % len(order)]
            self.st.set_persona(p)
            self._notify(f"persona → {p.value}")
            return True
        if ch == ord("f"):
            self._toggle_freeze()
            self._notify(f"animation {'FROZEN' if self.field.freeze else 'running'}")
            return True
        # construct-mode quick keys
        if self.st.mode == Mode.CONSTRUCT:
            return self._construct_key(ch)
        return True

    def _cycle_focus(self, direction):
        names = self.layout.focusable()
        if self._focus not in names:
            self._focus = names[0]
            return
        i = names.index(self._focus)
        self._focus = names[(i + direction) % len(names)]

    def _construct_key(self, ch):
        mapping = {
            ord("a"): "add", ord("d"): "duplicate", ord("x"): "remove",
            ord("h"): "hide", ord("u"): "undo", ord("r"): "redo",
            ord("c"): "clear", ord("s"): "save", ord("l"): "load",
        }
        op = mapping.get(ch)
        if op:
            result = self.cmds.run(f"/construct {op}")
            self._notify(result)
            return True
        return True

    def _palette_key(self, ch):
        if ch == 27:                            # Esc
            self._palette_open = False
            return True
        if ch in (curses.KEY_ENTER, 10, 13):
            entries = self.cmds.palette_entries()
            q = self._palette_query.lower()
            if q:
                entries = [e for e in entries
                           if q in e[0].lower() or q in e[1].lower()]
            if entries and self._palette_sel < len(entries):
                cmd = entries[self._palette_sel][1]
                if cmd:
                    self._notify(self.cmds.run(cmd))
            self._palette_open = False
            return True
        if ch == curses.KEY_UP:
            self._palette_sel = max(0, self._palette_sel - 1)
            return True
        if ch == curses.KEY_DOWN:
            self._palette_sel += 1
            return True
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            self._palette_query = self._palette_query[:-1]
            self._palette_sel = 0
            return True
        if 32 <= ch <= 126:
            self._palette_query += chr(ch)
            self._palette_sel = 0
            return True
        return True

    def _input_key(self, ch):
        if ch == 27:                            # Esc cancel
            self._input_mode = False
            self._input_buf = ""
            return True
        if ch in (curses.KEY_ENTER, 10, 13):
            line = self._input_buf
            self._input_mode = False
            self._input_buf = ""
            self._notify(self.cmds.run(line))
            return True
        if ch == ord("\t"):
            self._input_buf = self.cmds.complete(self._input_buf)
            return True
        if ch == curses.KEY_UP:
            self._input_buf = self.cmds.history_prev(self._input_buf)
            return True
        if ch == curses.KEY_DOWN:
            self._input_buf = self.cmds.history_next(self._input_buf)
            return True
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            self._input_buf = self._input_buf[:-1]
            if not self._input_buf:
                self._input_mode = False
            return True
        if ch == curses.KEY_LEFT:
            return True
        if 32 <= ch <= 126:
            self._input_buf += chr(ch)
            return True
        return True

    # ── helpers ────────────────────────────────────────────────────────
    def _notify(self, msg):
        self._status_msg = str(msg)[:120]
        self._status_until = time.time() + 2.5

    def _toggle_freeze(self):
        self.field.freeze = not self.field.freeze
        return self.field.freeze

    def _toggle_spectrum(self):
        """Toggle the cava FFT feed on/off at runtime."""
        if self.spectrum._proc is not None:
            self.spectrum.stop()
            self.field.spectrum = []
            return False
        self.spectrum.start()
        return True

    def _save_shot(self):
        """Export the current visual frame buffer as a text file."""
        import os
        frame = self._prev_frame
        if frame is None:
            return None
        os.makedirs(os.path.expanduser("~/.hermes/starlight/cockpit_shots"),
                    exist_ok=True)
        path = os.path.expanduser(
            f"~/.hermes/starlight/cockpit_shots/shot_{int(time.time())}.txt")
        with open(path, "w") as f:
            f.write(f"# MOONLIGHT OS cockpit frame — {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"# mode={self.st.mode.value} state={self.st.state.value} "
                    f"persona={self.st.persona.value} scene={self.st.scene.value}\n")
            for y in range(frame.rows):
                f.write("".join(frame.ch[y]).rstrip() + "\n")
        return path

    def _health_line(self):
        snap = self.poller.get() or {}
        h = self.poller.health()
        asr = "up" if snap.get("asr") else "down"
        llm = "up" if snap.get("llm") else "down"
        tts = "up" if snap.get("tts") else "down"
        return f"health {h} · asr:{asr} llm:{llm} tts:{tts}"

    def _gpu_line(self):
        snap = self.poller.get() or {}
        gpu = snap.get("gpu") or {}
        if not gpu:
            return "gpu: n/a"
        return (f"gpu {gpu.get('util_pct',0):.0f}% "
                f"vram {gpu.get('vram_used_mb',0):.0f}/"
                f"{gpu.get('vram_total_mb',0):.0f}MB "
                f"{gpu.get('temp_c',0):.0f}C {gpu.get('power_w',0):.0f}W")

    def _logs_line(self):
        return "logs: tail -f ~/.hermes/starlight/voice.log (external)"


def main():
    import sys
    persona = sys.argv[1] if len(sys.argv) > 1 else "moonlight"
    CockpitApp(persona).run()


if __name__ == "__main__":
    main()
