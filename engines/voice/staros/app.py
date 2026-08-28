"""Starlight OS — the unified control deck.

Layout (wide terminals):

    row 0   STARLIGHT OS                     zero_two · online · 15:04:11
    row 1   ─ hairline ─
            SERVICES        ╭ the moon ╮        FEATURES
            ● engine up     │  living  │        ▸ barge-in    on
            ● voice  up     │  braille │        ▸ semantic    off
            ○ tts    down   ╰──────────╯        PROVIDERS
            GPU                                 ▸ llm  cloud_omni ▸ local
            util ▓▓▓▓░░  74%                    ▸ tts  gpt_sovits
            vram ▓▓▓▓▓░  4.1G                   ACTIVITY
            temp ▓▓▓░░░  76°                    you …
            ▁▂▃▅▆▇                               her …
            ─ status word (centered) ─
            > command / toast
            q quit · tab focus · ↑↓ move · ⏎ toggle · / cmd

Focus cycles: services → features → providers. Enter/Space activates the
selected row (start/stop a unit, flip a toggle, cycle a provider). The
command line (/) gives the full surface for power users.
"""
import curses
import time

from ..cockpit.state import AppState, Persona, State
from ..moon.app import Win, circadian_rgb, moon_extinction_rgb, PERSONA_RGB
from ..moon.moon import DotBuffer, Moon, phase_name
from ..moon.weather import WeatherFeed
from ..tui3.data import SpectrumFeed
from .data import Poller, EventFeed, UNITS
from . import control as C
from . import panels as P

OS_TITLE = "STARLIGHT OS"

# focus targets in tab order
FOCUS = ["services", "features", "providers"]


class StarOS:
    def __init__(self, persona=None):
        persona = persona or C.load_persona()
        self.st = AppState()
        self.st.set_persona(persona)
        self.moon = Moon()
        self.poller = Poller(interval=0.5)
        self.events = EventFeed()
        self.spectrum = SpectrumFeed(bars=16)
        self.weather = WeatherFeed()
        # cached real-sky snapshot (pure math, refreshed every 30s)
        self._sky = {}
        self._sky_ts = 0.0
        self.win = None
        self._prev = {}
        self._size = None
        self._field_t = 0.0
        self._energy = 0.0
        self._listen_energy = 0.0
        self._spec = []
        self._pulse = None
        self._pulse_t0 = None
        self._boot = time.time()
        self._last_ts = time.time()
        self._fps = 30.0
        self._last_tint = 0.0
        self._phase_name = None
        # focus / selection
        self._focus = 0                 # index into FOCUS
        self._sel = {"services": 0, "features": 0, "providers": 0}
        # command line
        self._input = False
        self._buf = ""
        self._toast = ""
        self._toast_until = 0.0
        self._history = []
        self._hindex = None
        self._help = False          # ? toggles the help overlay
        # wake ripple counters
        self._last_wake_ts = 0.0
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
            self.events.stop()
            try:
                self.spectrum.stop()
            except Exception:
                pass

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
        self._boot_sequence(stdscr)
        self.poller.start()
        self.events.start()
        self.weather.start()
        try:
            self.spectrum.start()
        except Exception:
            pass
        self._notify(f"{self.st.persona.value.lower()} online")
        while True:
            t0 = time.time()
            dt = min(0.1, t0 - self._last_ts)
            self._last_ts = t0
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

    # ── boot sequence ──────────────────────────────────────────────────
    def _boot_sequence(self, stdscr):
        """Futuristic boot: live-probe each link, mark ✓/✗ honestly."""
        import urllib.request

        persona = self.st.persona.value.lower()

        def probe(url):
            try:
                with urllib.request.urlopen(url, timeout=1.2) as r:
                    return r.status == 200
            except Exception:
                return False

        rows, cols = stdscr.getmaxyx()
        header = ("STARLIGHT OS", 4)
        links = [
            ("engine core :8771", "http://127.0.0.1:8771/health"),
            ("voice loop  :8760", "http://127.0.0.1:8760/health"),
            ("tts engine  :9880", "http://127.0.0.1:9880/voices"),
        ]
        total = 2 + len(links) + 2
        cy = max(2, rows // 2 - total // 2)

        def line(i, txt, lvl):
            x = max(0, (cols - len(txt)) // 2)
            attr = self.win.attrs.get(lvl, 0)
            try:
                self.win.s.addstr(cy + i, x, txt, attr)
                self.win.s.refresh()
            except curses.error:
                pass

        line(0, header[0], header[1])
        line(1, "initializing control deck", 2)
        time.sleep(0.2)
        for i, (name, url) in enumerate(links):
            line(2 + i, f"linking {name} …", 2)
            ok = probe(url)
            mark = "✓" if ok else "✗"
            line(2 + i, f"linking {name} {mark}", 4 if ok else 5)
            time.sleep(0.1)
        line(2 + len(links), f"persona · {persona}", 4)
        time.sleep(0.15)
        line(3 + len(links), "ready", 3)
        time.sleep(0.4)
        stdscr.erase()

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

        self._field_t += dt
        stats = snap.get("stats") or {}
        cap = stats.get("capture") or {}
        e = min(1.0, (cap.get("rms") or 0.0) * 6.0)
        spec = self.spectrum.bars()
        if spec:
            e = max(e, sum(spec) / len(spec))
        self._energy += (e - self._energy) * min(1.0, dt * 8)
        self._spec = spec
        if self.st.state == State.LISTENING:
            self._listen_energy += (e - self._listen_energy) * min(1.0, dt * 6)
        else:
            self._listen_energy *= max(0.0, 1.0 - dt * 4)

        rows, cols = stdscr.getmaxyx()
        if self._size != (rows, cols):
            self._size = (rows, cols)
            self._prev = {}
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

        wts = wake.get("last_wake_ts") or wake.get("ts") or 0
        if wts and wts != self._last_wake_ts:
            self._last_wake_ts = wts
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

        if self._pulse_t0 is not None:
            age = self._field_t - self._pulse_t0
            if age > 1.2:
                self._pulse_t0 = None
                self._pulse = None
            else:
                self._pulse = (0.3 + age * 1.3, 1.0 - age / 1.2)

    # ── real sky (cached, pure math) ───────────────────────────────────
    def _sky_snapshot(self, now):
        """Real astronomy over Jaipur, refreshed every 30s (pure math).

        Weather rides along: while it's still unknown (first fetch takes
        a few seconds) we refresh every 5s so the line appears promptly.
        """
        ttl = 30.0 if (self._sky.get("weather") or {}).get("temp_c") is not None else 5.0
        if now - self._sky_ts < ttl and self._sky:
            return self._sky
        try:
            from ..moon.moonpos import moon_state, sun_state, sky_darkness
            from ..moon.stars import visible_stars
            from ..moon.planets import visible_planets
            self._sky = {
                "moon": moon_state(),
                "sun": sun_state(),
                "darkness": sky_darkness(),
                "planets": visible_planets(),
                "n_stars": len(visible_stars()),
                "weather": {
                    "temp_c": self.weather.temp_c,
                    "cloud_cover": self.weather.cloud_cover,
                },
            }
            self._sky_ts = now
        except Exception:
            pass
        return self._sky

    # ── drawing ────────────────────────────────────────────────────────
    def _draw(self, snap, rows, cols, now):
        win = self.win
        connected = bool(snap.get("engine_up"))
        persona = self.st.persona.value.lower()

        # header
        if not self._phase_name:
            self._phase_name = phase_name()
        self._draw_header(cols, persona, connected)

        # footer block
        foot_y = rows - 2
        status_y = foot_y - 2
        self._draw_status(cols, status_y)
        self._draw_footer(cols, foot_y, snap, now)

        # command line / toast above footer
        if self._input:
            self._draw_command(cols, foot_y - 1)
        elif self._toast and now < self._toast_until:
            self._draw_toast(cols, foot_y - 1)

        # help overlay sits on top of everything
        if self._help:
            self._draw_help(rows, cols)
            try:
                self.win.s.refresh()
            except curses.error:
                pass
            return

        # body region between header and status
        top = 3
        bottom = status_y - 1
        body_h = max(4, bottom - top)

        # side panel widths (only when wide enough)
        wide = cols >= 78
        left_w = 24 if wide else 0
        right_w = 28 if wide else 0

        focus = FOCUS[self._focus]
        if wide:
            P.draw_services(win, 2, top, snap,
                            sel_idx=self._sel["services"],
                            focused=(focus == "services"), t=self._field_t)
            gy = top + len(UNITS) + 2
            gn = P.draw_gpu(win, 2, gy, snap, w=left_w - 2)
            y = gy + gn + 1
            if y + 3 < bottom:
                mn = P.draw_mic(win, 2, y, snap, w=left_w - 2)
                y += mn + 1
            else:
                mn = 0
            if y + 6 < bottom:
                sn = P.draw_sky(win, 2, y, self._sky_snapshot(now),
                                w=left_w - 2)
                y += sn + 1
            else:
                sn = 0
            if y + 2 < bottom:
                mn2 = P.draw_mind(win, 2, y, snap, w=left_w - 2, t=self._field_t)
                y += mn2 + 1
            if y + 4 < bottom:
                P.draw_system(win, 2, y, snap, w=left_w - 2)
            ry = top
            n = P.draw_features(win, cols - right_w, ry, snap,
                                sel_idx=self._sel["features"],
                                focused=(focus == "features"))
            ry += n + 1
            n = P.draw_providers(win, cols - right_w, ry, snap,
                                 sel_idx=self._sel["providers"],
                                 focused=(focus == "providers"))
            ry += n + 1
            if ry + 3 < bottom:
                n = P.draw_activity(win, cols - right_w, ry, snap, w=right_w - 2)
                ry += n + 1
            if ry + 2 < bottom:
                n = P.draw_events(win, cols - right_w, ry, self.events,
                                  w=right_w - 2, max_rows=6, now=now)
                ry += n + 1
            if ry + 3 < bottom:
                n = P.draw_pipeline(win, cols - right_w, ry, snap, w=right_w - 2)
                ry += n + 1
            if ry + 4 < bottom:
                P.draw_audio(win, cols - right_w, ry, snap, w=right_w - 2)

        # the moon owns the center column
        mx0 = left_w + 2 if wide else 1
        mx1 = cols - right_w - 2 if wide else cols - 1
        mw = max(12, mx1 - mx0)
        mh = body_h
        buf = DotBuffer(mw, mh)
        birth = min(1.0, (now - self._boot) / 1.4)
        pspeed = {Persona.MOONLIGHT: 0.8, Persona.ZERO_TWO: 1.35}.get(
            self.st.persona, 1.0)
        self.moon.render(buf, self.st.state, self._field_t, self._energy,
                         self._spec, self._pulse, persona_speed=pspeed,
                         birth=birth, persona=self.st.persona,
                         listening_energy=self._listen_energy)
        cur = {}
        for x, y, ch_, lvl in buf.cells():
            cur[(mx0 + x, top + y)] = (ch_, lvl)
        for pos, (ch_, lvl) in cur.items():
            old = self._prev.get(pos)
            if old != (ch_, lvl):
                win.put(pos[0], pos[1], ch_, lvl)
        for pos, (ch_, lvl) in self._prev.items():
            if pos not in cur:
                # don't blank cells owned by side panels
                px = pos[0]
                if wide and (px < left_w + 2 or px >= cols - right_w - 2):
                    continue
                win.put(pos[0], pos[1], " ", 0)
        self._prev = cur

    def _draw_header(self, cols, persona, connected):
        win = self.win
        P._text(win, 1, 0, OS_TITLE, 4)
        clock = time.strftime("%H:%M:%S")
        parts = [persona, "online" if connected else "offline"]
        if self._phase_name:
            parts.append(self._phase_name)
        parts.append(clock)
        right = " · ".join(parts)
        P._text(win, max(0, cols - len(right) - 1), 0, right,
                2 if connected else 1)
        if cols >= 60:
            for x in range(1, cols - 1):
                win.put(x, 1, "─", 1)

    def _draw_status(self, cols, row):
        from ..moon import chrome
        chrome.draw_status(self.win, cols, row, self.st.state.value, "")

    def _draw_footer(self, cols, row, snap, now):
        win = self.win
        for x in range(1, cols - 1):
            win.put(x, row, "─", 1)
        focus = FOCUS[self._focus]
        keys = f"tab focus[{focus}] · ↑↓ move · ⏎ run · / cmd · ? help · q quit"
        P._text(win, max(0, cols - len(keys) - 1), row + 1, keys, 1)
        up = int(now - self._boot) // 60
        left = f"{self._fps:.0f}fps · up {up}m"
        P._text(win, 1, row + 1, left, 1)

    def _draw_command(self, cols, row):
        win = self.win
        prompt = "> " + self._buf
        P._text(win, 1, row, prompt[:cols - 2], 4)
        # cursor block
        cx = min(cols - 2, 2 + len(self._buf))
        win.put(cx, row, "█", 4)

    def _draw_toast(self, cols, row):
        win = self.win
        t = self._toast
        x = max(1, (cols - len(t)) // 2)
        P._text(win, x, row, t, 4)

    def _draw_help(self, rows, cols):
        """Centered help overlay — keys + commands. Any key closes."""
        win = self.win
        lines = [
            ("STARLIGHT OS — HELP", 4),
            ("", 0),
            ("tab        cycle focus (services/features/providers)", 2),
            ("↑ ↓        move selection", 2),
            ("⏎ / space  run: start/stop unit · flip toggle · cycle provider", 2),
            ("p          flip persona (moonlight ⇄ zero_two)", 2),
            ("/          command line", 2),
            ("?          this help", 2),
            ("q          quit", 2),
            ("", 0),
            ("/say <text>      speak through her voice", 3),
            ("/status          live stack health", 3),
            ("/toggle <key>    flip a master.yaml toggle", 3),
            ("/llm /tts <mode> switch provider", 3),
            ("/start|stop|restart <unit>", 3),
            ("/turn            fire a synthetic wake", 3),
            ("/persona <name>  switch persona", 3),
            ("", 0),
            ("any key to close", 1),
        ]
        h = len(lines)
        w = max(len(t) for t, _ in lines) + 4
        y0 = max(1, (rows - h) // 2)
        x0 = max(1, (cols - w) // 2)
        # dim backdrop block so it reads as an overlay
        for i in range(h):
            for x in range(x0, min(cols - 1, x0 + w)):
                win.put(x, y0 + i, " ", 0)
        for i, (txt, lvl) in enumerate(lines):
            P._text(win, x0 + 2, y0 + i, txt, lvl)

    # ── notify / toast ─────────────────────────────────────────────────
    def _notify(self, msg, dur=2.2):
        self._toast = msg
        self._toast_until = time.time() + dur

    # ── keys ───────────────────────────────────────────────────────────
    def _key(self, ch):
        if self._input:
            return self._input_key(ch)
        if self._help:                       # any key closes help
            self._help = False
            self._prev = {}
            return True
        if ch in (3, 17, ord("q")):
            return False
        if ch == ord("?"):
            self._help = True
            self._prev = {}
            return True
        if ch == ord("/"):
            self._input = True
            self._buf = ""
            return True
        if ch == 9:                       # tab: cycle focus
            self._focus = (self._focus + 1) % len(FOCUS)
            self._prev = {}
            return True
        if ch in (curses.KEY_UP, ord("k")):
            self._move(-1)
            return True
        if ch in (curses.KEY_DOWN, ord("j")):
            self._move(1)
            return True
        if ch in (curses.KEY_ENTER, 10, 13, ord(" ")):
            self._activate()
            return True
        if ch == ord("p"):                # quick persona flip
            self._switch_persona(
                "zero_two" if self.st.persona == Persona.MOONLIGHT else "moonlight")
            return True
        return True

    def _move(self, d):
        focus = FOCUS[self._focus]
        n = self._count(focus)
        if n:
            self._sel[focus] = (self._sel[focus] + d) % n

    def _count(self, focus):
        if focus == "services":
            return len(UNITS)
        if focus == "features":
            return len(C.TOGGLE_DEFS)
        if focus == "providers":
            return 2
        return 0

    def _activate(self):
        focus = FOCUS[self._focus]
        snap = self.poller.get() or {}
        if focus == "services":
            unit, lab = UNITS[self._sel["services"]]
            state = (snap.get("units") or {}).get(unit + ".service", "")
            if snap.get("engine_up") and lab == "engine":
                state = "active"
            if snap.get("voice_up") and lab == "voice":
                state = "active"
            action = "stop" if state == "active" else "start"
            ok, msg = C.unit(action, unit)
            self._notify(("✓ " if ok else "✗ ") + msg)
            self.poller._unit_ts = 0.0     # force unit refresh
        elif focus == "features":
            key, lab, _ = C.TOGGLE_DEFS[self._sel["features"]]
            cur = bool((snap.get("toggles") or {}).get(key, False))
            ok, msg = C.toggle(key, not cur)
            self._notify(("✓ " if ok else "✗ ") + msg)
        elif focus == "providers":
            providers = snap.get("providers") or {}
            if self._sel["providers"] == 0:
                cur = providers.get("llm", C.LLM_MODES[0])
                nxt = C.LLM_MODES[(C.LLM_MODES.index(cur) + 1) % len(C.LLM_MODES)] \
                    if cur in C.LLM_MODES else C.LLM_MODES[0]
                ok, msg = C.set_provider("llm", nxt)
            else:
                cur = providers.get("tts", C.TTS_MODES[0])
                nxt = C.TTS_MODES[(C.TTS_MODES.index(cur) + 1) % len(C.TTS_MODES)] \
                    if cur in C.TTS_MODES else C.TTS_MODES[0]
                ok, msg = C.set_provider("tts", nxt)
            self._notify(("✓ " if ok else "✗ ") + msg)

    def _switch_persona(self, name):
        ok, msg = C.set_persona(name)
        if ok:
            self.st.set_persona(name)
            self.win.set_accent(self.st.persona)
            self._prev = {}
        self._notify(("✓ " if ok else "✗ ") + msg)

    # ── command line ───────────────────────────────────────────────────
    def _input_key(self, ch):
        if ch in (27,):                    # esc cancels
            self._input = False
            return True
        if ch in (curses.KEY_ENTER, 10, 13):
            text = self._buf.strip()
            self._input = False
            if text:
                self._history.append(text)
                self._run_command(text)
            return True
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            self._buf = self._buf[:-1]
            return True
        if ch == curses.KEY_UP:
            if self._history:
                self._hindex = (self._hindex or 0) - 1
                self._buf = self._history[self._hindex % len(self._history)]
            return True
        if ch == curses.KEY_DOWN:
            if self._history and self._hindex is not None:
                self._hindex += 1
                self._buf = self._history[self._hindex % len(self._history)] \
                    if self._hindex < len(self._history) else ""
            return True
        if 32 <= ch <= 126:
            self._buf += chr(ch)
            return True
        return True

    def _run_command(self, text):
        # input mode is only entered via '/', so the buffer never carries
        # the leading slash — accept it with or without one.
        text = text.lstrip("/")
        parts = text.strip().split(None, 1)
        cmd = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        try:
            if cmd == "help":
                self._notify("/say /status /toggle /llm /tts /start /stop /restart /turn /persona /quit", 4)
            elif cmd == "quit":
                raise SystemExit
            elif cmd == "say":
                if not arg:
                    self._notify("usage: /say <text>")
                    return
                self._notify("… synthesizing", 1.0)
                ok, msg = C.say(arg)
                self._notify(("✓ " if ok else "✗ ") + msg)
            elif cmd == "status":
                self._notify(C.status_report(), 4)
            elif cmd == "toggle":
                if not arg:
                    self._notify("usage: /toggle <key>")
                    return
                snap = self.poller.get() or {}
                cur = bool((snap.get("toggles") or {}).get(arg, False))
                ok, msg = C.toggle(arg, not cur)
                self._notify(("✓ " if ok else "✗ ") + msg)
            elif cmd == "llm":
                if arg in C.LLM_MODES:
                    ok, msg = C.set_provider("llm", arg)
                    self._notify(("✓ " if ok else "✗ ") + msg)
                else:
                    self._notify("llm modes: " + " ".join(C.LLM_MODES))
            elif cmd == "tts":
                if arg in C.TTS_MODES:
                    ok, msg = C.set_provider("tts", arg)
                    self._notify(("✓ " if ok else "✗ ") + msg)
                else:
                    self._notify("tts modes: " + " ".join(C.TTS_MODES))
            elif cmd in ("start", "stop", "restart"):
                if not arg:
                    self._notify(f"usage: /{cmd} <unit>")
                    return
                ok, msg = C.unit(cmd, arg)
                self._notify(("✓ " if ok else "✗ ") + msg)
                self.poller._unit_ts = 0.0
            elif cmd == "turn":
                persona = arg or self.st.persona.value.lower()
                ok, msg = C.fire_turn(persona)
                self._notify(("✓ " if ok else "✗ ") + msg)
            elif cmd == "persona":
                if arg in ("moonlight", "zero_two"):
                    self._switch_persona(arg)
                else:
                    self._notify("personas: moonlight · zero_two")
            else:
                self._notify(f"unknown: /{cmd}  (try /help)")
        except SystemExit:
            raise
        except Exception as e:
            self._notify(f"error: {e}")


def main(persona=None):
    StarOS(persona).run()
