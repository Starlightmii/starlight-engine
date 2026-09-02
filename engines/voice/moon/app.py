"""Moonlight OS v2 — the app. A quiet presence.

Architecture:
    Poller/SpectrumFeed (tui3.data)  ->  snapshot
    snapshot -> state machine (cockpit.state.AppState)
    Moon -> DotBuffer -> diff -> terminal (only changed cells)

The interface is the moon. Chrome is hairline typography. No boxes.

Keys:
    q quit · / command · f freeze · m metrics · p persona
Commands:
    /help /persona <name> /state <name> /freeze /spectrum /metrics /quit
"""
import curses
import math
import time

from ..tui3.data import Poller, SpectrumFeed
from ..cockpit.state import AppState, Persona, State
from . import chrome, load_persona, save_persona
from .moon import DotBuffer, Moon, phase_name
from .weather import WeatherFeed

PERSONA_RGB = {
    Persona.MOONLIGHT: (80, 200, 255),
    Persona.ZERO_TWO: (255, 85, 180),
    Persona.NONE: (220, 220, 220),
}
_ACCENT_IDX = 16
_TINT_IDX = 17          # circadian white point for the moon's body

# ── circadian white point ────────────────────────────────────────────
# The whole scene is lit by the same sky, so the moon's body (levels 1-3)
# follows the local time of day: cool neutral white at midday, warming to
# amber through dusk, deep warm at night. Subtle — never garish.
_TINT_KEYS = (
    (0.0,  255, 196, 150),   # deep night — warm amber
    (5.0,  255, 200, 160),   # pre-dawn
    (7.0,  255, 225, 195),   # dawn
    (10.0, 240, 242, 250),   # morning — neutral, a touch cool
    (14.0, 235, 240, 252),   # midday — cool white
    (17.0, 250, 235, 210),   # late afternoon
    (19.0, 255, 210, 165),   # dusk — golden
    (21.0, 255, 195, 145),   # evening — warm
    (24.0, 255, 196, 150),   # wrap to night
)


def circadian_rgb(hour=None):
    """White-point RGB for the local hour (0-24). Linear keyframe blend."""
    if hour is None:
        hour = time.localtime().tm_hour + time.localtime().tm_min / 60.0
    keys = _TINT_KEYS
    for i in range(len(keys) - 1):
        h0, r0, g0, b0 = keys[i]
        h1, r1, g1, b1 = keys[i + 1]
        if h0 <= hour <= h1:
            f = (hour - h0) / (h1 - h0) if h1 > h0 else 0.0
            return (int(r0 + (r1 - r0) * f),
                    int(g0 + (g1 - g0) * f),
                    int(b0 + (b1 - b0) * f))
    return (235, 240, 252)


def moon_extinction_rgb(alt_deg, base):
    """Redden + dim the moon's body as she nears the horizon.

    Atmospheric extinction: low moonlight crosses far more airmass, which
    scatters the blue away — a rising/setting moon is amber-red and a
    little dimmer. High moon keeps the circadian white point untouched.
    """
    if alt_deg is None or alt_deg >= 25.0:
        return base                              # high moon, clear air
    a = max(0.5, alt_deg)                        # clamp just above horizon
    airmass = 1.0 / max(0.05, math.sin(math.radians(a)))
    ext = min(1.0, (airmass - 1.0) / 5.0)        # 0 at zenith -> 1 near horizon
    r, g, b = base
    dim = 1.0 - ext * 0.30                       # up to ~30% dimmer low
    r = int(min(255, r * dim))
    g = int(min(255, g * dim * (1.0 - ext * 0.30)))
    b = int(min(255, b * dim * (1.0 - ext * 0.65)))
    return (r, g, b)


class Win:
    """Minimal curses writer with 5 brightness levels + persona accent."""

    def __init__(self, stdscr):
        self.s = stdscr
        self.attrs = {}

    def init(self, persona):
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except Exception:
            bg = curses.COLOR_BLACK
        accent = curses.COLOR_CYAN
        tint = curses.COLOR_WHITE
        try:
            if curses.can_change_color() and curses.COLORS >= 256:
                r, g, b = PERSONA_RGB.get(persona, (80, 200, 255))
                curses.init_color(_ACCENT_IDX, r * 1000 // 255,
                                  g * 1000 // 255, b * 1000 // 255)
                accent = _ACCENT_IDX
                tr, tg, tb = circadian_rgb()
                try:
                    from .moonpos import moon_state
                    tr, tg, tb = moon_extinction_rgb(
                        moon_state()["alt_deg"], (tr, tg, tb))
                except Exception:
                    pass
                curses.init_color(_TINT_IDX, tr * 1000 // 255,
                                  tg * 1000 // 255, tb * 1000 // 255)
                tint = _TINT_IDX
        except Exception:
            pass
        # levels 1-3 = the moon's body, lit by the circadian white point
        pairs = {1: (tint, curses.A_DIM),
                 2: (tint, curses.A_NORMAL),
                 3: (tint, curses.A_BOLD),
                 4: (accent, curses.A_BOLD),
                 5: (curses.COLOR_RED, curses.A_BOLD)}
        idx = 1
        for level, (fg, attr) in pairs.items():
            try:
                curses.init_pair(idx, fg, bg)
                self.attrs[level] = curses.color_pair(idx) | attr
            except Exception:
                self.attrs[level] = attr
            idx += 1

    def set_accent(self, persona):
        try:
            if curses.can_change_color():
                r, g, b = PERSONA_RGB.get(persona, (80, 200, 255))
                curses.init_color(_ACCENT_IDX, r * 1000 // 255,
                                  g * 1000 // 255, b * 1000 // 255)
        except Exception:
            pass

    def set_tint(self):
        """Refresh the moon's body color (call every few minutes).

        Combines the circadian white point with real atmospheric
        extinction: a low moon reddens and dims through more airmass.
        """
        try:
            if curses.can_change_color():
                tr, tg, tb = circadian_rgb()
                from .moonpos import moon_state
                alt = moon_state()["alt_deg"]
                tr, tg, tb = moon_extinction_rgb(alt, (tr, tg, tb))
                curses.init_color(_TINT_IDX, tr * 1000 // 255,
                                  tg * 1000 // 255, tb * 1000 // 255)
        except Exception:
            pass

    def put(self, x, y, ch, level):
        if not ch:
            return
        try:
            if ch == " " or level <= 0:
                self.s.addstr(y, x, " ")
            else:
                self.s.addstr(y, x, ch[:1], self.attrs.get(level, 0))
        except curses.error:
            pass


class MoonApp:
    def __init__(self, persona="moonlight"):
        self.st = AppState()
        self.st.set_persona(persona)
        self.moon = Moon()
        self.poller = Poller(interval=0.4)
        self.spectrum = SpectrumFeed(bars=16)
        self.weather = WeatherFeed()
        self.win = None
        self._prev = {}            # (x, y) -> (char, level)
        self._size = None          # (rows, cols) — clear diff cache on resize
        self._field_t = 0.0
        self._energy = 0.0
        self._freeze = False
        self._metrics = False      # m: show the quiet numbers line
        self._input = False
        self._buf = ""
        from .miclab import MicLab
        self.miclab = MicLab(notify=lambda s: self._notify(s))
        self._toast = ""
        self._toast_until = 0.0
        self._boot = time.time()
        self._last_ts = time.time()
        self._fps = 30.0
        self._wakes = 0
        self._last_wake_ts = 0.0
        self._last_thinking = False
        self._last_speaking = False
        self._last_listening = False
        self._last_turns = 0
        self._pulse = None         # (radius, alpha) wake ripple
        self._pulse_t0 = None
        self._transcript = False   # t: show last YOU/AI exchange
        self._history = []         # input history (↑/↓)
        self._hindex = None
        self._listen_energy = 0.0  # mic energy while LISTENING (rim ripples)

    # ── lifecycle ──────────────────────────────────────────────────────
    def run(self):
        try:
            curses.wrapper(self._main)
        except KeyboardInterrupt:
            pass
        finally:
            self.poller.stop()
            self.spectrum.stop()
            self.weather.stop()

    def _main(self, stdscr):
        curses.curs_set(0)
        stdscr.nodelay(True)
        stdscr.keypad(True)
        try:
            curses.set_esc_delay(25)
        except Exception:
            pass
        self.win = Win(stdscr)
        self.win.init(self.st.persona)
        self._last_tint = time.time()
        self.poller.start()
        self.spectrum.start()
        self.weather.start()
        self._notify("moonlight online")
        while True:
            t0 = time.time()
            dt = min(0.1, t0 - self._last_ts)
            self._last_ts = t0
            # refresh the circadian white point + phase name every 2 minutes
            if t0 - self._last_tint > 120:
                self._last_tint = t0
                self.win.set_tint()
                self._phase_name = phase_name()
            try:
                if not self._tick(stdscr, dt, t0):
                    break
            except curses.error:
                pass
            elapsed = time.time() - t0
            if elapsed > 0:
                self._fps = self._fps * 0.9 + min(1.0 / max(elapsed, 1e-4), 120) * 0.1
            time.sleep(max(0.0, 1.0 / 30.0 - elapsed))

    # ── per frame ──────────────────────────────────────────────────────
    def _tick(self, stdscr, dt, now):
        ch = stdscr.getch()
        while ch != -1:
            if not self._key(ch):
                return False
            ch = stdscr.getch()

        snap = self.poller.get() or {}
        self._map(snap)
        self.st.tick()

        if not self._freeze:
            self._field_t += dt
            stats = snap.get("stats") or {}
            cap = stats.get("capture") or {}
            e = min(1.0, (cap.get("rms") or 0.0) * 6.0)
            spec = self.spectrum.bars()
            if spec:
                e = max(e, sum(spec) / len(spec))
            self._energy += (e - self._energy) * min(1.0, dt * 8)
            self._spec = spec
            # mic energy while LISTENING drives the attention ripples
            if self.st.state == State.LISTENING:
                self._listen_energy += (e - self._listen_energy) * min(1.0, dt * 6)
            else:
                self._listen_energy *= max(0.0, 1.0 - dt * 4)

        rows, cols = stdscr.getmaxyx()
        if self._size != (rows, cols):
            self._size = (rows, cols)
            self._prev = {}          # resize invalidates the diff cache
            stdscr.erase()
        self._draw(snap, rows, cols, now)
        try:
            self.win.s.refresh()
        except curses.error:
            pass
        return True

    # ── events -> state ────────────────────────────────────────────────
    def _map(self, snap):
        stats = snap.get("stats") or {}
        wake = stats.get("wake") or {}
        thinking = snap.get("thinking") or {}
        tts = snap.get("tts") or {}
        vad = stats.get("vad") or {}
        perf = snap.get("perf") or {}

        wts = wake.get("last_wake_ts") or wake.get("ts") or 0
        if wts and wts != self._last_wake_ts:
            self._last_wake_ts = wts
            self._wakes += 1
            self.st.on_event("wake")
            self._pulse_t0 = self._field_t

        listening = bool(vad.get("is_speaking"))
        if listening and not self._last_listening:
            self.st.on_event("asrstarted")
        self._last_listening = listening

        think = bool(thinking.get("active"))
        if think and not self._last_thinking:
            self.st.on_event("llmstarted")
        self._last_thinking = think

        tstate = tts.get("state") or ""
        speaking = tstate in ("speaking", "playing") or bool(tts.get("playing"))
        if speaking and not self._last_speaking:
            self.st.on_event("ttsstarted")
        self._last_speaking = speaking

        turns = perf.get("turns") or []
        if len(turns) > self._last_turns and self._last_turns:
            self.st.on_event("turncomplete")
        self._last_turns = len(turns)

        # wake ripple lifecycle (~1.2s)
        if self._pulse_t0 is not None:
            age = self._field_t - self._pulse_t0
            if age > 1.2:
                self._pulse_t0 = None
                self._pulse = None
            else:
                self._pulse = (0.3 + age * 1.3, 1.0 - age / 1.2)

    # ── drawing ────────────────────────────────────────────────────────
    def _draw(self, snap, rows, cols, now):
        win = self.win
        connected = bool(snap.get("connected"))
        perf = snap.get("perf") or {}
        turns = perf.get("turns") or []
        last_ms = turns[-1].get("total_ms") if turns else None
        last = snap.get("last_result") or {}

        # header (phase name cached — it only changes over hours)
        if not getattr(self, "_phase_name", None):
            self._phase_name = phase_name()
        chrome.draw_header(win, cols, self.st.persona.value.lower(),
                           connected, phase=self._phase_name)

        # footer block (3 rows at the bottom)
        foot_y = rows - 2
        status_y = foot_y - 2
        chrome.draw_status(win, cols, status_y, self.st.state.value,
                           last.get("transcript", ""))
        chrome.draw_footer(win, cols, foot_y, self._wakes, len(turns), last_ms)

        # metrics line (m) — quiet numbers above the footer hairline
        if self._metrics:
            gpu = snap.get("gpu") or {}
            m = f"{self._fps:.0f}fps"
            if gpu.get("util_pct") is not None:
                m += f" · gpu {gpu['util_pct']:.0f}%"
            if gpu.get("vram_used_mb"):
                m += f" · vram {gpu['vram_used_mb']/1024:.1f}g"
            m += f" · up {int(now - self._boot)//60}m"
            if self.weather.temp_c is not None:
                m += f" · {self.weather.temp_c:.0f}°c"
            if self.weather.cloud_cover is not None:
                m += f" · cloud {self.weather.cloud_cover*100:.0f}%"
            chrome._text(win, (cols - len(m)) // 2, foot_y - 1, m, 1)

        # the moon owns everything between header and status row
        top = 3
        bottom = status_y - 1
        mh = max(4, bottom - top)
        mw = max(12, min(cols - 2, int(mh * 4)))   # braille is 2x4 dots
        mx = (cols - mw) // 2
        # skip the moon render entirely while the transcript overlay is up
        if not (self._transcript or self.miclab.active):
            buf = DotBuffer(mw, mh)
            birth = min(1.0, (now - self._boot) / 1.4)  # fade in on boot
            # persona character: zero_two moves faster/sharper, moonlight drifts
            pspeed = {Persona.MOONLIGHT: 0.8, Persona.ZERO_TWO: 1.35}.get(
                self.st.persona, 1.0)
            self.moon.render(buf, self.st.state, self._field_t, self._energy,
                             getattr(self, "_spec", []), self._pulse,
                             persona_speed=pspeed, birth=birth,
                             persona=self.st.persona,
                             listening_energy=self._listen_energy,
                             real_cover=self.weather.cloud_cover)

            # diff: write only changed cells
            cur = {}
            for x, y, ch, lvl in buf.cells():
                cur[(mx + x, top + y)] = (ch, lvl)
            for pos, (ch, lvl) in cur.items():
                old = self._prev.get(pos)
                if old != (ch, lvl):
                    win.put(pos[0], pos[1], ch, lvl)
            for pos, (ch, lvl) in self._prev.items():
                if pos not in cur:
                    win.put(pos[0], pos[1], " ", 0)
            self._prev = cur

        # input line / toast (above footer)
        if self._input:
            chrome.draw_command(win, cols, foot_y - 1, self._buf, True)
        elif self._toast and now < self._toast_until:
            chrome.draw_toast(win, cols, foot_y - 1, self._toast)

        # transcript overlay (t) — replaces the moon with the last exchange
        if self._transcript:
            last = snap.get("last_result") or {}
            chrome.draw_transcript(win, cols, top + 1, mh - 2,
                                   last.get("transcript", ""),
                                   last.get("response", ""))

        # mic lab overlay (F4) — same territory as the transcript overlay
        if self.miclab.active:
            self._prev = {}          # lab repaints its whole area each frame
            self.miclab.draw(chrome, win, cols, top + 2, mh - 4)

    # ── keys ───────────────────────────────────────────────────────────
    def _key(self, ch):
        if self._input:
            return self._input_key(ch)
        if ch in (3, 17, ord("q")):
            return False
        # F4 (curses keys 268..271 = F1..F4 range; some terms send 286) toggles Mic Lab
        if ch in (268, 271, 286, curses.KEY_F4 if hasattr(curses, "KEY_F4") else 268):
            self.miclab.active = not self.miclab.active
            self._prev = {}          # full repaint on toggle
            try:
                self.win.s.erase()
            except Exception:
                pass
            self._notify("mic lab" if self.miclab.active else "")
            return True
        if self.miclab.active:
            if ch == 27:             # ESC closes the lab, not the app
                self.miclab.key(27)
                self._prev = {}
                try:
                    self.win.s.erase()
                except Exception:
                    pass
                return True
            return self.miclab.key(ch)
        if ch == ord("/"):
            self._input = True
            self._buf = ""
            return True
        if ch == ord("f"):
            self._freeze = not self._freeze
            self._notify("frozen" if self._freeze else "flowing")
            return True
        if ch == ord("m"):
            self._metrics = not self._metrics
            return True
        if ch == ord("t"):
            self._transcript = not self._transcript
            self._prev = {}          # full repaint — no ghost cells
            try:
                self.win.s.erase()
            except Exception:
                pass
            return True
        if ch == ord("p"):
            order = [Persona.MOONLIGHT, Persona.ZERO_TWO, Persona.NONE]
            i = order.index(self.st.persona) if self.st.persona in order else 0
            p = order[(i + 1) % len(order)]
            self.st.set_persona(p)
            self.win.set_accent(p)
            save_persona(p.value)
            self._notify(p.value.lower())
            return True
        return True

    def _input_key(self, ch):
        if ch == 27:
            self._input = False
            return True
        if ch in (curses.KEY_ENTER, 10, 13):
            line = self._buf.strip()
            self._input = False
            self._buf = ""
            if line and (not self._history or self._history[-1] != line):
                self._history.append(line)
                if len(self._history) > 50:
                    self._history.pop(0)
            self._hindex = None
            self._notify(self._cmd(line))
            return True
        if ch == curses.KEY_UP:
            if self._history:
                if self._hindex is None:
                    self._hindex = len(self._history) - 1
                elif self._hindex > 0:
                    self._hindex -= 1
                self._buf = self._history[self._hindex]
            return True
        if ch == curses.KEY_DOWN:
            if self._hindex is not None:
                self._hindex += 1
                if self._hindex >= len(self._history):
                    self._hindex = None
                    self._buf = ""
                else:
                    self._buf = self._history[self._hindex]
            return True
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            self._buf = self._buf[:-1]
            if not self._buf:
                self._input = False
            return True
        if 32 <= ch <= 126:
            self._buf += chr(ch)
        return True

    # ── commands ───────────────────────────────────────────────────────
    def _cmd(self, line):
        parts = line.split()
        if not parts:
            return ""
        c = parts[0].lower()
        arg = parts[1].lower() if len(parts) > 1 else ""
        if c == "help":
            return "persona · state · freeze · spectrum · metrics · quit"
        if c == "persona":
            if arg:
                self.st.set_persona(arg)
                self.win.set_accent(self.st.persona)
                save_persona(self.st.persona.value)
                return self.st.persona.value.lower()
            return self.st.persona.value.lower()
        if c == "state":
            if arg:
                self.st.set_state(arg)
                return f"state → {self.st.state.value.lower()}"
            return self.st.state.value.lower()
        if c == "freeze":
            self._freeze = not self._freeze
            return "frozen" if self._freeze else "flowing"
        if c == "spectrum":
            if self.spectrum._proc is not None:
                self.spectrum.stop()
                return "spectrum off"
            self.spectrum.start()
            return "spectrum on"
        if c == "metrics":
            self._metrics = not self._metrics
            return "metrics on" if self._metrics else "metrics off"
        if c in ("quit", "q", "exit"):
            raise KeyboardInterrupt
        return f"unknown: {c} — /help"

    def _notify(self, msg):
        self._toast = str(msg)[:100]
        self._toast_until = time.time() + 2.2


def main():
    import sys
    # explicit arg wins; otherwise restore the persisted persona choice
    persona = sys.argv[1] if len(sys.argv) > 1 else load_persona()
    MoonApp(persona).run()


if __name__ == "__main__":
    main()
