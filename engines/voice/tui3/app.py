"""Starlight TUI v3 — Jarvis/Ultron futuristic control center.

Layout (default):
  ┌ topbar: title · persona · stage · health · clock ┐
  │ VOICE │        ARC REACTOR (center)      │ PERF  │
  │ wave  │   rotating rings + stage/energy  │ gauges│
  │ wake  │                                   │ lat   │
  ├────────────── TRANSCRIPT / ACTIVITY ─────────────┤
  │ > input                                           │
  └ keybar                                            ┘

Focus cycles: voice → reactor → perf → transcript → events.
Overlays: command palette (Ctrl+P), help (?), doctor, summary.
"""
import curses
import json
import os
import subprocess
import time
from datetime import datetime

from . import theme as T
from . import widgets as W
from . import fx
from . import motion
from .data import Poller, SpectrumFeed
from .commands import Commands
from .panels import EventStream, LatencyTimeline, PhaseTracker, event_category, LEVEL_COLOR
from .extras import (MacroManager, Recents, ThinkingPanel, MouseHandler, Bonsai,
                     SessionRecorder, SessionPlayer, FocusTimer)
from . import settings as S
from .notify import AttentionBridge
from .briefing import Briefing
from .report import MissionReport
from .threats import ThreatBoard
from . import modes as M
from .commentary import Commentary


class App:
    def __init__(self, stdscr, persona=None):
        self.stdscr = stdscr
        # v3.19: load persisted settings. An explicit persona (env var or
        # caller) overrides the saved one; otherwise the saved persona wins.
        self._settings = S.load()
        if persona is None:
            persona = self._settings.get("persona", "moonlight")
        self.persona = persona
        self.poller = Poller(interval=0.4)
        self.commands = Commands(self)

        # ui state
        self.layout = self._settings.get("layout", "default")
        self.focus = None            # None = no panel focused (overview)
        self.focus_order = ["voice", "reactor", "perf", "transcript", "events", "phases"]
        self.palette_open = False
        self.palette_query = ""
        self.palette_sel = 0
        self.help_open = False
        self.overlay_text = None     # (title, [lines]) for doctor/summary
        self.input_buf = ""
        self.input_mode = False
        self.input_history = []        # v3.2: ↑/↓ recall (shell-style)
        self._hist_idx = None
        self._hist_saved = ""
        self.notifications = []      # (ts, msg, level)
        self.transcript = []         # (role, text, ts)
        self._seen_events = set()

        # prefs (v2 parity) — v3.19: seeded from persisted settings
        self.speak = self._settings.get("speak", True)
        self.privacy = self._settings.get("privacy", False)
        self.animation = self._settings.get("animation", "full")
        self.borderless = self._settings.get("borderless", False)
        self.high_contrast = self._settings.get("high_contrast", False)
        self.density = self._settings.get("density", "normal")
        self.mouse = self._settings.get("mouse", False)

        self.t0 = time.time()
        self.running = True
        self._last_stage = "IDLE"

        # extended panels
        self.events = EventStream()
        self.timeline = LatencyTimeline()
        self.phases = PhaseTracker()          # v3.5: neural phase tracker
        self.log_search_mode = False   # typing into event search
        self.log_search_buf = ""

        # v3.1: macros, recents, mouse, cinematic fx
        self.macros = MacroManager()
        self.recents = Recents()
        self.mouse_h = MouseHandler(
            on_click=self._on_mouse_click,
            on_scroll_up=self._on_scroll_up,
            on_scroll_down=self._on_scroll_down,
        )
        self.boot_t0 = time.monotonic()
        self._booted = False           # set once boot overlay finishes
        self._splash = None            # (t0, persona) while suit-up splash runs
        self.panel_rects = {}          # key -> (y, x, w, h) for click-focus
        self._glitch_until = 0.0       # monotonic ts while ERROR glitch runs
        self._last_health = "NOMINAL"
        self._last_stage = "IDLE"      # v3.8: stage-transition shockwave trigger
        self.voice_meter = motion.VoiceMeter()   # v3.8: VU ballistics
        self.shockwave = motion.Shockwave()      # v3.8: wake ignition ripple
        # v3.9: typewriter reveal for live AI responses
        self._tw_text = None           # response currently being revealed
        self._tw_t0 = 0.0              # monotonic start of reveal
        self._tw_cps = 90.0            # chars per second
        # v3.11 (wave-2): keystroke ripples + Konami "Protocol 02" egg
        self._ripples = []             # (x, y, t0) expanding input ripples
        self._sparkles = []            # (x, y, t0, drift) typing sparkle trail (v4.2)
        self._konami_buf = []          # recent arrow/letter keys for Konami detect
        self._konami_until = 0.0       # monotonic ts while Protocol 02 hijack runs
        self._toast_springs = {}       # v3.3: slide-in springs per toast
        self._gpu_spring = motion.Spring(0.0)   # v3.3: GPU needle physics
        self._lat_spring = motion.Spring(0.0)   # v3.3: hero latency digits
        # v3.12 (wave-2 #3): idle circuit-pipes screensaver
        self._last_key_t = time.monotonic()
        self._pipes = fx.CircuitPipes()
        self._screensaver_on = False
        self.idle_screensaver = self._settings.get("idle_screensaver", True)
        self.idle_after = float(self._settings.get("idle_after", 45.0))
        # v3.13 (wave-2 #5): Lorenz attractor while thinking
        self._lorenz = fx.LorenzThought()
        self._lorenz_active = False
        # v3.14 (wave-2 #2): FFT spectrum feed (cava subprocess)
        self.spectrum = None
        self.enable_spectrum = self._settings.get("enable_spectrum", True)
        # v3.15 (wave-2 #8): parallax starfield behind the glass
        self._starfield = fx.Starfield(n=60)
        self.enable_starfield = self._settings.get("enable_starfield", True)
        # v3.16 (wave-2 #6): aurora wash — deepest backdrop layer
        self._aurora = fx.AuroraWash(coarse=4)
        self.enable_aurora = self._settings.get("enable_aurora", True)
        # v3.17 (wave-2 #7): bonsai companion — grows one branch per turn
        self.bonsai = Bonsai()
        self._last_turn_count = None   # set on first snapshot (no catch-up)
        # v3.18 (wave-2 #1): session replay theater
        self.recorder = SessionRecorder()
        self.replay = None             # active SessionPlayer (overlay mode)
        self._replay_last_tick = None
        # v3.20 (wave-3 #1): desktop attention bridge (OSC 9 / OSC 555)
        self.attention = AttentionBridge(
            enabled=self._settings.get("notify_enabled", True),
            when=self._settings.get("notify_when", "unfocused"),
        )
        # v3.21 (wave-3 #3): morning briefing (weather + stats + focus)
        self.briefing = Briefing()
        self.briefing.refresh_weather()   # start fetching immediately
        # v3.22 (wave-3 #4): focus protocol — persona-coached deep-work timer
        self.focus_timer = FocusTimer()
        self.focus_timer.on_event(self._focus_event)
        # v3.23 (wave-3 #5): mission report — quit-time debrief card
        self.report = MissionReport()
        # v3.24 (wave-3 #6): threat board — per-process CPU/GPU offenders
        self.threats = ThreatBoard()
        self.threats_open = False
        self._threat_confirm = False   # awaiting kill confirmation
        # v3.25 (wave-3 #7): mission modes — named layout presets
        self.mode = self._settings.get("mode", "")
        # re-apply the persisted mode so the HUD comes back in the same
        # mode (overrides the individual layout/toggle settings above)
        if self.mode:
            try:
                M.apply_mode(self, self.mode)
            except Exception:
                pass
        # v3.26 (wave-3 #8): calm mode — accessibility bundle. Reduced
        # motion (freeze animation, keep color) + high contrast + a
        # permanent text status line. Applied last so it wins.
        self.calm_mode = self._settings.get("calm_mode", False)
        if self.calm_mode:
            self._apply_calm(True)
        # v3.27 (wave-3 persona A): telemetry-driven dual commentary —
        # the suit comments on what you actually do, in character.
        self.commentary = Commentary(persona=self.persona)
        self.commentary.muted = not self._settings.get("commentary", True)
        self._last_gpu_util = 0.0
        self._wake_prev_stage = None
        # v4.1 (wave-4 #2): Lumi — tiny light-spirit companion mascot
        self._lumi = fx.Lumi()
        self.enable_lumi = self._settings.get("enable_lumi", True)

    # ── lifecycle ───────────────────────────────────────────────────────
    def run(self):
        # v3.11 fix: use timeout() instead of nodelay(). nodelay returns ESC
        # immediately without waiting for the rest of an escape sequence, so
        # arrow keys never assemble into KEY_UP/DOWN/LEFT/RIGHT (they arrive
        # as raw 27,91,65). timeout(50) blocks up to 50ms — long enough for
        # curses to assemble multi-byte sequences, short enough to stay
        # non-blocking — and also paces the loop, replacing the sleep below.
        self.stdscr.keypad(True)
        self.stdscr.timeout(50)
        curses.curs_set(0)
        T.init_colors(self.persona)
        if self.mouse:
            self.mouse_h.enable(self.stdscr)
        self.poller.start()
        # v3.14: start the cava FFT feed (degrades silently if cava missing)
        if self.enable_spectrum:
            try:
                self.spectrum = SpectrumFeed(bars=16)
                self.spectrum.start()
            except Exception:
                self.spectrum = None
        try:
            while self.running:
                # Per-frame guards: ANY draw/input error (odd geometry,
                # resize races, terminfo quirks) must never kill the TUI.
                try:
                    self._handle_input()
                except Exception:
                    self._log_crash("input")
                # v3.20 (wave-3 cheap win): DEC synchronized output — buffer
                # the whole frame and commit atomically so fast frames never
                # tear. foot implements this. _sync_end MUST run even if
                # _draw raises, or the terminal stays stuck in buffered mode
                # and every later frame goes invisible.
                self._sync_begin()
                try:
                    self._draw()
                except Exception:
                    self._log_crash("draw")
                    try:
                        self.stdscr.erase()
                    except Exception:
                        pass
                finally:
                    self._sync_end()
                # getch timeout(50) paces the loop at ~20fps; no extra sleep
        finally:
            # v3.28 (wave-3 persona B): goodnight protocol — the persona
            # signs off in character before blackout. Runs while curses is
            # still live; best-effort, never blocks or breaks exit.
            try:
                self._goodnight()
            except Exception:
                pass
            self._save_settings()   # v3.19: persist prefs on exit
            self.poller.stop()
            if self.spectrum is not None:
                try:
                    self.spectrum.stop()
                except Exception:
                    pass

    def _goodnight(self):
        """v3.28: quit-time sign-off ritual (bookend to the suit-up splash).

        moonlight: the reactor collapses into a crescent-moon glyph that
        fades with a slow aurora breath.
        zero_two: a magenta glitch 'kiss mark' (♥ corrupted by one glitch
        burst) stamped over the reactor with 'mua~ goodnight, darling'.
        Short (~1.6s), fixed-frame, fully exception-safe.
        """
        maxy, maxx = self.stdscr.getmaxyx()
        cx, cy = maxx // 2, maxy // 2
        frames = 8
        for i in range(frames):
            try:
                self.stdscr.erase()
                fade = curses.A_DIM if i > frames // 2 else curses.A_BOLD
                if self.persona == "zero_two":
                    # glitch kiss: ♥ with a corrupted char mid-sequence
                    kiss = "♥" if i != frames // 2 else "▓"
                    self.stdscr.addstr(cy, cx - 1, kiss,
                                       self._a("primary", fade))
                    msg = "mua~ goodnight, darling"
                    self.stdscr.addstr(cy + 2, cx - len(msg) // 2, msg,
                                       self._a("primary", curses.A_DIM))
                else:
                    # crescent moon collapsing to a point
                    moon = "🌙" if i < frames - 2 else "·"
                    self.stdscr.addstr(cy, cx - 1, moon,
                                       self._a("primary", fade))
                    msg = "goodnight. steady as moonlight."
                    self.stdscr.addstr(cy + 2, cx - len(msg) // 2, msg,
                                       self._a("muted", curses.A_DIM))
                self.stdscr.refresh()
            except Exception:
                pass
            time.sleep(0.2)

    def _log_crash(self, where):
        """Append tracebacks to ~/.hermes/starlight/tui3_crash.log; survive."""
        import traceback
        try:
            os.makedirs(os.path.expanduser("~/.hermes/starlight"), exist_ok=True)
            with open(os.path.expanduser("~/.hermes/starlight/tui3_crash.log"), "a") as f:
                f.write(f"\n[{time.strftime('%m-%d %H:%M:%S')}] {where}\n")
                f.write(traceback.format_exc())
        except Exception:
            pass

    # ── theming ─────────────────────────────────────────────────────────
    def apply_persona_theme(self, persona):
        self.persona = persona
        # v3.6: live RGB crossfade on truecolor, instant ANSI swap otherwise
        T.switch_persona(persona)

    def _a(self, name, extra=0):
        attr = T.A(name)
        if self.high_contrast and name in ("muted", "chrome"):
            attr = T.A("text")
        return attr | extra

    # ── input ───────────────────────────────────────────────────────────
    def _handle_input(self):
        try:
            ch = self.stdscr.getch()
        except Exception:
            ch = -1
        if ch == -1:
            return
        # v3.12: any real key resets the idle clock; a keypress while the
        # screensaver is up just wakes the HUD (swallowed, not acted on)
        self._last_key_t = time.monotonic()
        if self._screensaver_on:
            self._screensaver_on = False
            self._pipes.reset()
            self.stdscr.clear()
            return
        if ch == curses.KEY_RESIZE:
            return
        if ch == getattr(curses, "KEY_MOUSE", -2) and self.mouse_h.enabled:
            self.mouse_h.handle(ch)
            return

        # v3.18: replay theater captures all keys while active
        if self.replay is not None:
            self._replay_key(ch)
            return

        # v3.24: threat board captures keys while open
        if self.threats_open:
            self._threat_key(ch)
            return

        # v3.11: track the Konami code on EVERY key, any mode
        if self._konami_track(ch):
            return

        # overlays capture keys first
        if self.palette_open:
            self._palette_key(ch)
            return
        if self.overlay_text is not None:
            if ch in (27, ord("q"), ord("\n"), ord(" ")):  # esc/q/enter/space
                self.overlay_text = None
            return
        if self.help_open:
            if ch in (27, ord("?"), ord("q"), ord("h")):
                self.help_open = False
            return

        if self.input_mode:
            self._input_key(ch)
            # v3.11: every keystroke drops a ripple at the input cursor
            if self.input_mode and self.animation != "off":
                self._spawn_ripple()
                self._spawn_sparkle()   # v4.2: sparkle trail
            return

        # global keys
        if ch in (3,):  # Ctrl+C
            self.running = False
        elif ch == 12:  # Ctrl+L — force full redraw (v3.2)
            self.stdscr.clear()
        elif ch == 16:  # Ctrl+P
            self.palette_open = True
            self.palette_query = ""
            self.palette_sel = 0
        elif ch == ord("\t"):
            self._cycle_focus(1)
        elif ch == curses.KEY_BTAB:
            self._cycle_focus(-1)
        elif ch == 27:  # Esc
            self.focus = None
        elif ch == ord("?"):
            self.help_open = True
        elif ch == ord("/"):
            self.input_mode = True
            self.input_buf = "/"
        elif ch == 20:  # Ctrl+T — mute toggle (v3.2: was bare 'm')
            self.commands.cmd_q("")
        elif ch == 6:   # Ctrl+F — cycle event filter (was bare 'f')
            self.events.cycle_category()
            self.notify(f"events filter → {self.events.category}", "info")
        elif ch == 5:   # Ctrl+E — events stream (was bare 'e')
            self.focus = "events"
        elif ch in (curses.KEY_PPAGE, curses.KEY_NPAGE) and self.focus == "events":
            # v3.2: keyboard scroll (j/k removed — they shadowed type-to-talk)
            if ch == curses.KEY_PPAGE:
                self._on_scroll_up()
            else:
                self._on_scroll_down()
        elif ch == ord("1"):
            self.commands.cmd_layout("default")
        elif ch == ord("2"):
            self.commands.cmd_layout("voice")
        elif ch == ord("3"):
            self.commands.cmd_layout("debug")
        elif ch == ord("4"):
            self.commands.cmd_layout("performance")
        elif ch == ord("5"):
            self.commands.cmd_layout("minimal")
        elif ch == ord("6"):
            self.commands.cmd_layout("line")
        elif ch == ord("0"):
            self.focus = None
        elif 32 <= ch <= 126:
            # type-to-talk: any printable char opens the input (spec §2).
            # MUST come last so it never shadows shortcut keys above.
            self.input_mode = True
            self.input_buf = chr(ch)

    def _cycle_focus(self, direction):
        if self.focus is None:
            self.focus = self.focus_order[0] if direction > 0 else self.focus_order[-1]
            return
        try:
            i = self.focus_order.index(self.focus)
        except ValueError:
            i = 0
        self.focus = self.focus_order[(i + direction) % len(self.focus_order)]

    def _input_key(self, ch):
        if ch in (10, 13):  # Enter
            text = self.input_buf.strip()
            self.input_mode = False
            self.input_buf = ""
            self._hist_idx = None
            if text:
                if not self.input_history or self.input_history[-1] != text:
                    self.input_history.append(text)
                    del self.input_history[:-64]
                self._submit(text)
        elif ch == 27:  # Esc
            self.input_mode = False
            self.input_buf = ""
            self._hist_idx = None
        elif ch == curses.KEY_UP:      # v3.2: history recall
            if self.input_history:
                if self._hist_idx is None:
                    self._hist_saved = self.input_buf
                    self._hist_idx = len(self.input_history) - 1
                else:
                    self._hist_idx = max(0, self._hist_idx - 1)
                self.input_buf = self.input_history[self._hist_idx]
        elif ch == curses.KEY_DOWN:
            if self._hist_idx is not None:
                self._hist_idx += 1
                if self._hist_idx >= len(self.input_history):
                    self._hist_idx = None
                    self.input_buf = self._hist_saved
                else:
                    self.input_buf = self.input_history[self._hist_idx]
        elif ch in (127, curses.KEY_BACKSPACE, 8):
            self.input_buf = self.input_buf[:-1]
            if not self.input_buf:
                self.input_mode = False
        elif 32 <= ch <= 126:
            self.input_buf += chr(ch)

    def _submit(self, text):
        if text.startswith("/"):
            self.recents.add(text)
            if self.commands.handle(text):
                self.macros.record(text)   # no-op unless recording
        else:
            self.send_chat(text)

    def send_chat(self, text):
        """Send a chat turn to the voice loop."""
        self.transcript.append(("user", text, time.time()))
        self.recorder.record("user", text)   # v3.18: replay theater
        self.notify("sending…", "info")

        def _do():
            import urllib.request
            try:
                req = urllib.request.Request(
                    "http://127.0.0.1:8760/chat",
                    data=json.dumps({"text": text, "speak": self.speak, "wait": True}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                r = json.loads(urllib.request.urlopen(req, timeout=60).read())
                resp = r.get("response", "")
                self.transcript.append(("assistant", resp, time.time()))
                self.recorder.record("assistant", resp)   # v3.18
                lat = r.get("latency")
                self.notify(f"reply in {lat:.2f}s" if lat else "reply", "ok")
            except Exception as e:
                self.transcript.append(("error", f"{e}", time.time()))
                self.recorder.record("error", f"{e}")     # v3.18
                self.notify(f"chat failed: {e}", "crit")

        import threading
        threading.Thread(target=_do, daemon=True).start()

    # ── palette ─────────────────────────────────────────────────────────
    def _palette_key(self, ch):
        entries = self._palette_filtered()
        if ch == 27:  # Esc
            self.palette_open = False
        elif ch in (10, 13):  # Enter
            if entries:
                label, group, action = entries[self.palette_sel % len(entries)]
                self.palette_open = False
                self.commands.handle(action)
        elif ch == curses.KEY_UP:
            self.palette_sel = max(0, self.palette_sel - 1)
        elif ch == curses.KEY_DOWN:
            self.palette_sel = min(len(entries) - 1, self.palette_sel + 1)
        elif ch in (127, curses.KEY_BACKSPACE, 8):
            self.palette_query = self.palette_query[:-1]
            self.palette_sel = 0
        elif 32 <= ch <= 126:
            self.palette_query += chr(ch)
            self.palette_sel = 0

    def _palette_filtered(self):
        entries = list(self.commands.palette_entries())
        # v3.1: recents, favorites and macros float to the top of the palette
        extra = []
        for name, cmds in sorted(self.macros.list().items()):
            extra.append((f"macro ▸ {name} ({len(cmds)} steps)", "MACRO", f"/macro run {name}"))
        for c in self.recents.favs(8):
            extra.append((c, "FAV", c))
        for c in self.recents.recent(6):
            extra.append((c, "RECENT", c))
        entries = extra + entries
        q = self.palette_query.lower().strip()
        if not q:
            return entries
        scored = []
        for e in entries:
            label = e[0].lower()
            if q in label:
                # rank: prefix > word-boundary > substring position
                if label.startswith(q):
                    score = 0
                elif any(w.startswith(q) for w in label.split()):
                    score = 1
                else:
                    score = 2 + label.index(q) / len(label)
                scored.append((score, e))
        scored.sort(key=lambda x: x[0])
        return [e for _, e in scored]

    # ── app hooks used by Commands ──────────────────────────────────────
    def set_focus(self, name):
        mapping = {"log": "events", "turn": "transcript", "config": "perf"}
        self.focus = mapping.get(name, name)
        if self.layout == "minimal" and self.focus:
            self.layout = "default"

    def toggle_help(self):
        self.help_open = not self.help_open

    # ── mouse callbacks (v3.1) ──────────────────────────────────────────
    def _on_mouse_click(self, y, x):
        for key, (py, px, pw, ph) in self.panel_rects.items():
            if py <= y < py + ph and px <= x < px + pw:
                self.set_focus(key)
                return

    def _on_scroll_up(self):
        self.events.scroll += 1
        self.events.follow = False

    def _on_scroll_down(self):
        self.events.scroll = max(0, self.events.scroll - 1)
        if self.events.scroll == 0:
            self.events.follow = True

    # ── notifications ───────────────────────────────────────────────────
    def notify(self, msg, level="info"):
        self.notifications.append((time.time(), msg, level))
        if len(self.notifications) > 50:
            self.notifications.pop(0)

    # ── v3.19: settings persistence ─────────────────────────────────────
    def _save_settings(self):
        """Persist current prefs so the HUD comes back as you left it."""
        self._settings.update({
            "persona": self.persona,
            "layout": self.layout,
            "animation": self.animation,
            "borderless": self.borderless,
            "high_contrast": self.high_contrast,
            "density": self.density,
            "mouse": self.mouse,
            "speak": self.speak,
            "privacy": self.privacy,
            "enable_spectrum": self.enable_spectrum,
            "enable_starfield": self.enable_starfield,
            "enable_aurora": self.enable_aurora,
            "idle_screensaver": self.idle_screensaver,
            "idle_after": self.idle_after,
            "notify_enabled": self.attention.enabled,
            "notify_when": self.attention.when,
            "mode": self.mode,
            "calm_mode": self.calm_mode,
            "commentary": not self.commentary.muted,
            "enable_lumi": self.enable_lumi,
        })
        S.save(self._settings)

    # ── v3.20: synchronized output + OSC 52 yank ────────────────────────
    def _sync_begin(self):
        """DEC synchronized output: begin buffered frame.

        Uses the de-facto standard private mode 2026 (CSI ? 2026 h) that
        foot, kitty, wezterm and alacritty all implement — NOT the older
        DCS form, which foot ignores.
        """
        try:
            import sys
            sys.stdout.write("\x1b[?2026h")
            sys.stdout.flush()
        except Exception:
            pass

    def _sync_end(self):
        """DEC synchronized output: commit the buffered frame atomically."""
        try:
            import sys
            sys.stdout.write("\x1b[?2026l")
            sys.stdout.flush()
        except Exception:
            pass

    def yank_last_reply(self):
        """v3.20 (wave-3 cheap win): OSC 52 — copy the last assistant reply
        to the Wayland clipboard via the terminal. foot implements OSC 52."""
        last = None
        for role, text, _ts in reversed(self.transcript):
            if role == "assistant":
                last = text
                break
        if not last:
            self.notify("nothing to copy yet", "info")
            return
        import base64
        b64 = base64.b64encode(last.encode("utf-8")).decode("ascii")
        try:
            self.attention._write_tty(f"\x1b]52;c;{b64}\x07")
            self.notify("copied to clipboard", "ok")
        except Exception:
            self.notify("clipboard write failed", "warn")

    # ── v3.22: focus protocol event hook ────────────────────────────────
    def _focus_event(self, state, key):
        """Persona coaches at focus start / break / end; desktop ping too."""
        line = self.focus_timer.line(self.persona, key)
        if line:
            self.transcript.append(("assistant", line, time.time()))
            self.recorder.record("assistant", line)
        if key == "start":
            self.notify(f"◉ focus — {self.focus_timer.remaining_mmss}", "ok")
        elif key == "break":
            self.notify("☕ break time", "info")
            self.attention.notify("Starlight", "focus break — stretch")
        # phase completions also ping the desktop when unfocused
        self.attention.notify("Starlight", f"focus: {state}")
        # v3.27: commentary reacts to a completed focus protocol
        if key == "break" and state in ("break", "long_break"):
            self._speak_commentary("focus_done")

    # ── v3.27: telemetry-driven commentary ──────────────────────────────
    def _speak_commentary(self, trigger):
        """Maybe speak an in-character commentary line for a real event.

        Gated by per-trigger cooldown + mute inside Commentary. Lines go
        to the transcript (and recorder) as assistant speech, so they read
        as the persona talking — never as noise.
        """
        try:
            self.commentary.set_persona(self.persona)
            line = self.commentary.comment(trigger)
            if line:
                self.transcript.append(("assistant", line, time.time()))
                self.recorder.record("assistant", line)
        except Exception:
            pass

    # ── v3.26: calm mode (accessibility) ────────────────────────────────
    def _apply_calm(self, on):
        """Apply or lift the calm-mode accessibility bundle.

        Reduced motion: freeze all animation (state stays readable via
        color + text). High contrast: remap muted/chrome to full text.
        A permanent text status line mirrors the voice lifecycle so every
        animated state has a text-readable twin.
        """
        self.calm_mode = bool(on)
        if on:
            self._pre_calm_animation = getattr(self, "_pre_calm_animation", self.animation)
            self.animation = "off"          # freeze motion, keep color
            self.high_contrast = True
            self.enable_starfield = False   # no drifting backdrop
            self.enable_aurora = False
        else:
            self.animation = getattr(self, "_pre_calm_animation", "full")
            self.high_contrast = self._settings.get("high_contrast", False)

    def _draw_status_line(self, maxx, stage):
        """v3.26: permanent text status line (calm mode). Mirrors the
        voice lifecycle as plain text so state is readable without motion."""
        label, color, glyph = T.STAGE_STYLE.get(stage, T.STAGE_STYLE["IDLE"])
        txt = f" status: {label.lower()} "
        W.text(self.stdscr, 1, 1, txt, self._a(color, curses.A_BOLD))

    # ── drawing ─────────────────────────────────────────────────────────
    def _draw(self):
        self.stdscr.erase()
        maxy, maxx = self.stdscr.getmaxyx()
        # v3.22: advance the focus protocol state machine every frame
        try:
            self.focus_timer.tick()
        except Exception:
            pass
        # v3.23: capture the mission-report baseline on first perf data
        try:
            if self.report._base_turns is None:
                self.report.baseline((self.poller.get() or {}).get("perf") or {})
        except Exception:
            pass
        # v3.4: line mode is FOR tiny windows — relax the size guard for it
        if self.layout == "line":
            if maxy < 2 or maxx < 20:
                self.stdscr.refresh()
                return
        elif maxy < 10 or maxx < 40:
            W.text(self.stdscr, 0, 0, "terminal too small", self._a("warn"))
            self.stdscr.refresh()
            return

        # cinematic boot sequence (v3.1) — runs once, ~1.8s
        if self.animation != "off":
            p = fx.boot_progress(self.boot_t0)
            if p < 1.0:
                fx.boot_overlay(self.stdscr, p)
                self.stdscr.refresh()
                return

        # v3.12 (wave-2 #3): idle circuit-pipes screensaver. After
        # idle_after seconds with no keypress, the HUD dissolves into
        # slow-growing PCB traces; any key wakes it (handled in _handle_input).
        if (self.idle_screensaver and self.animation != "off"
                and time.monotonic() - self._last_key_t > self.idle_after):
            if not self._screensaver_on:
                self._screensaver_on = True
                self._pipes.reset()
            self._pipes.tick(self.stdscr, maxy, maxx)
            W.text(self.stdscr, maxy - 1, 2,
                   "· standby — press any key ·", self._a("chrome"))
            self.stdscr.refresh()
            return
        if not self._booted:
            self._booted = True
            self.notify(T.persona_line(self.persona, "boot"), "ok")

        # persona suit-up splash (v3.2) — brief full-screen moment
        if self._splash is not None and self.animation != "off":
            st0, sp_persona = self._splash
            sp = fx.boot_progress(st0, fx.SPLASH_SECONDS)
            if sp < 1.0:
                fx.persona_splash(self.stdscr, sp, sp_persona)
                self.stdscr.refresh()
                return
            self._splash = None

        snap = self.poller.get()
        stage = self.poller.stage()
        health = self.poller.health()
        t = time.time() - self.t0

        # v3.6: advance the persona palette crossfade (no-op when idle)
        T.tick_crossfade()

        # v3.8: audio-reactive ballistics — smooth mic energy + VAD bloom,
        # and fire a shockwave when the loop ignites a new stage
        cap = (snap.get("stats") or {}).get("capture") or {}
        vad = (snap.get("stats") or {}).get("vad") or {}
        self.voice_meter.update(cap.get("rms", 0.0), bool(vad.get("is_speaking")))
        if stage != self._last_stage:
            if stage in ("LISTENING", "THINKING", "SPEAKING") and self.animation != "off":
                self.shockwave.fire()
            self._last_stage = stage

        # glitch trigger: entering ERROR stage or CRITICAL health
        now_m = time.monotonic()
        if (stage == "ERROR" or health == "CRITICAL") and self.animation != "off":
            if stage != self._last_stage or health != self._last_health:
                self._glitch_until = now_m + 0.6
        self._last_stage = stage
        self._last_health = health

        # v3.17 (wave-2 #7): bonsai grows one branch per completed voice
        # turn. Baseline on first snapshot so a restart never causes a
        # growth catch-up storm.
        tc = (snap.get("perf") or {}).get("turn_count")
        if tc is not None:
            if self._last_turn_count is None:
                self._last_turn_count = tc
            elif tc > self._last_turn_count:
                self.bonsai.grow(tc - self._last_turn_count)
                self._last_turn_count = tc
                # v3.20: a voice turn finished — ping the desktop if the
                # window is unfocused (debounced inside the bridge)
                self.attention.notify("Starlight", "turn complete")
                # v3.27: commentary reacts to a completed turn
                self._speak_commentary("turn_complete")

        # v3.20: error / critical health → desktop attention
        if stage == "ERROR" or health == "CRITICAL":
            self.attention.notify("Starlight ⚠", f"{stage} · {health}")
            # v3.27: commentary reacts to errors (cooldown-gated)
            self._speak_commentary("error")

        # v3.27: wake-word commentary — no discrete wake flag over HTTP,
        # so we key on the stage transition INTO LISTENING (which follows a
        # wake). Cooldown-gated inside Commentary.
        if stage == "LISTENING" and self._wake_prev_stage not in (None, "LISTENING"):
            self._speak_commentary("wake")
        self._wake_prev_stage = stage
        # GPU util comes from the Poller's direct nvidia-smi read (v3.3)
        gpu = snap.get("gpu") or {}
        util = gpu.get("util_pct", 0)
        try:
            util = float(util)
        except Exception:
            util = 0.0
        if util >= 90 and self._last_gpu_util < 90:
            self._speak_commentary("gpu_spike")
        self._last_gpu_util = util

        self._draw_topbar(maxx, stage, health)

        # v3.26: calm mode draws a permanent text status line under the bar
        if self.calm_mode:
            self._draw_status_line(maxx, stage)

        # v3.18: replay theater takes over the whole screen while active
        if self.replay is not None:
            self._draw_replay(maxy, maxx)
            return

        # v3.24: threat board takes over the whole screen while open
        if self.threats_open:
            self._draw_threats(maxy, maxx)
            return

        if self.layout == "line":
            # v3.4: one-line eyes-up strip (no topbar/input/keybar chrome)
            self.stdscr.erase()
            self._draw_line(maxy, maxx, snap, stage, health)
            self._draw_notifications(maxy, maxx)
            self.stdscr.refresh()
            return

        if self.layout == "minimal":
            self._draw_minimal(maxy, maxx, snap, stage, t)
        else:
            self._draw_main(maxy, maxx, snap, stage, health, t)

        self._draw_input(maxy, maxx)
        self._draw_keybar(maxy, maxx)
        self._draw_notifications(maxy, maxx)

        # ambient fx layers (v3.1) — faint, behind overlays
        if self.animation == "full":
            fx.scanlines(self.stdscr, 0, 0, maxy, maxx, t * 2.0)

        # v3.3: dim the field under any open modal (glass depth cue)
        if self.palette_open or self.help_open or self.overlay_text is not None:
            self._dim_field(maxy, maxx)

        # overlays on top
        if self.palette_open:
            self._draw_palette(maxy, maxx)
        if self.help_open:
            self._draw_help(maxy, maxx)
        if self.overlay_text is not None:
            self._draw_overlay(maxy, maxx)

        # alert mode: flash frame on CRITICAL
        if health == "CRITICAL" and self.animation != "off":
            if int(t * 2) % 2 == 0:
                self._flash_border(maxy, maxx)

        # glitch burst while the window is live (v3.1)
        if now_m < self._glitch_until:
            fx.glitch_burst(self.stdscr, maxy, maxx, int(now_m * 1000))

        # v3.11 (wave-2): keystroke ripples + Konami Protocol 02 hijack
        if self.animation != "off":
            self._draw_ripples(maxy, maxx)
            self._draw_sparkles(maxy, maxx)   # v4.2: typing sparkle trail
        if now_m < self._konami_until:
            self._draw_konami(maxy, maxx)

        self.stdscr.refresh()

    def _moon_glyph(self):
        """v3.11 (wave-2): real lunar phase glyph, pure stdlib math.
        Synodic month from a known new-moon epoch; 8-phase glyph wheel."""
        synodic = 29.53058867
        epoch = datetime(2000, 1, 6, 18, 14)      # known new moon (UTC)
        days = (datetime.utcnow() - epoch).total_seconds() / 86400.0
        phase = (days % synodic) / synodic         # 0=new .. 0.5=full
        idx = int((phase * 8) + 0.5) % 8
        return "🌑🌒🌓🌔🌕🌖🌗🌘"[idx]

    def _draw_topbar(self, maxx, stage, health):
        label, color, glyph = T.STAGE_STYLE.get(stage, T.STAGE_STYLE["IDLE"])
        hlabel, hcolor = T.HEALTH_STYLE.get(health, T.HEALTH_STYLE["NOMINAL"])
        clock = datetime.now().strftime("%H:%M:%S")

        W.text(self.stdscr, 0, 1, "◈ STARLIGHT ENGINE", self._a("primary", curses.A_BOLD))
        W.text(self.stdscr, 0, 20, f"· {self.persona}", self._a("muted"))
        W.text(self.stdscr, 0, 20 + len(self.persona) + 4, f"{glyph} {label}",
               self._a(color, curses.A_BOLD))
        # macro recording badge (v3.1)
        if self.macros.recording:
            W.text(self.stdscr, 0, maxx // 2 - 3, "● REC",
                   self._a("crit", curses.A_BOLD))
        # right side: moon phase + health + uptime + clock (v3.2/v3.11)
        up = int(time.time() - self.t0)
        upstr = f"{up // 3600:d}:{(up % 3600) // 60:02d}:{up % 60:02d}" if up >= 3600 \
            else f"{up // 60:02d}:{up % 60:02d}"
        right = f"{self._moon_glyph()} {hlabel} · up {upstr} · {clock} "
        W.text(self.stdscr, 0, max(0, maxx - len(right) - 1), right, self._a(hcolor))

    def _draw_main(self, maxy, maxx, snap, stage, health, t):
        # vertical budget: topbar(1) + main + transcript + input(1) + keybar(1)
        top = 2
        input_h = 1
        keybar_h = 1
        transcript_h = max(5, (maxy - top - input_h - keybar_h) // 3)
        main_h = maxy - top - transcript_h - input_h - keybar_h
        main_y = top

        # v3.16 (wave-2 #6): aurora wash — deepest backdrop layer, drawn
        # first so the starfield (v3.15) and every panel sit on top of it.
        # Thin drifting ribbons of persona light; panels overwrite, so it
        # only glows in the gaps. Atmosphere, not clutter.
        if self.enable_aurora and self.animation == "full":
            self._aurora.tick(self.stdscr, 0, 0, maxy, maxx, t)

        # v3.15 (wave-2 #8): parallax starfield — drawn over the aurora,
        # under every panel; stars survive only in the gaps (keylines,
        # reactor voids, chrome), making the glass feel deep.
        if self.enable_starfield and self.animation == "full":
            self._starfield.tick(self.stdscr, 0, 0, maxy, maxx)

        if self.layout == "debug":
            # left: voice+perf stacked; right: events stream
            # bottom: latency timeline | live conversation strip
            usable = maxy - top - input_h - keybar_h
            bottom_h = max(4, usable // 4)
            upper_h = usable - bottom_h
            left_w = max(24, maxx // 2)
            half = upper_h // 2
            self._draw_voice_panel(main_y, 0, left_w, half, snap, t)
            self._draw_perf_panel(main_y + half, 0, left_w, upper_h - half,
                                  snap, t)
            self.events.draw(self.stdscr, main_y, left_w, maxx - left_w, upper_h,
                             snap.get("events", []), self.focus == "events",
                             self._a, title_extra=self._search_hint())
            ty = main_y + upper_h
            # v3.5: bottom row = timeline | neural phases | convo/thinking
            tl_w = int(maxx * 0.40)
            ph_w = int(maxx * 0.32)
            self.timeline.draw(self.stdscr, ty, 0, tl_w, bottom_h,
                               self.poller, snap.get("perf") or {}, self._a)
            self.phases.draw(self.stdscr, ty, tl_w, ph_w, bottom_h,
                             snap.get("perf") or {}, self._a,
                             focused=self.focus == "phases")
            cx0 = tl_w + ph_w
            # reasoning stream takes the corner when the model thinks
            thinking = snap.get("thinking") or {}
            if thinking.get("active") or thinking.get("text") or thinking.get("last_text"):
                ThinkingPanel.draw(self.stdscr, ty, cx0, maxx - cx0, bottom_h,
                                   thinking, self._a)
            else:
                self._draw_convo_strip(ty, cx0, maxx - cx0, bottom_h, snap)
            return

        # v3.4: adaptive breakpoints — drop panels as width shrinks
        # (research #10: btop-style responsive tiers at 80/100 cols)
        if maxx < 80:
            # tier 3: reactor only + transcript below
            self._draw_reactor(main_y, 0, maxx, main_h, snap, stage, t)
        elif maxx < 100:
            # tier 2: voice + reactor (perf dropped)
            voice_w = max(16, maxx // 4)
            self._draw_voice_panel(main_y, 0, voice_w, main_h, snap, t)
            self._draw_reactor(main_y, voice_w, maxx - voice_w, main_h,
                               snap, stage, t)
        else:
            # tier 1 (full): voice | reactor | perf — v3.7: 1-cell gaps +
            # keylines so the columns read as one connected instrument cluster
            voice_w = max(16, maxx // 5)
            perf_w = max(20, maxx // 4)
            reactor_w = maxx - voice_w - perf_w - 2   # 2 gap cells

            vx, rx, px = 0, voice_w + 1, voice_w + 1 + reactor_w + 1
            self._draw_voice_panel(main_y, vx, voice_w, main_h, snap, t)
            self._draw_reactor(main_y, rx, reactor_w, main_h, snap, stage, t)
            self._draw_perf_panel(main_y, px, perf_w, main_h, snap, t)
            if not self.borderless:
                W.keyline(self.stdscr,
                          [(main_y, vx, voice_w, main_h),
                           (main_y, rx, reactor_w, main_h),
                           (main_y, px, perf_w, main_h)],
                          self._a("chrome"))

        ty = main_y + main_h
        if self.focus == "events" or self.log_search_mode:
            self.events.draw(self.stdscr, ty, 0, maxx, transcript_h,
                             snap.get("events", []), True, self._a,
                             title_extra=self._search_hint())
        else:
            self._draw_transcript(ty, 0, maxx, transcript_h, snap, t)

    def _search_hint(self):
        if self.log_search_buf:
            return f" · search: {self.log_search_buf}"

    def _panel_frame(self, y, x, w, h, title, key):
        focused = self.focus == key
        attr = self._a("primary", curses.A_BOLD) if focused else self._a("chrome")
        tattr = self._a("primary", curses.A_BOLD) if focused else self._a("muted")
        if not self.borderless:
            # v3.4: rounded glass corners on regular panels (heavy stays square)
            W.frame(self.stdscr, x, y, w, h, title, attr, tattr, rounded=True)
        self.panel_rects[key] = (y, x, w, h)   # click-focus map (v3.1)
        return y + 1, x + 2, w - 4, h - 2

    # ── VOICE panel ─────────────────────────────────────────────────────
    def _draw_voice_panel(self, y, x, w, h, snap, t):
        iy, ix, iw, ih = self._panel_frame(y, x, w, h, "VOICE", "voice")
        stats = snap.get("stats") or {}
        cap = stats.get("capture") or {}
        vad = stats.get("vad") or {}
        wake = stats.get("wake") or {}

        # live waveform (braille) from rms history
        W.text(self.stdscr, iy, ix, "WAVEFORM", self._a("muted"))
        W.braille_wave(self.stdscr, ix, iy + 1, max(4, iw), 3,
                       self.poller.rms_hist, t, self._a("primary"))

        # mic level — v3.10: studio LED VU meter (smoothed + peak-hold)
        rms = cap.get("rms", 0.0)
        W.text(self.stdscr, iy + 5, ix, "MIC", self._a("muted"))
        W.vu_meter(self.stdscr, ix + 5, iy + 5, max(4, iw - 12),
                   self.voice_meter.level, self.voice_meter.peak,
                   (self._a("ok"), self._a("warn"), self._a("crit")),
                   self._a("chrome"))
        W.text(self.stdscr, iy + 5, ix + iw - 5, f"{rms:.2f}", self._a("text"))

        # VAD
        speaking = vad.get("is_speaking", False)
        conf = vad.get("confidence", 0.0)
        W.text(self.stdscr, iy + 7, ix, "VAD", self._a("muted"))
        W.text(self.stdscr, iy + 7, ix + 5,
               "● SPEAKING" if speaking else "○ silent",
               self._a("ok" if speaking else "muted"))
        W.text(self.stdscr, iy + 8, ix + 5, f"conf {conf:.3f}", self._a("muted"))

        # wake scores (radar-style list)
        W.text(self.stdscr, iy + 10, ix, "WAKE", self._a("muted"))
        scores = wake.get("last_scores", {})
        row = iy + 11
        for name, sc in list(scores.items())[:3]:
            if row >= y + h - 1:
                break
            thresh = (wake.get("threshold") or {}).get(name, 0.5)
            hot = sc > thresh
            W.text(self.stdscr, row, ix + 1, name[:10], self._a("text"))
            W.hbar(self.stdscr, ix + 12, row, max(3, iw - 18), min(1.0, sc),
                   self._a("ok" if hot else "primary"), self._a("chrome"))
            W.text(self.stdscr, row, ix + iw - 5, f"{sc:.2f}",
                   self._a("ok" if hot else "muted"))
            row += 1

        # v3.14 (wave-2 #2): FFT spectrum analyzer (cava) at the panel foot.
        # Real frequency domain — dances to mic AND TTS, unlike the RMS wave.
        spec_h = 4
        spec_y = y + h - 1 - spec_h
        if spec_y > row + 1:
            W.text(self.stdscr, spec_y - 1, ix, "SPECTRUM", self._a("muted"))
            bars = self.spectrum.bars() if self.spectrum else []
            W.spectrum_bars(self.stdscr, ix, spec_y, max(4, iw), spec_h,
                            bars, self._a("primary"), self._a("chrome"))

    # ── ARC REACTOR (center) ────────────────────────────────────────────
    def _draw_reactor(self, y, x, w, h, snap, stage, t):
        focused = self.focus == "reactor"
        attr = self._a("primary", curses.A_BOLD) if focused else self._a("chrome")
        tattr = self._a("primary", curses.A_BOLD) if focused else self._a("muted")
        if not self.borderless:
            W.frame(self.stdscr, x, y, w, h, "CORE", attr, tattr, heavy=True)

        cx = x + w // 2
        cy = y + h // 2
        # radius in braille sub-pixels; fit to box
        radius = int(min(w, h * 2) * 0.7)
        # v3.8: audio-reactive energy — VU-smoothed level + VAD bloom boost
        energy = min(1.0, self.voice_meter.level + self.voice_meter.bloom * 0.35)

        anim = self.animation
        tt = t if anim != "off" else 0.0
        if anim == "subtle":
            tt = t * 0.3

        # hive-floor backdrop behind the reactor (v3.1, full anim only)
        if anim == "full" and not self.borderless:
            fx.grid_backdrop(self.stdscr, y + 1, x + 1, h - 2, w - 2, tt,
                             self._a("chrome"))

        W.arc_reactor(self.stdscr, cx, cy - 1, radius, tt, energy, stage,
                      self._a("primary", curses.A_BOLD), self._a("chrome"))

        # v3.8: wake/stage ignition shockwave ripple
        sp = self.shockwave.progress()
        if sp is not None and anim != "off":
            fade = curses.A_BOLD if sp < 0.5 else curses.A_DIM
            W.shockwave_ring(self.stdscr, cx, cy - 1, sp, radius * 1.15,
                             self._a("primary", fade))

        # radar sweep while listening / tool-running (v3.1)
        if stage in ("LISTENING", "TOOL") and anim != "off":
            import math
            ang = math.sin(tt * 1.3) * math.pi
            rr = max(4, min(w // 4, h // 3))
            fx.radar_sweep(self.stdscr, x + w - rr - 3, y + rr + 2, rr, ang,
                           self._a("primary", curses.A_BOLD), self._a("chrome"))

        # v4.1 (wave-4 #2): Lumi — the light-spirit lives inside the
        # reactor's glass case, bottom-left corner. She reacts to the
        # voice stage: sleeps idle, perks when listening, orbits a spark
        # while thinking, bounces with ♪ while speaking. Skipped when the
        # toggle is off, animation is off, or the case is too small.
        if self.enable_lumi and anim != "off" and w > 24 and h > 8:
            try:
                self._lumi.tick(self.stdscr, y + h - 3, x + 2, stage,
                                self.persona, dt=0.05, a=self._a)
            except Exception:
                pass

        # v3.22 (wave-3 #4): focus protocol countdown ring around the reactor
        ft = self.focus_timer
        if ft.state in ("focus", "break", "long_break", "paused"):
            ring_r = radius * 1.18
            is_break = ft.state in ("break", "long_break")
            ring_attr = self._a("warn" if is_break else "primary", curses.A_BOLD)
            W.focus_ring(self.stdscr, cx, cy - 1, ring_r, ft.frac,
                         ring_attr, self._a("chrome"))
            # hero countdown digits + phase label under the reactor
            phase = {"focus": "FOCUS", "break": "BREAK",
                     "long_break": "LONG BREAK", "paused": "PAUSED"}[ft.state]
            label = f"◉ {phase} {ft.remaining_mmss}"
            W.text(self.stdscr, y + h - 2, cx - len(label) // 2, label,
                   self._a("warn" if is_break else "primary", curses.A_BOLD))

        # stage label under reactor
        label, color, glyph = T.STAGE_STYLE.get(stage, T.STAGE_STYLE["IDLE"])
        W.text(self.stdscr, y + h - 3, cx - len(label) // 2, f"{glyph} {label}",
               self._a(color, curses.A_BOLD))

        # thinking indicator — v3.13 (wave-2 #5): Lorenz strange-attractor
        # "deep thought" bloom over the reactor instead of a plain spinner
        thinking = snap.get("thinking") or {}
        if thinking.get("active"):
            if anim != "off":
                if not self._lorenz_active:
                    self._lorenz.reset()
                    self._lorenz_active = True
                # scale the attractor to fit the reactor box
                lscale = max(0.4, min(w, h * 2) * 0.02)
                self._lorenz.tick(self.stdscr, cx, cy - 1, lscale)
            W.text(self.stdscr, y + h - 2, cx - 5, "◈ thinking…",
                   self._a("thinking"))
        else:
            self._lorenz_active = False

    # ── PERF panel ──────────────────────────────────────────────────────
    def _draw_perf_panel(self, y, x, w, h, snap, t):
        iy, ix, iw, ih = self._panel_frame(y, x, w, h, "PERFORMANCE", "perf")
        perf = snap.get("perf") or {}
        sys_ = perf.get("system") or {}
        sysmon = snap.get("sysmon") or {}
        snapshot = sysmon.get("snapshot") or {}
        gpu = snap.get("gpu") or {}          # v3.3: direct nvidia-smi

        vram_used = gpu.get("vram_used_mb", sys_.get("vram_used_mb", 0))
        vram_total = gpu.get("vram_total_mb", sys_.get("vram_total_mb", 6144)) or 6144
        ram_pct = (sys_.get("ram_used_gb", 0) / max(sys_.get("ram_total_gb", 1), 1))
        gpu_util_raw = gpu.get("util_pct", sys_.get("gpu_util_pct", 0))
        load = sys_.get("load_1m", snapshot.get("load", 0))

        # v3.3: spring-physics GPU needle (overshoot + settle, harmonica-style)
        self._gpu_spring.target = gpu_util_raw / 100.0
        gpu_util = max(0.0, min(1.0, self._gpu_spring.step()))

        row = iy
        # GPU radial + spring needle + temp/power rail
        W.text(self.stdscr, row, ix, "GPU", self._a("muted"))
        W.radial_gauge(self.stdscr, ix + 6, row + 2, 8, gpu_util, t,
                       self._a("primary", curses.A_BOLD), self._a("chrome"))
        W.text(self.stdscr, row + 2, ix + 12, f"{int(gpu_util*100)}%", self._a("text"))
        # v3.3: temp + power readout (color ramps green→amber→red)
        temp = gpu.get("temp_c")
        power = gpu.get("power_w")
        if temp is not None:
            tcolor = "ok" if temp < 65 else ("warn" if temp < 80 else "crit")
            W.text(self.stdscr, row + 3, ix + 12, f"{int(temp)}°C", self._a(tcolor))
        if power is not None:
            W.text(self.stdscr, row + 3, ix + 18, f"{power:.0f}W", self._a("muted"))

        row += 5
        W.text(self.stdscr, row, ix, "VRAM", self._a("muted"))
        W.hbar(self.stdscr, ix + 6, row, max(4, iw - 16), vram_used / vram_total,
               self._a("warn" if vram_used / vram_total > 0.85 else "primary"),
               self._a("chrome"))
        W.text(self.stdscr, row, ix + iw - 9, f"{int(vram_used)}M", self._a("text"))

        row += 1
        W.text(self.stdscr, row, ix, "RAM", self._a("muted"))
        W.hbar(self.stdscr, ix + 6, row, max(4, iw - 16), ram_pct,
               self._a("warn" if ram_pct > 0.85 else "primary"), self._a("chrome"))
        W.text(self.stdscr, row, ix + iw - 9, f"{int(ram_pct*100)}%", self._a("text"))

        row += 1
        swap_pct = snapshot.get("swap_pct", sys_.get("swap_pct", 0)) / 100.0
        W.text(self.stdscr, row, ix, "SWAP", self._a("muted"))
        W.hbar(self.stdscr, ix + 6, row, max(4, iw - 16), swap_pct,
               self._a("crit" if swap_pct > 0.5 else "primary"), self._a("chrome"))
        W.text(self.stdscr, row, ix + iw - 9, f"{int(swap_pct*100)}%", self._a("text"))

        row += 2
        W.text(self.stdscr, row, ix, f"load {load:.1f}", self._a("muted"))

        # VRAM sparkline history
        row += 2
        if row < y + h - 2:
            W.text(self.stdscr, row, ix, "VRAM TREND", self._a("muted"))
            W.sparkline(self.stdscr, ix, row + 1, max(4, iw),
                        self.poller.vram_hist, vmax=vram_total,
                        attr=self._a("primary"))

        # latency — v3.3: hero big-digits readout (spring-animated)
        row += 3
        if row < y + h - 1:
            avg = perf.get("avg_total_ms", 0)
            self._lat_spring.target = avg
            shown = max(0, int(self._lat_spring.step()))
            if iw >= 18 and row + 4 < y + h:
                W.text(self.stdscr, row, ix, "AVG LATENCY", self._a("muted"))
                lcolor = "ok" if shown < 1500 else ("warn" if shown < 3000 else "crit")
                dw = motion.digits_width(str(shown))
                motion.digits(self.stdscr, row + 1, ix, str(shown),
                              self._a(lcolor, curses.A_BOLD))
                W.text(self.stdscr, row + 2, ix + dw + 1, "ms", self._a("muted"))
            else:
                W.text(self.stdscr, row, ix, f"avg latency {avg:.0f}ms", self._a("text"))

    # ── TRANSCRIPT ──────────────────────────────────────────────────────
    def _draw_transcript(self, y, x, w, h, snap, t):
        iy, ix, iw, ih = self._panel_frame(y, x, w, h, "TRANSCRIPT · ACTIVITY", "transcript")
        # merge live last_result + local transcript
        lines = []
        last = snap.get("last_result") or {}
        if last.get("transcript"):
            lines.append(("user", last["transcript"], ""))
        if last.get("response"):
            lines.append(("assistant", last["response"], ""))
        for role, text, ts in self.transcript[-6:]:
            lines.append((role, text, datetime.fromtimestamp(ts).strftime("%H:%M")))

        # thinking stream
        thinking = snap.get("thinking") or {}
        if thinking.get("active") and thinking.get("text"):
            lines.append(("thinking", thinking["text"], ""))

        if not lines:
            # v3.7: standby hatch texture instead of a dead void
            W.hatch(self.stdscr, ix, iy, iw, max(1, ih), self._a("chrome"))
            W.text(self.stdscr, iy, ix, "— no activity yet —", self._a("muted"))
            return

        row = iy
        for role, text, stamp in lines[-(ih):]:
            if row >= y + h - 1:
                break
            caret = ""
            if role == "user":
                prefix, color = "▸ you  ", "primary"
            elif role == "assistant":
                prefix, color = "◈ ai   ", "ok"
            elif role == "thinking":
                prefix, color = "… think", "thinking"
            else:
                prefix, color = "✕ err  ", "crit"
            display = text if not self.privacy else self._mask(text)
            # v3.9: typewriter reveal on the LIVE assistant line only
            if role == "assistant" and not stamp and self.animation != "off":
                display, done = self._tw_reveal(display)
                if not done and int(time.time() * 3) % 2 == 0:
                    caret = "▌"
            W.text(self.stdscr, row, ix, prefix, self._a(color, curses.A_BOLD))
            W.text(self.stdscr, row, ix + 8, display.replace("\n", " ") + caret,
                   self._a("text"), maxw=iw - 14)
            if stamp:  # v3.2: right-aligned HH:MM
                W.text(self.stdscr, row, ix + iw - 5, stamp, self._a("muted"))
            row += 1

    def _mask(self, text):
        return "·" * min(len(text), 40)

    # ── v3.11 (wave-2): keystroke ripples + Konami "Protocol 02" ────────
    def _spawn_ripple(self):
        """Drop an expanding ring at the input cursor position."""
        try:
            maxy, maxx = self.stdscr.getmaxyx()
            y = maxy - 2
            x = min(maxx - 1, 2 + len(self.input_buf))
            self._ripples.append((x, y, time.monotonic()))
            if len(self._ripples) > 8:
                self._ripples.pop(0)
        except Exception:
            pass

    def _spawn_sparkle(self):
        """v4.2: drop a sparkle at the input cursor that drifts up and
        fades — typing leaves a little trail of stardust. Persona-tinted
        via the primary color; glyph alternates ✧/✦/· for variety."""
        try:
            import random
            maxy, maxx = self.stdscr.getmaxyx()
            y = maxy - 2
            x = min(maxx - 1, 2 + len(self.input_buf))
            glyph = random.choice(("✧", "✦", "·"))
            drift = random.uniform(-0.6, 0.6)     # slight sideways wander
            self._sparkles.append([x, y, time.monotonic(), drift, glyph])
            if len(self._sparkles) > 14:
                self._sparkles.pop(0)
        except Exception:
            pass

    def _draw_sparkles(self, maxy, maxx):
        """v4.2: render the typing sparkle trail; drop expired."""
        now = time.monotonic()
        alive = []
        for sp in self._sparkles:
            x, y, t0, drift, glyph = sp
            age = now - t0
            if age > 0.8:
                continue
            alive.append(sp)
            rise = age * 3.0                       # drift upward
            px = int(x + drift * age * 4.0)
            py = int(y - rise)
            if 0 <= px < maxx and 0 <= py < maxy:
                fade = curses.A_DIM if age > 0.4 else curses.A_BOLD
                try:
                    self.stdscr.addstr(py, px, glyph, self._a("primary", fade))
                except Exception:
                    pass
        self._sparkles = alive

    def _draw_ripples(self, maxy, maxx):
        """Render live ripples as expanding dim rings; drop expired."""
        now = time.monotonic()
        alive = []
        for (x, y, t0) in self._ripples:
            age = now - t0
            if age > 0.6:
                continue
            alive.append((x, y, t0))
            r = 1.0 + age * 6.0          # cells of radius
            fade = curses.A_DIM if age > 0.3 else curses.A_BOLD
            attr = self._a("primary", fade)
            # draw a sparse diamond ring around (x, y)
            for a in range(0, 360, 30):
                import math
                px = int(x + math.cos(math.radians(a)) * r)
                py = int(y + math.sin(math.radians(a)) * r * 0.5)
                if 0 <= px < maxx and 0 <= py < maxy:
                    try:
                        self.stdscr.addch(py, px, "·", attr)
                    except Exception:
                        pass
        self._ripples = alive

    _KONAMI = [curses.KEY_UP, curses.KEY_UP, curses.KEY_DOWN, curses.KEY_DOWN,
               curses.KEY_LEFT, curses.KEY_RIGHT, curses.KEY_LEFT, curses.KEY_RIGHT,
               ord("b"), ord("a")]

    def _konami_track(self, ch):
        """Detect the Konami code; trigger Protocol 02 hijack."""
        self._konami_buf.append(ch)
        if len(self._konami_buf) > len(self._KONAMI):
            self._konami_buf.pop(0)
        if self._konami_buf == self._KONAMI:
            self._konami_buf = []
            self._konami_until = time.monotonic() + 4.0
            # the trailing b/a may have opened input mode — clear it so the
            # hijack doesn't leave stray "ba" in the buffer
            self.input_mode = False
            self.input_buf = ""
            self.notify("nice try, darling ♥", "ok")

    def _draw_konami(self, maxy, maxx):
        """Protocol 02: magenta glyph rain hijack for ~4s."""
        now = time.monotonic()
        if now >= self._konami_until:
            return
        import random
        attr = self._a("crit", curses.A_BOLD)
        charset = "♥02★✦"
        # a few falling columns
        for col in range(0, maxx, 3):
            seed = (col * 7919) % 97
            speed = 4 + (seed % 5)
            head = int((now * speed + seed) % (maxy + 6)) - 3
            for trail in range(6):
                yy = head - trail
                if 0 <= yy < maxy:
                    ch = random.choice(charset) if trail == 0 else "·"
                    try:
                        self.stdscr.addch(yy, col, ch,
                                          attr if trail == 0 else self._a("crit"))
                    except Exception:
                        pass

    # ── v3.18 (wave-2 #1): session replay theater ───────────────────────
    def _replay_key(self, ch):
        """Transport keys while the replay theater is up."""
        r = self.replay
        if ch in (27, ord("q")):                 # esc/q → exit theater
            self.replay = None
            self._replay_last_tick = None
            self.stdscr.clear()
        elif ch == ord(" "):                     # space → pause/resume
            r.paused = not r.paused
        elif ch == curses.KEY_LEFT:              # ← scrub back 5s
            r.scrub(-5.0)
        elif ch == curses.KEY_RIGHT:             # → scrub forward 5s
            r.scrub(5.0)
        elif ch == ord("["):                     # [ slower
            r.set_speed(r.speed / 2.0)
        elif ch == ord("]"):                     # ] faster
            r.set_speed(r.speed * 2.0)
        elif ch == curses.KEY_HOME:              # Home → restart
            r.playhead = 0.0

    def _draw_replay(self, maxy, maxx):
        """Full-screen replay theater with a transport bar."""
        r = self.replay
        # advance the playhead by real elapsed time
        now = time.monotonic()
        if self._replay_last_tick is None:
            self._replay_last_tick = now
        dt = now - self._replay_last_tick
        self._replay_last_tick = now
        r.tick(dt)

        self.stdscr.erase()
        W.frame(self.stdscr, 0, 0, maxx, maxy, "SESSION REPLAY",
                self._a("primary", curses.A_BOLD), self._a("primary", curses.A_BOLD))
        if not r.events:
            W.text(self.stdscr, maxy // 2, 4,
                   "— no recorded session yet (talk to the AI first) —",
                   self._a("muted"))
            W.text(self.stdscr, maxy - 2, 4, "q/Esc exit", self._a("chrome"))
            self.stdscr.refresh()
            return

        # render visible events into the body
        body_h = maxy - 4
        events = r.visible()
        start = max(0, len(events) - body_h)
        row = 2
        for e in events[start:]:
            if row >= maxy - 2:
                break
            role = e.get("role", "?")
            if role == "user":
                prefix, color = "▸ you  ", "primary"
            elif role == "assistant":
                prefix, color = "◈ ai   ", "text"
            else:
                prefix, color = "✗ err  ", "crit"
            W.text(self.stdscr, row, 2, prefix, self._a(color, curses.A_BOLD))
            W.text(self.stdscr, row, 9, str(e.get("text", ""))[:maxx - 11],
                   self._a("text"))
            row += 1

        # transport bar: playhead position, time, speed, pause state
        frac = r.playhead / r.duration if r.duration else 0.0
        bar_w = maxx - 40
        filled = int(bar_w * frac)
        bar = "━" * filled + "─" * (bar_w - filled)
        state = "⏸" if r.paused else "▶"
        W.text(self.stdscr, maxy - 2, 2,
               f"{state} {r.playhead:5.1f}s/{r.duration:.1f}s  ×{r.speed:g}  ",
               self._a("primary", curses.A_BOLD))
        W.text(self.stdscr, maxy - 2, 24, bar, self._a("chrome"))
        W.text(self.stdscr, maxy - 1, 2,
               "space pause · ←/→ ±5s · [/] speed · Home restart · q exit",
               self._a("chrome"))
        self.stdscr.refresh()

    # ── v3.24: threat board ─────────────────────────────────────────────
    def _threat_key(self, ch):
        """Navigation + kill keys while the threat board is open."""
        if ch in (27, ord("q")):                 # esc/q → close
            self.threats_open = False
            self._threat_confirm = False
            self.stdscr.clear()
        elif ch == ord("x"):                     # x → kill (two-press confirm)
            if self._threat_confirm:
                ok, msg = self.threats.kill_selected()
                self.notify(msg, "ok" if ok else "warn")
                if ok:
                    self._speak_commentary("killed_proc")   # v3.27
                self._threat_confirm = False
                self.threats._last = 0.0
                self.threats.maybe_refresh()
            else:
                self._threat_confirm = True
        elif ch in (curses.KEY_UP, ord("k")):    # ↑/k → select up
            self.threats.move(-1)
            self._threat_confirm = False
        elif ch in (curses.KEY_DOWN, ord("j")):  # ↓/j → select down
            self.threats.move(1)
            self._threat_confirm = False
        elif ch == ord("r"):                     # r → force refresh
            self.threats._last = 0.0
            self.threats.maybe_refresh()
            self._threat_confirm = False
        else:                                    # any other key cancels confirm
            self._threat_confirm = False

    def _draw_threats(self, maxy, maxx):
        """Full-screen threat board: per-process CPU/GPU offenders."""
        self.threats.maybe_refresh()
        self.stdscr.erase()
        W.frame(self.stdscr, 0, 0, maxx, maxy, "THREAT BOARD",
                self._a("crit", curses.A_BOLD), self._a("crit", curses.A_BOLD))
        lines = self.threats.lines()
        row = 2
        for ln in lines[:maxy - 5]:
            W.text(self.stdscr, row, 2, ln, self._a("text"))
            row += 1
        # confirm banner
        if self._threat_confirm:
            p = self.threats.selected_proc()
            who = f"{p['comm']} ({p['pid']})" if p else "?"
            W.text(self.stdscr, maxy - 3, 2,
                   f"⚠ kill {who}?  x = confirm · any other key = cancel",
                   self._a("warn", curses.A_BOLD))
        W.text(self.stdscr, maxy - 1, 2,
               "↑/↓ select · x kill · r refresh · q exit", self._a("chrome"))
        self.stdscr.refresh()

    def _tw_reveal(self, text):
        """v3.9: typewriter reveal for the LIVE assistant response.

        Returns (visible_text, done). A new response resets the clock and
        materializes at _tw_cps chars/sec with a blinking caret while
        incomplete. Once fully revealed (or replaced), it renders whole.
        """
        if text != self._tw_text:
            self._tw_text = text
            self._tw_t0 = time.monotonic()
        elapsed = time.monotonic() - self._tw_t0
        n = int(elapsed * self._tw_cps)
        if n >= len(text):
            return text, True
        return text[:n], False

    def _draw_convo_strip(self, y, x, w, h, snap):
        """Compact live conversation for the debug layout bottom row."""
        attr = self._a("chrome")
        W.frame(self.stdscr, x, y, w, h, "LIVE CONVO", attr,
                self._a("muted"))
        iy, ix, ih = y + 1, x + 2, h - 2
        last = snap.get("last_result") or {}
        lines = []
        if last.get("transcript"):
            lines.append(("user", last["transcript"]))
        if last.get("response"):
            lines.append(("assistant", last["response"]))
        if not lines:
            W.text(self.stdscr, iy, ix, "— quiet —", self._a("muted"))
            return
        row = iy
        for role, txt in lines[-ih:]:
            color, prefix = ("primary", "▸ ") if role == "user" else ("ok", "◈ ")
            display = txt.replace("\n", " ")
            if self.privacy:
                display = self._mask(display)
            W.text(self.stdscr, row, ix, prefix, self._a(color, curses.A_BOLD))
            W.text(self.stdscr, row, ix + 2, display[:w - 6], self._a("text"))
            row += 1

    # ── minimal layout ──────────────────────────────────────────────────
    def _draw_minimal(self, maxy, maxx, snap, stage, t):
        cx, cy = maxx // 2, maxy // 2
        # v3.8: smoothed audio-reactive energy (same ballistics as CORE)
        energy = min(1.0, self.voice_meter.level + self.voice_meter.bloom * 0.35)
        W.arc_reactor(self.stdscr, cx, cy, int(min(maxx, maxy * 2) * 0.5),
                      t, energy, stage,
                      self._a("primary", curses.A_BOLD), self._a("chrome"))
        # v3.8: shockwave ripple here too
        sp = self.shockwave.progress()
        if sp is not None and self.animation != "off":
            fade = curses.A_BOLD if sp < 0.5 else curses.A_DIM
            W.shockwave_ring(self.stdscr, cx, cy, sp,
                             int(min(maxx, maxy * 2) * 0.5) * 1.15,
                             self._a("primary", fade))
        label, color, glyph = T.STAGE_STYLE.get(stage, T.STAGE_STYLE["IDLE"])
        W.text(self.stdscr, cy + 4, cx - len(label) // 2, f"{glyph} {label}",
               self._a(color, curses.A_BOLD))

    # ── one-line mode (v3.4, research #10: btop mini / eyes-up strip) ───
    def _draw_line(self, maxy, maxx, snap, stage, health):
        """Single status line: persona dot · stage · latency · GPU% · clock.
        Everything else is hidden — for a tiny foot window or tmux slit."""
        perf = snap.get("perf") or {}
        gpu = snap.get("gpu") or {}
        label, color, glyph = T.STAGE_STYLE.get(stage, T.STAGE_STYLE["IDLE"])
        lat = perf.get("avg_total_ms", 0)
        util = int(gpu.get("util_pct", 0))
        clock = datetime.now().strftime("%H:%M:%S")
        line = (f"◈ {self.persona}  {glyph} {label}  "
                f"lat {lat:.0f}ms  gpu {util}%  {clock}")
        W.text(self.stdscr, 0, 0, line[:maxx - 1],
               self._a(color, curses.A_BOLD))
        # thin activity pulse under the line when speaking/listening
        if stage in ("LISTENING", "SPEAKING", "THINKING"):
            pulse = "▁▂▃▄▅▆▇█"[int(time.time() * 6) % 8]
            W.text(self.stdscr, 1, 0, pulse * min(8, maxx - 1),
                   self._a("primary"))

    # ── input + keybar ──────────────────────────────────────────────────
    def _draw_input(self, maxy, maxx):
        y = maxy - 2
        if self.input_mode:
            prompt = self.input_buf
            W.text(self.stdscr, y, 0, "> ", self._a("primary", curses.A_BOLD))
            W.text(self.stdscr, y, 2, prompt, self._a("input"), maxw=maxx - 3)
            # position cursor
            try:
                curses.curs_set(1)
                self.stdscr.move(y, 2 + len(prompt))
            except Exception:
                pass
        else:
            curses.curs_set(0)
            W.text(self.stdscr, y, 0, "> type to talk · / for commands",
                   self._a("muted"))

    def _draw_keybar(self, maxy, maxx):
        y = maxy - 1
        keys = "Ctrl+P palette · Tab focus · Ctrl+T mute · Ctrl+E events · 1-6 layout · ? help · Ctrl+C quit"
        W.text(self.stdscr, y, 0, keys, self._a("chrome"), maxw=maxx - 1)

    def _draw_notifications(self, maxy, maxx):
        # v3.3: spring slide-in toast rack with TTL shrink bars
        motion.toast_rack(self.stdscr, maxy, maxx, self.notifications,
                          self._toast_springs, self._a)

    def _dim_field(self, maxy, maxx):
        """v3.3 modal depth: dim every base cell (preserve its color pair)
        so the open overlay floats above a darkened field — the Linear/Vercel
        glass-modal cue translated to curses."""
        for row in range(maxy):
            for col in range(maxx):
                try:
                    cur = self.stdscr.inch(row, col)
                    color = cur & curses.A_COLOR
                    self.stdscr.chgat(row, col, 1, color | curses.A_DIM)
                except Exception:
                    pass

    def _flash_border(self, maxy, maxx):
        attr = self._a("crit", curses.A_BOLD)
        try:
            for x in range(maxx - 1):
                self.stdscr.addch(0, x, "─", attr)
                self.stdscr.addch(maxy - 1, x, "─", attr)
        except Exception:
            pass

    # ── overlays ────────────────────────────────────────────────────────
    def _box(self, maxy, maxx, w, h):
        x = max(0, (maxx - w) // 2)
        y = max(0, (maxy - h) // 2)
        return x, y, w, h

    def _draw_palette(self, maxy, maxx):
        entries = self._palette_filtered()
        w = min(60, maxx - 4)
        h = min(len(entries) + 3, maxy - 4)
        x, y, w, h = self._box(maxy, maxx, w, h)
        # backdrop
        for r in range(h):
            W.text(self.stdscr, y + r, x, " " * w, self._a("text"))
        W.frame(self.stdscr, x, y, w, h, "COMMAND PALETTE",
                self._a("primary", curses.A_BOLD), self._a("primary", curses.A_BOLD))
        W.text(self.stdscr, y + 1, x + 2, "> " + self.palette_query, self._a("input"))
        for i, (label, group, action) in enumerate(entries[:h - 3]):
            yy = y + 2 + i
            sel = i == (self.palette_sel % max(1, len(entries)))
            line = f"{label:<{w-16}} {group}"
            if sel:
                W.text(self.stdscr, yy, x + 1, line[:w - 2], self._a("sel"))
            else:
                W.text(self.stdscr, yy, x + 1, line[:w - 2], self._a("text"))

    def _draw_help(self, maxy, maxx):
        lines = [
            "STARLIGHT TUI v3 — KEYBOARD",
            "",
            "type any text     talk to the AI (enter to send)",
            "↑ / ↓             input history (while typing)",
            "/                 command mode",
            "Ctrl+P            command palette (fuzzy)",
            "Ctrl+L            force redraw",
            "Tab / Shift+Tab   cycle panel focus",
            "Esc               clear focus / close",
            "Ctrl+T            mute / unmute mic",
            "Ctrl+E            events stream",
            "Ctrl+F            cycle event filter",
            "PgUp/PgDn         scroll events (when focused)",
            "1-6               layouts (default/voice/debug/perf/minimal/line)",
            "0                 overview",
            "?                 this help",
            "Ctrl+C            quit",
            "",
            "COMMANDS: /q /persona /privacy /restart /layout /animation",
            "  /filter /logsearch /doctor /summary /snapshot /baseline",
            "  /health /core <persona> /density /contrast /borderless",
            "  /copy /export /bugreport /clear /help",
            "  /macro rec|stop|run|list · /fav <cmd> · /mouse",
            "",
            "press ? / q / Esc to close",
        ]
        w = min(52, maxx - 4)
        h = len(lines) + 2
        x, y, w, h = self._box(maxy, maxx, w, h)
        for r in range(h):
            W.text(self.stdscr, y + r, x, " " * w, self._a("text"))
        W.frame(self.stdscr, x, y, w, h, "HELP",
                self._a("primary", curses.A_BOLD), self._a("primary", curses.A_BOLD))
        for i, ln in enumerate(lines):
            W.text(self.stdscr, y + 1 + i, x + 2, ln, self._a("text"), maxw=w - 4)

    def _draw_overlay(self, maxy, maxx):
        title, lines = self.overlay_text
        w = min(70, maxx - 4)
        h = min(len(lines) + 2, maxy - 4)
        x, y, w, h = self._box(maxy, maxx, w, h)
        for r in range(h):
            W.text(self.stdscr, y + r, x, " " * w, self._a("text"))
        W.frame(self.stdscr, x, y, w, h, title,
                self._a("primary", curses.A_BOLD), self._a("primary", curses.A_BOLD))
        for i, ln in enumerate(lines[:h - 2]):
            W.text(self.stdscr, y + 1 + i, x + 2, ln, self._a("text"), maxw=w - 4)

    # ── actions (doctor / summary / snapshot / export / core) ───────────
    def run_doctor(self):
        self.notify("running doctor…", "info")
        lines = ["SELF-DIAGNOSTIC", ""]
        checks = [
            ("voice-loop :8760", "http://127.0.0.1:8760/health"),
            ("tts :9880", "http://127.0.0.1:9880/health"),
            ("asr :8766", "http://127.0.0.1:8766/health"),
            ("llm :8081", "http://127.0.0.1:8081/health"),
        ]
        import urllib.request
        for name, url in checks:
            try:
                urllib.request.urlopen(url, timeout=1.5)
                lines.append(f"  ◆ {name:<20} UP")
            except Exception:
                lines.append(f"  ✕ {name:<20} DOWN")
        lines.append("")
        lines.append("press q / Esc to close")
        self.overlay_text = ("DOCTOR", lines)

    def show_summary(self):
        snap = self.poller.get()
        mem = snap.get("memory") or {}
        perf = snap.get("perf") or {}
        lines = [
            "SESSION SUMMARY",
            "",
            f"  turns (total)   : {mem.get('total_msgs', 0)}",
            f"  log entries     : {mem.get('log_entries', 0)}",
            f"  avg latency     : {perf.get('avg_total_ms', 0):.0f} ms",
            f"  best / worst    : {perf.get('best_total_ms',0):.0f} / {perf.get('worst_total_ms',0):.0f} ms",
            "",
            "press q / Esc to close",
        ]
        self.overlay_text = ("SUMMARY", lines)

    def take_snapshot(self, label):
        snap = self.poller.get()
        path = os.path.expanduser(f"~/.hermes/starlight/tui3_snapshot_{int(time.time())}.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump({"label": label, "ts": time.time(), "snapshot": snap}, f, indent=2, default=str)
        self.notify(f"snapshot → {os.path.basename(path)}", "ok")

    def export_state(self):
        self.take_snapshot("export")

    def bug_report(self):
        self.take_snapshot("bugreport")
        self.notify("bug report snapshot saved", "ok")

    def copy_last(self):
        snap = self.poller.get()
        last = snap.get("last_result") or {}
        text = last.get("response", "")
        if not text and self.transcript:
            text = self.transcript[-1][1]
        try:
            subprocess.run(["wl-copy", text], timeout=3,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.notify("copied to clipboard", "ok")
        except Exception:
            self.notify("wl-copy unavailable", "warn")

    def launch_core(self, persona):
        try:
            subprocess.Popen(
                ["foot", "starlight", "core", persona],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            self.notify(f"visual core → {persona} (foot)", "ok")
        except Exception as e:
            self.notify(f"core launch failed: {e}", "warn")


def main():
    """Entry: starlight ui (v3)."""
    # v3.19: env var overrides; otherwise the persisted persona is used
    persona = os.environ.get("STARLIGHT_PERSONA") or None

    def _app(stdscr):
        App(stdscr, persona).run()

    try:
        curses.wrapper(_app)
    except KeyboardInterrupt:
        pass
    except curses.error as e:
        # Don't let a teardown quirk (e.g. nocbreak() under some foot/terminfo
        # combinations) mask the fact that the session ran fine.
        if os.environ.get("TUI3_DEBUG"):
            raise
        import sys
        print(f"(ui exited: {e})", file=sys.stderr)


if __name__ == "__main__":
    main()
