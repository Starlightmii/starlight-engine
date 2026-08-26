"""Command registry + handlers for TUI v3.

Carries over v2's command surface (improved), grouped for the palette.
Each command: (label, group, kind, handler). kind ∈ {"run","focus","layout"}.
Handlers receive an App context and an optional arg string.
"""
import subprocess


def _run(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return (r.stdout + r.stderr).strip()
    except Exception as e:
        return f"error: {e}"


SERVICE_MAP = {
    "voice": "starlight-voice-loop",
    "asr": "starlight-asr",
    "tts": "moonlight-tts",
    "llm": "starlight-llm",
    "loop": "starlight-voice-loop",
}


class Commands:
    """All slash-command logic, bound to an App at construction."""

    ALIASES = {"r": "restart", "m": "mute", "s": "summary", "g": "gpu", "l": "logs"}

    def __init__(self, app):
        self.app = app

    # ── dispatch ────────────────────────────────────────────────────────
    def handle(self, text):
        """Handle a '/cmd arg' string. Returns True if consumed as a command."""
        if not text.startswith("/"):
            return False
        parts = text[1:].strip().split(None, 1)
        cmd = parts[0].lower() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        cmd = self.ALIASES.get(cmd, cmd)
        fn = getattr(self, f"cmd_{cmd}", None)
        if fn is None:
            self.app.notify(f"unknown command: /{cmd}", "warn")
            return True
        try:
            fn(arg)
        except Exception as e:
            self.app.notify(f"/{cmd} failed: {e}", "crit")
        # v3.19: persist prefs after every command — commands are rare
        # (user-initiated) and this guarantees no toggle is ever lost,
        # even on a crash right after the change.
        try:
            self.app._save_settings()
        except Exception:
            pass
        return True

    # ── voice ───────────────────────────────────────────────────────────
    def cmd_q(self, arg): self._toggle_mute()
    def cmd_mute(self, arg): self._toggle_mute()
    def cmd_unmute(self, arg):
        self.app.speak = True
        self.app.notify("mic unmuted", "ok")

    def _toggle_mute(self):
        from . import theme as T
        self.app.speak = not self.app.speak
        key = "unmute" if self.app.speak else "mute"
        self.app.notify(T.persona_line(self.app.persona, key), "ok")

    def cmd_privacy(self, arg):
        self.app.privacy = not self.app.privacy
        on = self.app.privacy
        self.app.notify(f"privacy {'ON — transcripts masked' if on else 'off'}",
                        "ok" if on else "info")

    def cmd_persona(self, arg):
        if arg in ("moonlight", "zero_two", "nebula"):
            self.app.persona = arg
            self.app.apply_persona_theme(arg)
            # v3.2: suit-up splash on switch
            import time as _t
            self.app._splash = (_t.monotonic(), arg)
            self.app.notify(f"persona → {arg}", "ok")
        else:
            self.app.notify("usage: /persona moonlight|zero_two|nebula", "warn")

    # ── services ────────────────────────────────────────────────────────
    def cmd_restart(self, arg):
        target = SERVICE_MAP.get(arg.lower())
        if not target:
            self.app.notify("usage: /restart voice|asr|tts|llm", "warn")
            return
        self.app.notify(f"restarting {arg}…", "info")
        out = _run(f"systemctl --user restart {target}", timeout=30)
        active = _run(f"systemctl --user is-active {target}") == "active"
        self.app.notify(f"{arg}: {'active ✓' if active else 'FAILED ✕'}",
                        "ok" if active else "crit")

    def cmd_reload(self, arg):
        unit = SERVICE_MAP.get(arg.lower(), arg)
        out = _run(f"systemctl --user reload {unit} 2>/dev/null || systemctl --user restart {unit}", timeout=30)
        active = _run(f"systemctl --user is-active {unit}") == "active"
        self.app.notify(f"reload {arg}: {'ok' if active else 'failed'}",
                        "ok" if active else "crit")

    # ── focus / panels ──────────────────────────────────────────────────
    def cmd_gpu(self, arg): self.app.set_focus("perf")
    def cmd_logs(self, arg): self.app.set_focus("events")
    def cmd_log(self, arg): self.cmd_logsearch(arg)
    def cmd_turn(self, arg): self.app.set_focus("transcript")
    def cmd_timeline(self, arg):
        self.app.set_focus("perf")
        self.app.notify("latency timeline lives in /layout debug", "info")

    def cmd_phases(self, arg):
        """v3.5: jump to the neural phase tracker (debug layout)."""
        self.app.layout = "debug"
        self.app.set_focus("phases")
        self.app.notify("neural phases → debug layout", "info")

    def cmd_filter(self, arg):
        a = self.app
        if arg in ("all", "audio", "llm", "tts", "system"):
            a.events.category = arg
            a.notify(f"events filter → {arg}", "ok")
        else:
            a.notify("usage: /filter all|audio|llm|tts|system (or press f)", "warn")

    def cmd_logsearch(self, arg):
        a = self.app
        if arg:
            a.events.search = arg
            a.log_search_buf = arg
            a.set_focus("events")
            a.notify(f"log search: {arg}", "info")
        else:
            a.events.search = None
            a.log_search_buf = ""
            a.notify("log search cleared", "info")

    # ── layout ──────────────────────────────────────────────────────────
    def cmd_layout(self, arg):
        if arg in ("default", "voice", "debug", "performance", "minimal", "line"):
            self.app.layout = arg
            self.app.notify(f"layout → {arg}", "ok")
        else:
            self.app.notify("usage: /layout default|voice|debug|performance|minimal|line", "warn")

    # ── ui prefs ────────────────────────────────────────────────────────
    def cmd_animation(self, arg):
        if arg in ("off", "subtle", "full"):
            self.app.animation = arg
            self.app.notify(f"animation → {arg}", "ok")
        else:
            self.app.notify("usage: /animation off|subtle|full", "warn")

    def cmd_motion(self, arg): self.cmd_animation(arg)

    def cmd_borderless(self, arg):
        self.app.borderless = not self.app.borderless
        self.app.notify(f"borderless {'on' if self.app.borderless else 'off'}", "ok")

    def cmd_contrast(self, arg):
        self.app.high_contrast = not self.app.high_contrast
        self.app.notify(f"high-contrast {'on' if self.app.high_contrast else 'off'}", "ok")

    def cmd_density(self, arg):
        if arg in ("compact", "normal", "spacious"):
            self.app.density = arg
            self.app.notify(f"density → {arg}", "ok")
        else:
            self.app.notify("usage: /density compact|normal|spacious", "warn")

    def cmd_mouse(self, arg):
        self.app.mouse = not self.app.mouse
        # v3.1: actually (de)activate terminal mouse reporting
        if self.app.mouse:
            self.app.mouse_h.enable(self.app.stdscr)
        else:
            self.app.mouse_h.disable()
        self.app.notify(f"mouse {'on' if self.app.mouse else 'off'}", "ok")

    # ── macros + favorites (v3.1) ───────────────────────────────────────
    def cmd_macro(self, arg):
        a = self.app
        parts = arg.split(None, 1)
        sub = parts[0].lower() if parts else ""
        rest = parts[1].strip() if len(parts) > 1 else ""
        if sub == "rec":
            name = a.macros.start(rest or "macro")
            a.notify(f"● recording '{name}' — run commands, /macro stop", "info")
        elif sub == "stop":
            name = a.macros.stop()
            a.notify(f"macro saved → /macro run {name}" if name else "nothing recorded",
                     "ok" if name else "warn")
        elif sub == "run":
            steps = a.macros.play(rest)
            if not steps:
                a.notify(f"unknown macro: {rest or '?'}", "warn")
                return
            for step in steps:
                a.commands.handle(step)
            a.notify(f"macro '{rest}' · {len(steps)} steps", "ok")
        elif sub in ("list", "ls", ""):
            store = a.macros.list()
            lines = ["MACROS", ""]
            if not store:
                lines.append("  — none yet —  (/macro rec <name> to record)")
            for n in sorted(store):
                lines.append(f"  ▸ {n}  ({len(store[n])} steps)")
            lines.append("")
            lines.append("/macro run <name> · /macro rec <name> · /macro stop")
            a.overlay_text = ("MACROS", lines)
        else:
            a.notify("usage: /macro [rec <name>|stop|run <name>|list]", "warn")

    def cmd_fav(self, arg):
        a = self.app
        if not arg:
            favs = a.recents.favs(16)
            lines = ["FAVORITE COMMANDS", ""]
            lines += [f"  ★ {c}" for c in favs] or ["  — none yet —  (/fav /some-cmd)"]
            a.overlay_text = ("FAVORITES", lines)
            return
        now_fav = a.recents.toggle_fav(arg if arg.startswith("/") else "/" + arg)
        a.notify(f"{'★ pinned' if now_fav else '☆ unpinned'}: {arg}", "ok")

    def cmd_theme(self, arg):
        self.app.notify("theme follows persona — use /persona", "info")

    def cmd_boot(self, arg):
        """Replay the cinematic boot overlay (v3.2)."""
        import time as _t
        self.app.boot_t0 = _t.monotonic()
        self.app._booted = False
        self.app.notify("replaying boot sequence", "info")

    def cmd_screensaver(self, arg):
        """v3.12 (wave-2 #3): toggle / preview the idle circuit-pipes saver."""
        a = arg.strip().lower()
        if a == "now":
            # force it on immediately (preview); any key wakes
            self.app._last_key_t = 0.0
            self.app.notify("circuit standby engaged — press any key", "info")
        elif a in ("off", "disable"):
            self.app.idle_screensaver = False
            self.app.notify("idle screensaver disabled", "ok")
        elif a in ("on", "enable"):
            self.app.idle_screensaver = True
            self.app.notify("idle screensaver enabled", "ok")
        else:
            self.app.idle_screensaver = not self.app.idle_screensaver
            self.app.notify(
                f"idle screensaver {'on' if self.app.idle_screensaver else 'off'}",
                "ok")

    def cmd_starfield(self, arg):
        """v3.15 (wave-2 #8): toggle the parallax starfield backdrop."""
        self.app.enable_starfield = not self.app.enable_starfield
        self.app.notify(
            f"starfield {'on' if self.app.enable_starfield else 'off'}", "ok")

    def cmd_aurora(self, arg):
        """v3.16 (wave-2 #6): toggle the aurora wash backdrop."""
        self.app.enable_aurora = not self.app.enable_aurora
        self.app.notify(
            f"aurora {'on' if self.app.enable_aurora else 'off'}", "ok")

    def cmd_bonsai(self, arg):
        """v3.17 (wave-2 #7): view the bonsai companion (grows per turn)."""
        a = arg.strip().lower()
        if a in ("reset", "replant"):
            import os as _os
            try:
                _os.unlink(self.app.bonsai.path)
            except Exception:
                pass
            from .extras import Bonsai
            self.app.bonsai = Bonsai()
            self.app.notify("bonsai replanted 🌱", "ok")
            return
        lines = self.app.bonsai.overlay_lines()
        self.app.overlay_text = ("BONSAI COMPANION", lines)

    def cmd_replay(self, arg):
        """v3.18 (wave-2 #1): open the session replay theater."""
        from .extras import SessionPlayer
        player = SessionPlayer()
        if not player.events:
            self.app.notify("no recorded session yet — talk to the AI first", "info")
            return
        self.app.replay = player
        self.app._replay_last_tick = None
        self.app.notify(f"replaying {len(player.events)} events ({player.duration:.0f}s)", "ok")

    def cmd_notify(self, arg):
        """v3.20 (wave-3 #1): desktop attention bridge controls.

        /notify            → toggle on/off
        /notify always     → fire even when focused
        /notify unfocused  → fire only when foot is not focused (default)
        /notify test       → fire a test notification now
        """
        a = arg.strip().lower()
        b = self.app.attention
        if a == "test":
            fired = b.notify("Starlight", "attention bridge test")
            self.app.notify("desktop ping sent" if fired else "suppressed (focused/debounced)", "ok")
        elif a in ("always", "unfocused"):
            b.when = a
            self.app.notify(f"desktop notify: {a}", "ok")
        elif a in ("on", "off"):
            b.enabled = (a == "on")
            self.app.notify(f"desktop notify {'on' if b.enabled else 'off'}", "ok")
        else:
            b.enabled = not b.enabled
            self.app.notify(f"desktop notify {'on' if b.enabled else 'off'}", "ok")

    def cmd_yank(self, arg):
        """v3.20 (wave-3 cheap win): OSC 52 — copy last AI reply to clipboard."""
        self.app.yank_last_reply()

    def cmd_brief(self, arg):
        """v3.21 (wave-3 #3): the morning briefing — weather, moon, stats, focus."""
        b = self.app.briefing
        b.refresh_weather()   # top up the cache in the background
        snap = self.app.poller.get()
        perf = snap.get("perf") or {}
        health = self.app.poller.health()
        lines = b.build_lines(perf=perf, health=health)
        self.app.overlay_text = ("MORNING BRIEF", lines)

    def cmd_focus(self, arg):
        """v3.21: set today's focus line (shown in the briefing)."""
        text = arg.strip()
        if not text:
            cur = self.app.briefing.get_focus()
            self.app.notify(f"focus: {cur if cur else '(none set)'}", "info")
            return
        self.app.briefing.set_focus(text)
        self.app.notify(f"focus set: {text}", "ok")

    def cmd_timer(self, arg):
        """v3.22 (wave-3 #4): focus protocol — persona-coached deep-work timer.

        /timer            → start a 25-min focus protocol
        /timer 50         → start a 50-min focus protocol
        /timer pause      → pause / resume
        /timer skip       → skip to the next phase
        /timer stop       → end the protocol
        /timer status     → show current state + today's streak
        """
        a = arg.strip().lower()
        ft = self.app.focus_timer
        if a in ("pause", "resume"):
            if ft.state == "paused":
                ft.resume()
                self.app.notify("focus resumed", "ok")
            else:
                ft.pause()
                self.app.notify("focus paused", "info")
        elif a == "skip":
            ft.skip()
            self.app.notify(f"skipped → {ft.state}", "info")
        elif a in ("stop", "end", "cancel"):
            ft.stop()
            self.app.notify("focus protocol ended", "info")
        elif a in ("status", "streak"):
            self.app.notify(
                f"focus: {ft.state} · {ft.remaining_mmss} · "
                f"cycle {ft.cycle} · today {ft.streak()} done", "info")
        elif a.isdigit():
            ft.start(focus_min=int(a))
        else:
            ft.start()

    def cmd_debrief(self, arg):
        """v3.23 (wave-3 #5): mission report — the session debrief card."""
        snap = self.app.poller.get() or {}
        perf = snap.get("perf") or {}
        stats = self.app.report.build(perf, focus_streak=self.app.focus_timer.streak())
        self.app.report.save(stats)
        lines = self.app.report.lines(stats, persona=self.app.persona)
        self.app.overlay_text = ("MISSION REPORT", lines)

    def cmd_threats(self, arg):
        """v3.24 (wave-3 #6): threat board — who's burning the suit's power."""
        self.app.threats_open = True
        self.app._threat_confirm = False
        self.app.threats._last = 0.0
        self.app.threats.maybe_refresh()

    def cmd_mode(self, arg):
        """v3.25 (wave-3 #7): mission modes — named layout presets.

        /mode            → cycle REACTOR → OPS → COMMS → ZEN
        /mode reactor    → jump to a specific mode
        """
        from . import modes as M
        a = arg.strip()
        if a:
            name = a.upper()
            if M.apply_mode(self.app, name):
                self.app.notify(f"◈ {name} — {M.mode_line(name)}", "ok")
            else:
                self.app.notify(f"unknown mode: {a} ({'/'.join(M.MODE_ORDER)})", "warn")
        else:
            name = M.next_mode(self.app.mode)
            M.apply_mode(self.app, name)
            self.app.notify(f"◈ {name} — {M.mode_line(name)}", "ok")

    def cmd_calm(self, arg):
        """v3.26 (wave-3 #8): calm mode — reduced motion + high contrast +
        a permanent text status line. One toggle for late-night / bright-day.
        """
        on = not self.app.calm_mode
        self.app._apply_calm(on)
        self.app.notify(
            "calm mode on — motion frozen, contrast up" if on
            else "calm mode off — motion restored", "ok")

    def cmd_commentary(self, arg):
        """v3.27 (wave-3 persona A): toggle the suit's in-character commentary."""
        c = self.app.commentary
        c.muted = not c.muted
        self.app.notify(
            "commentary muted" if c.muted else "commentary on — she'll talk", "ok")

    def cmd_lumi(self, arg):
        """v4.1 (wave-4 #2): toggle Lumi, the light-spirit mascot."""
        self.app.enable_lumi = not self.app.enable_lumi
        self.app.notify(
            "Lumi is awake ✧" if self.app.enable_lumi else "Lumi went to sleep", "ok")

    # ── system / reports ────────────────────────────────────────────────
    def cmd_health(self, arg):
        self.app.set_focus("perf")
        self.app.notify("health → performance panel", "info")

    def cmd_doctor(self, arg):
        self.app.run_doctor()

    def cmd_summary(self, arg):
        self.app.show_summary()

    def cmd_clear(self, arg):
        self.app.transcript.clear()
        self.app.notify("transcript cleared", "ok")

    def cmd_help(self, arg):
        self.app.toggle_help()

    def cmd_snapshot(self, arg):
        self.app.take_snapshot("manual")

    def cmd_baseline(self, arg):
        self.app.take_snapshot("baseline")

    # ── visual core launchers ───────────────────────────────────────────
    def cmd_core(self, arg):
        persona = arg or self.app.persona
        self.app.launch_core(persona)

    def cmd_export(self, arg):
        self.app.export_state()

    def cmd_bugreport(self, arg):
        self.app.bug_report()

    def cmd_config(self, arg):
        self.app.set_focus("config")

    def cmd_copy(self, arg):
        self.app.copy_last()

    # ── palette listing ─────────────────────────────────────────────────
    def palette_entries(self):
        """(label, group, action-string) for the command palette."""
        a = self.app
        return [
            ("mute / unmute mic", "VOICE", "/q"),
            ("persona → moonlight", "VOICE", "/persona moonlight"),
            ("persona → zero_two", "VOICE", "/persona zero_two"),
            ("persona → nebula", "VOICE", "/persona nebula"),
            ("privacy mode toggle", "VOICE", "/privacy"),
            ("restart voice loop", "SERVICES", "/restart voice"),
            ("restart asr", "SERVICES", "/restart asr"),
            ("restart tts", "SERVICES", "/restart tts"),
            ("restart llm", "SERVICES", "/restart llm"),
            ("health report", "SYSTEM", "/health"),
            ("doctor — self-diagnostic", "SYSTEM", "/doctor"),
            ("session summary", "SYSTEM", "/summary"),
            ("performance snapshot", "DEBUG", "/snapshot"),
            ("baseline snapshot", "DEBUG", "/baseline"),
            ("turn inspector", "DEBUG", "/turn"),
            ("session timeline", "DEBUG", "/timeline"),
            ("neural phase tracker", "DEBUG", "/phases"),
            ("event log stream", "DEBUG", "/log"),
            ("event filter → audio", "DEBUG", "/filter audio"),
            ("event filter → all", "DEBUG", "/filter all"),
            ("search events", "DEBUG", "/logsearch "),
            ("layout → default", "UI", "/layout default"),
            ("layout → voice", "UI", "/layout voice"),
            ("layout → debug", "UI", "/layout debug"),
            ("layout → performance", "UI", "/layout performance"),
            ("layout → minimal", "UI", "/layout minimal"),
            ("layout → line (one-line strip)", "UI", "/layout line"),
            ("animation → full", "UI", "/animation full"),
            ("animation → subtle", "UI", "/animation subtle"),
            ("animation → off", "UI", "/animation off"),
            ("borderless toggle", "UI", "/borderless"),
            ("high-contrast toggle", "UI", "/contrast"),
            ("density → compact", "UI", "/density compact"),
            ("density → spacious", "UI", "/density spacious"),
            ("mouse toggle", "UI", "/mouse"),
            ("visual core → moonlight", "UI", "/core moonlight"),
            ("visual core → zero_two", "UI", "/core zero_two"),
            ("visual core → nebula", "UI", "/core nebula"),
            ("export state", "SYSTEM", "/export"),
            ("bug report", "SYSTEM", "/bugreport"),
            ("copy last response", "SYSTEM", "/copy"),
            ("clear transcript", "SYSTEM", "/clear"),
            ("help", "SYSTEM", "/help"),
            ("macro → record", "MACRO", "/macro rec "),
            ("macro → stop recording", "MACRO", "/macro stop"),
            ("macro → list", "MACRO", "/macro list"),
            ("favorites → list", "MACRO", "/fav"),
            ("screensaver → preview now", "UI", "/screensaver now"),
            ("screensaver → toggle", "UI", "/screensaver"),
            ("starfield → toggle", "UI", "/starfield"),
            ("aurora → toggle", "UI", "/aurora"),
            ("bonsai → view companion", "UI", "/bonsai"),
            ("bonsai → replant", "UI", "/bonsai reset"),
            ("replay → session theater", "UI", "/replay"),
            ("notify → desktop ping toggle", "UI", "/notify"),
            ("notify → test ping", "UI", "/notify test"),
            ("yank → copy last reply", "UI", "/yank"),
            ("brief → morning briefing", "UI", "/brief"),
            ("focus → set today's focus", "UI", "/focus <text>"),
            ("timer → focus protocol", "UI", "/timer [min|pause|skip|stop]"),
            ("debrief → mission report", "UI", "/debrief"),
            ("threats → process board", "UI", "/threats"),
            ("mode → cycle mission modes", "UI", "/mode [reactor|ops|comms|zen]"),
            ("calm → accessibility mode", "UI", "/calm"),
            ("commentary → toggle suit quips", "UI", "/commentary"),
            ("lumi → toggle mascot", "UI", "/lumi"),
            ("replay boot sequence", "UI", "/boot"),
        ]
