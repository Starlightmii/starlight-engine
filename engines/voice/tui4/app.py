"""StarlightApp — shell: topbar, page tabs, footer, login gate, help overlay.

Mono standard mapping:
  §1.3 three-region layout → topbar / content pages / footer key strip
  §1.4 footer shows keys for the CURRENT context, always visible
  §2.2 case-insensitive commands; Esc = back; ? = help; q = quit
  §8.3 disabled = dim, never hidden
  §R3.4 semantic colors + paired status symbols
"""
from __future__ import annotations

import argparse
import os
import threading
import time

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import Screen
from textual.widgets import Input, Label, Static
from textual import work

from .pages.dash import DashPage
from .pages.chat import ChatPage
from .pages.workers import WorkersPage
from .pages.miclab import MicLabPage
from .pages.settings import SettingsPage
from .pages.doctor import DoctorPage
from .pages.memory import MemoryPage  # noqa: F401  (B2, F7 page)
from .pages.stt import SttPage  # B3, F8 page — live ASR transcription
from .palette import Palette
from . import theme
from . import fx
from .persona import PERSONA
from .theme import STATUS_GLYPH, STARLIGHT_THEME, ALL_THEMES
from .engine import ENGINE, _post, safe
from .engine import EngineOffline

APP_TITLE = "STARLIGHT"


# Ported from v1 (voice_tui.py LOGIN_PASSWORD) so both UIs gate identically.
LOGIN_PASSWORD = "starlight"


def fmt_uptime(s: float) -> str:
    """3h12m / 45m / 12s — topbar uptime, engine-session wall time."""
    s = int(s)
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m"
    return f"{s}s"


class TopBar(Horizontal):
    """Astra hero row (row 1): system states flank the animated centered
    name; clock, uptime, persona and alert/info close the right flank.

    HTTP only in the app's 5s worker poll; render_from is UI-thread off
    cache. The name shimmers — its gradient rotates one step per tick.
    """

    def compose(self) -> ComposeResult:
        yield Label("", id="hb-left")
        yield Label("", id="hb-name")
        yield Label("", id="hb-right")

    def on_mount(self) -> None:
        # 4Hz animation pump for the name (shimmer + comet spark). Flank
        # chips re-render from cache each beat — cheap, idempotent.
        # P15: frozen mode paints one deterministic beat (offset 0, no
        # spark) and stops the pump — ASTRA_OFFSET is module state, so a
        # random number of pre-freeze beats would otherwise poison goldens.
        if os.environ.get("TUI4_FROZEN") == "1":
            theme.ASTRA_OFFSET = 0
            self._spark_i = 0
            self.render_from(self.app)
            return
        self.set_interval(0.25, self._anim)

    def _anim(self) -> None:
        try:
            self.render_from(self.app)
        except Exception:
            pass

    def render_from(self, app) -> None:
        try:
            left = self.query_one("#hb-left", Label)
        except Exception:
            return  # modal screen replaced the DOM (tui4 flake #2)
        # ── center: shimmering wordmark + comet spark ──
        # gradient phase advances every beat; the spark sweeps the
        # letters then rests 3 beats before the next pass
        theme.ASTRA_OFFSET = (theme.ASTRA_OFFSET + 1) \
            % len(theme.ASTRA_CYCLE)
        n_letters = len("STARLIGHT")
        seq = getattr(self, "_spark_i", 0)
        spark = seq if seq < n_letters else -1
        self._spark_i = (seq + 1) % (n_letters + 3)
        self.query_one("#hb-name", Label).update(
            "🌙 " + theme.astra_wordmark(offset=theme.ASTRA_OFFSET,
                                         spark=spark))
        # ── left flank: engine · asr · tts · latency · cpu · ram · gpu ──
        stats = app._last_stats or {}
        live = app._last_health is True
        ports = stats.get("ports") or {}
        asr_up = ports.get("8765")
        tts_up = ports.get("9880") or ports.get("9890")
        # publish what the triad CLAIMS so F6 can check it instead of
        # re-deriving the same three booleans a second way (the recurring
        # header-vs-body disagreement). One writer, here — and it only
        # claims what rests on data: before the first poll lands this frame
        # would say "all down" and the doctor would flag a phantom conflict.
        tri: dict[str, bool] = {}
        if app._last_health is not None:
            tri["core"] = live
        if ports:
            tri["asr"] = bool(asr_up)
            tri["tts"] = bool(tts_up)
        app._last_triad = tri
        tts_col = theme.SOLAR if tts_up else theme.DIM
        # `api`, not `lat`: this is the :8760 /health round-trip (~1ms on
        # loopback), and reading it as end-to-end voice latency was a
        # standing lie — F6 report #9. A real turn latency needs the voice
        # loop to publish it; see known issue.
        lat = app._last_latency_ms
        if lat is None:
            lat_s, lat_col = "api —", theme.DIM
        elif lat < 120:
            lat_s, lat_col = f"api {lat}ms", theme.QUANTA
        elif lat < 400:
            lat_s, lat_col = f"api {lat}ms", theme.SOLAR
        else:
            lat_s, lat_col = f"api {lat}ms", theme.ASTRA_ROSE
        # when offline, the why beats latency — "(2.0s /health)" says
        # timeout vs refused instantly; "api —" says nothing
        if not live:
            why = getattr(app, "_last_offline_why", "")
            if why:
                lat_s, lat_col = why.replace(
                    "offline ", ""), theme.ASTRA_ROSE
        # `core` = the voice engine's own HTTP surface (:8760, ENGINE.BASE) —
        # this is what /health above probes. `eng` used to read as the same
        # thing as sysrow's :8771 dot, which is the ORCHESTRATOR (a separate
        # service). Two ports, two names — they disagreed for weeks because
        # the frame showed one label over both.
        segs = [
            f"{theme.STATUS_GLYPH['ok'] if live else theme.STATUS_GLYPH['err']} core",
            f"{theme.STATUS_GLYPH['ok'] if asr_up else theme.STATUS_GLYPH['idle']} asr",
            f"[{tts_col}]◉ tts[/{tts_col}]",
            f"[{lat_col}]{lat_s}[/{lat_col}]",
        ]
        # LIVE SWITCH ALERT (2026-09-11): "GPU asr · loading… 47s" while a
        # device swap loads — amber while running, green flash on ready.
        from .engine import alert_line
        alert = alert_line()
        if alert:
            segs.append(f"[{theme.SOLAR}]⏳ {alert}[/{theme.SOLAR}]")
        # host states (vivid tiering — emerald ok, amber warm, rose hot):
        # cpu/ram sampled from /proc in the poll worker; gpu rides the
        # engine stats payload. Hidden below 100 cols so the name wins.
        if app.size.width >= 100:
            cpu = getattr(app, "_last_cpu_pct", None)
            if cpu is not None:
                c_col = (theme.QUANTA if cpu < 60 else
                         theme.SOLAR if cpu < 85 else theme.ASTRA_ROSE)
                segs.append(f"[{c_col}]cpu {cpu}%[/{c_col}]")
            ram = getattr(app, "_last_ram_pct", None)
            if ram is not None:
                r_col = (theme.QUANTA if ram < 70 else
                         theme.SOLAR if ram < 88 else theme.ASTRA_ROSE)
                segs.append(f"[{r_col}]ram {ram}%[/{r_col}]")
            g = stats.get("gpu") or {}
            util = getattr(app, "_last_gpu_util", None)
            mu = getattr(app, "_last_vram_used_mb", None)
            mt = getattr(app, "_last_vram_total_mb", None)
            temp = getattr(app, "_last_gpu_temp", None)
            if util is None and g.get("vram_total_gb"):
                # nvidia-smi absent — engine stats payload as fallback
                util = g.get("util_pct", 0) or 0
                mu = int(g.get("vram_used_gb", 0) * 1024)
                mt = int(g["vram_total_gb"] * 1024)
            if util is not None and mt:
                fill = 100 * (mu or 0) // max(mt, 1)
                v_col = (theme.QUANTA if fill < 70 else
                         theme.SOLAR if fill < 88 else theme.ASTRA_ROSE)
                segs.append(f"[{v_col}]vram {(mu or 0)/1024:.1f}/"
                            f"{mt/1024:.0f}G[/{v_col}]")
                t_s = f" {temp}c" if temp is not None else ""
                g_col = (theme.QUANTA if util < 40 and (temp or 0) < 75
                         else theme.SOLAR if util < 75 and (temp or 0) < 85
                         else theme.ASTRA_ROSE)
                segs.append(f"[{g_col}]gpu {util}%{t_s}[/{g_col}]")
            elif live:
                segs.append(f"[{theme.DIM}]vram — gpu —[/{theme.DIM}]")
            # P7 hot-engine tags from /stats — gpt-sovits voice + omni brain
            te = stats.get("tts_engine")
            lm = stats.get("llm_mode")
            if te:
                segs.append(f"[{theme.DIM}]tts:{te}[/{theme.DIM}]")
            if lm:
                segs.append(f"[{theme.DIM}]llm:{lm}[/{theme.DIM}]")
        left.update("  ".join(segs))
        # ── right flank: persona · alert/info · uptime · clock ──
        # AGI §1: persona name uses live blended color during crossfades
        right = self.query_one("#hb-right", Label)
        p = str(stats.get("persona") or "")
        segs_r = []
        if p:
            pc = PERSONA.colors()
            segs_r.append(f"[{pc.accent}]☾ {p}[/{pc.accent}]")
        if app._tts_alive():
            segs_r.append(f"[{theme.SOLAR} bold]◉ speaking"
                          f"[/{theme.SOLAR} bold]")
        elif app._speak_msg:
            segs_r.append(f"[{theme.DIM}]{app._speak_msg}[/{theme.DIM}]")
        segs_r.append(f"[{theme.DIM}]up {fmt_uptime(time.time() - app._t0)}"
                      f"[/{theme.DIM}]" if app._t0 else "up —")
        # P15: frozen mode paints a fixed clock — strftime in render() would
        # otherwise differ between every golden run by definition.
        if os.environ.get("TUI4_FROZEN") == "1":
            segs_r.append("00:00:00")
        else:
            segs_r.append(time.strftime("%H:%M:%S"))
        right.update("  ".join(segs_r))


class TabStrip(Horizontal):
    """Row 2 — fantasy fn-key tab rail + rolling hints ticker.

    Active tab glows amber with a spinning glyph (◆◈◇✦ rotating per
    tick); inactive tabs sit dim in ⟨F-key⟩ rune brackets.
    """

    SPIN = ("◆", "◈", "◇", "✦")
    _ticker = ("Tab×2 persona · ? help", "ctrl+alt+p persona",
               "ctrl+p commands",
               "1–8 pages · ? keys", "r re-runs doctor",
               "f7 what she remembers · f8 live stt")

    def compose(self) -> ComposeResult:
        yield Label("", id="ts-tabs")
        yield Label("", id="ts-ticker")

    def render_from(self, app) -> None:
        try:
            tabs = self.query_one("#ts-tabs", Label)
        except Exception:
            return
        self._i = getattr(self, "_i", -1) + 1
        active = getattr(app.screen, "_active_page_id", None)
        fkey = dict(zip(app.PAGES,
                        ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8")))
        spin = self.SPIN[self._i % len(self.SPIN)]
        parts = []
        for pg in app.PAGES:
            k = fkey[pg]
            if pg == active:
                parts.append(f"[{theme.SOLAR} bold]{spin} ⟨{k}·{pg}⟩"
                             f"[/{theme.SOLAR} bold]")
            elif app.size.width >= 92 or len(parts) < 2:
                parts.append(f"[{theme.DIM}]⟨{k}⟩ {pg}[/{theme.DIM}]")
        tabs.update("  ".join(parts))
        self.query_one("#ts-ticker", Label).update(
            f"[{theme.DIM}]· {self._ticker[self._i % len(self._ticker)]}"
            f"[/{theme.DIM}]")


class ContextBar(Static):
    """Stable, page-aware keyboard affordances at the bottom edge."""

    HINTS = {
        # dash: speak-bar input holds focus → digits type, F-keys navigate
        "dash": "F1–F8 pages   Tab×2 persona   ? help   Ctrl+P commands",
        "chat": "Enter send   / commands   Esc dashboard   ? help",
        "workers": "↑↓ select   Enter start/stop (critical=confirm)   P place   / filter   R refresh   Esc dashboard",
        "miclab": "R record · I train · D diagnose · T autotune · ? keys · Esc dashboard",
        "settings": "↑↓ knob   Enter act   ←→ nudge   / filter   d detail   v conflicts   p presets   ? keys",
        "doctor": "↑↓ check   Enter restart (confirm)   R re-run   W watch   "
                  "D detail   X report",
        "memory": "R refresh   Esc dashboard   ? help",
        "stt": "P pause mic   C clear   Esc dashboard   ? help",
    }

    def show_page(self, page: str) -> None:
        self.update(f"[b]{page.upper()}[/b]  ·  {self.HINTS.get(page, self.HINTS['dash'])}")


class HelpOverlay(Screen):
    """`?` full-help overlay (Mono progressive-disclosure tier 2)."""

    BINDINGS = [("escape", "dismiss", "Close"), ("?", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        groups = [
            ("PAGES", [
                ("F1 / 1", "Dashboard"), ("F2 / 2", "Chat & personas"),
                ("F3 / 3", "Workers"), ("F4 / 4", "Mic Lab"),
                ("F5 / 5", "Settings"), ("F6 / 6", "Doctor"),
                ("F7 / 7", "Memory & timeline"), ("F8 / 8", "Live STT"),
            ]),
            ("GENERAL", [
                ("Enter", "Send / activate"), ("Esc", "Back one level"),
                ("Tab ×2", "Swap persona (Tab = focus)"),
                ("ctrl+alt+p", "Swap persona"),
                ("ctrl+p", "Command palette"), ("?", "This help"),
                ("ctrl+q", "Quit"),
            ]),
        ]
        out = ["[b]KEYS[/b]\n"]
        kw = max(len(k) for _t, rows in groups for k, _v in rows)
        out.append("\n[dim]LEGEND[/dim]")
        out.append(f"  [b]{'✓ · ! ✗':<{kw}}[/b]  event feed: ok · info · warn · fail")
        for title, rows in groups:
            out.append(f"\n[dim]{title}[/dim]")
            out.extend(f"  [b]{k:<{kw}}[/b]  {v}" for k, v in rows)
        # live snapshot line — context under the keys, not a wall of text
        app = self.app
        assert isinstance(app, StarlightApp)  # _t0/_last_* live on the app
        st = getattr(app, "_last_stats", None) or {}
        health = getattr(app, "_last_health", None)
        glyph = (STATUS_GLYPH["ok"] if health is True
                 else STATUS_GLYPH["err"] if health is False
                 else STATUS_GLYPH["warn"])
        word = ("live" if health is True
                else "offline" if health is False else "probing")
        g = st.get("gpu") or {}
        vram = (f" · gpu {g.get('vram_used_gb', 0):.1f}/"
                f"{g.get('vram_total_gb', 0):.0f}G"
                if g.get("vram_total_gb") else "")
        out.append(f"\n[dim]engine {glyph} {word} · up "
                    f"{fmt_uptime(time.time() - app._t0)}{vram}[/dim]")
        yield Static("\n".join(out), id="help-body")

    CSS = """
    HelpOverlay { align: center middle; background: $surface 60%; }
    #help-body { width: 52; padding: 1 2; border: round $accent;
                 background: $surface; }
    """


class LoginGate(Screen):
    """Password gate — ported from v1; `--no-login` skips (dev only).

    Rides on its own nebula shader (fx.NebulaShader) — the passphrase
    prompt floats over the same living starfield as the intro.
    """

    def compose(self) -> ComposeResult:
        yield fx.NebulaShader(id="login-fx")
        yield Static(f"[{theme.MOONLIGHT}]☽[/{theme.MOONLIGHT}]",
                     id="login-moon")
        yield Static(theme.astra_wordmark(), id="login-word")
        yield Static(f"[{theme.DIM}]✦ ─── ✧ ─── ✦[/{theme.DIM}]",
                     id="login-rule")
        yield Static(f"{APP_TITLE} · access", id="login-title")
        yield Input(placeholder="passphrase", password=True, id="login-pass")
        yield Label("", id="login-msg")

    BINDINGS = [("escape", "dismiss", "Cancel")]

    def on_mount(self) -> None:
        # fx.IntroScreen hands over characters typed during the intro —
        # applied here, after mount, so the Input actually exists.
        typed = getattr(self, "_intro_typed", "")
        if typed:
            self.query_one("#login-pass", Input).value = typed
            self.query_one("#login-pass", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.value == LOGIN_PASSWORD:
            self.dismiss()
            return
        self._tries = getattr(self, "_tries", 0) + 1
        msg = self.query_one("#login-msg", Label)
        # escalate: 1st try terse, then counts, then a real hint at 3
        if self._tries == 1:
            msg.update("✗ nope")
        elif self._tries < 3:
            msg.update(f"✗ nope — try {self._tries}")
        else:
            msg.update("✗ stuck? — hint: it's her name · ask "
                       "Starlight to reset the gate")
        event.input.value = ""

    CSS = """
    LoginGate { align: center middle; }
    #login-moon { text-style: bold; }
    #login-word { margin-bottom: 1; }
    #login-title { margin-bottom: 1; text-style: bold; color: $text-muted; }
    #login-pass { width: 34; }
    #login-msg { color: $error; margin-top: 1; }
    """


class StarlightApp(App):
    TITLE = APP_TITLE
    CSS_PATH = "theme.tcss"
    # §2.2: both F-key and common key for every page action.
    # Persona swap = DOUBLE-TAP TAB (2026-09-23, user request) + Ctrl+Alt+P.
    # History: Tab(single) → F9 → Ctrl+Shift+P → Ctrl+Alt+P → Tab² (current).
    # Ctrl+Shift+P is delivered as plain Ctrl+P (\x10) by most terminals,
    # which collides with the command-palette binding — the swap silently
    # opened the palette instead. Single Tab stays 100% focus/navigation;
    # a Tab press within _TAB2_WINDOW_MS of the previous one swaps persona.
    BINDINGS = [
        Binding("f1,1", "page('dash')", "Dash", show=False),
        Binding("f2,2", "page('chat')", "Chat", show=False),
        Binding("f3,3", "page('workers')", "Workers", show=False),
        Binding("f4,4", "page('miclab')", "Mic Lab", show=False),
        Binding("f5,5", "page('settings')", "Settings", show=False),
        Binding("f6,6", "page('doctor')", "Doctor", show=False),
        Binding("f7,7", "page('memory')", "Memory", show=False),
        Binding("f8,8", "page('stt')", "Live STT", show=False),
        Binding("ctrl+p", "palette", "Commands", show=False),
        Binding("slash", "palette", "Commands", show=False),
        Binding("ctrl+alt+p", "persona", "Persona",
                show=False, priority=True),
        Binding("question_mark", "help", "Help", show=False),
        Binding("escape", "page('dash')", "Dashboard", show=False),
        Binding("ctrl+q", "quit", "Quit", show=False),
        Binding("ctrl+s", "shader", "Shader", show=False),
        Binding("e", "debug_dump", "Debug", show=False),
    ]

    def action_debug_dump(self) -> None:
        """P2 escape hatch: dump the raw syslog ring into the chat log.

        Non-conversation events (ASRSwapRestart / SysmonAlert /
        ASRRecovered / ConfigChanged) are collapsed to one tally line in
        the transcript, so the measured detail needs a home. `E` writes
        the last DEBUG_TAIL ring entries verbatim; the transcript stays
        signal-only without hiding anything. Safe as a bare letter: a
        focused Input consumes printable keys before bindings see them.
        """
        from .pages.chat import DEBUG_TAIL, SYS_NOISE
        from textual.widgets import RichLog
        try:
            log = self.screen_stack[0].query_one("#chat-log", RichLog)
        except Exception:
            return          # no chat page mounted (gated boot)
        try:
            events = (ENGINE.events() or {}).get("events") or []
        except Exception:
            log.write("[dim]engine offline — no ring to dump[/dim]")
            return
        rows = [e for e in events if e.get("event") in SYS_NOISE]
        if not rows:
            log.write("[dim]no syslog events in the ring[/dim]")
            return
        log.write(f"[dim]── raw syslog tail ({len(rows)} of ring) ──[/dim]")
        for ev in rows[-DEBUG_TAIL:]:
            data = " ".join(f"{k}={v}" for k, v in (ev.get("data") or {}).items())
            log.write(f"[dim]{ev.get('event', '?')} {data[:100]}[/dim]")

    def action_shader(self) -> None:
        """Cycle the global shader (nebula · aurora · ember · moonpool)
        across intro, login and the page backdrop at once."""
        fx.NebulaShader._active = fx.SHADERS[
            (fx.SHADERS.index(fx.NebulaShader._active) + 1) % len(fx.SHADERS)]
        self.flash(f"shader · {fx.NebulaShader._active}")
        for sh in self.query(fx.NebulaShader):
            sh._t = 0
            sh.refresh()

    def __init__(self, no_login: bool = False, page: str = "dash") -> None:
        super().__init__()
        self._no_login = no_login
        self._page = page
        self._t0 = time.time()
        self._last_health: bool | None = None  # None = unknown/probing
        # topbar chip state (live /stats telemetry, worker-fetched only)
        self._last_stats: dict | None = None
        self._last_latency_ms: int | None = None
        self._last_offline_why: str = ""  # "offline (2.0s /health)" diag
        self._speak_msg: str = ""  # transient acks surfacing in the topbar
        self._tts_ts = 0.0
        self._tts_state = False

    def compose(self) -> ComposeResult:
        yield TopBar()
        yield TabStrip()
        with Horizontal(id="pages"):
            # env shader: 2fps ambient drift BEHIND every page (auto envs).
            # Nebula is ~4k cells/frame — 15fps here would chew CPU for a
            # backdrop; login/intro carry the 15fps hero instances.
            yield fx.NebulaShader(fps=2.0, id="page-fx")
            yield DashPage(id="page-dash")
            yield ChatPage(id="page-chat")
            yield WorkersPage(id="page-workers")
            yield MicLabPage(id="page-miclab")
            yield SettingsPage(id="page-settings")
            yield DoctorPage(id="page-doctor")
            yield MemoryPage(id="page-memory")
            yield SttPage(id="page-stt")
        yield ContextBar(id="context-bar")

    def on_mount(self) -> None:
        # RESEARCH §3.1: real Theme object — TCSS $primary/$accent/$success
        # resolve from tui4.theme (single palette source), not textual-dark.
        self.register_theme(STARLIGHT_THEME)
        for _t in ALL_THEMES:
            self.register_theme(_t)  # B6: alternates, cycle via settings
        self.theme = "starlight"
        for pid in ("page-chat", "page-workers", "page-miclab",
                    "page-settings", "page-doctor", "page-memory",
                    "page-stt"):
            self.query_one(f"#{pid}").display = False
        if self._no_login:
            # no intro → hide the env shader with the gate it would sit
            # behind (dev/snapshot mode keeps the flat look)
            self.query_one("#page-fx").display = False
        PERSONA.load_saved()
        PERSONA.subscribe(self._on_persona)
        if not self._no_login:
            # cinematic intro under the gate; typed chars flow through
            # into the passphrase (skip = any key / enter / 4.2s timer).
            # push_screen BEFORE the page-switch below keeps dash page-0
            # on the home screen — intro rides on top of the stack.
            self.push_screen(fx.IntroScreen())
        # defer: pages aren't mounted yet inside on_mount — show/hide now
        # silently no-ops layout (dash rendered nothing, #1 pty-test find)
        self.call_after_refresh(self.action_page, self._page)
        self._set_size_mode()
        # P15: TUI4_FROZEN=1 (snapshot gate) skips every repeating timer —
        # clock, health poll, name shimmer — so golden SVGs are stable.
        # The _freeze walk in test_snapshots.py is the second line of
        # defense (pages' own timers) and the only one needed for pages.
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        self.set_interval(1.0, self._tick)

    def on_resize(self, _event=None) -> None:
        self._set_size_mode()

    def _set_size_mode(self) -> None:
        """Apply coarse layout bands; TCSS owns the actual presentation."""
        width, height = self.size
        self.set_class(width < 92, "narrow")
        self.set_class(width < 68 or height < 20, "compact")
        self.set_interval(5.0, self._health_poll)  # cheap; renders in _tick

    @work(thread=True, exclusive=True)
    def _health_poll(self) -> None:
        # P8.1: topbar glyph reflects REAL engine state (§R3.4) — the old
        # hardcoded "◉ live" lied offline. Thread worker: the 2s-timeout
        # HTTP probe must never block the UI loop. Renders via _tick.
        t0 = time.perf_counter()
        try:
            ENGINE.health()          # raises EngineOffline when unreachable
            self._last_health = True
            self._last_latency_ms = int((time.perf_counter() - t0) * 1000)
            self._last_offline_why = ""  # stale diag cleared on recovery
        except EngineOffline as e:
            self._last_health = False
            # engine.py carries the failing path+elapsed — surface WHY
            self._last_offline_why = str(e)
        # chips ride the same 5s poll (dash's 2s sysrow refresh also feeds
        # them when mounted — freshest source wins, worker-writes only)
        stats = safe(ENGINE.stats, None)
        if stats is not None:
            self._last_stats = stats
        self._sample_host()

    def _sample_host(self) -> None:
        """Host CPU/RAM from /proc (thread-worker only — never the UI
        loop). Cheap text reads; GPU rides the engine's stats payload."""
        try:
            with open("/proc/stat") as f:
                parts = f.readline().split()[1:]
            vals = [int(x) for x in parts]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals)
            prev = getattr(self, "_cpu_prev", None)
            if prev:
                d_t, d_i = total - prev[1], idle - prev[0]
                if d_t > 0:
                    self._last_cpu_pct = round(100 * (1 - d_i / d_t))
            self._cpu_prev = (idle, total)
            mem = {}
            with open("/proc/meminfo") as f:
                for ln in f:
                    if ln.startswith(("MemTotal:", "MemAvailable:")):
                        k, v = ln.split(":", 1)
                        mem[k] = int(v.strip().split()[0])
                        if len(mem) == 2:
                            break
            if "MemTotal" in mem and "MemAvailable" in mem:
                self._last_ram_pct = round(
                    100 * (1 - mem["MemAvailable"] / mem["MemTotal"]))
        except Exception:
            pass
        # GPU/VRAM straight from nvidia-smi — authoritative even when the
        # voice engine is down (the stats-payload path is only a fallback).
        try:
            import subprocess
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,"
                 "memory.total,temperature.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4).stdout.strip()
            if out:
                u, mu, mt, tp = [int(float(x)) for x in
                                 out.splitlines()[0].split(",")]
                self._last_gpu_util = u
                self._last_gpu_temp = tp
                self._last_vram_used_mb = mu
                self._last_vram_total_mb = mt
        except Exception:
            pass  # no dGPU / no driver — render falls back to engine stats

    def _tts_alive(self) -> bool:
        """Speaking verdict off the cached /stats (no HTTP in _tick)."""
        if time.time() - self._tts_ts > 2.0:
            self._tts_ts = time.time()
            self._tts_state = bool((self._last_stats or {})
                                   .get("worker_speaking"))
        return self._tts_state

    def flash(self, msg: str) -> None:
        """Transient topbar ack — shows in the speak chip slot (dim), fades
        after 6s. Replaces the old #tb-stage label the modal screens wrote."""
        self._speak_msg = msg

        def _clear() -> None:
            if self._speak_msg == msg:
                self._speak_msg = ""
        self.set_timer(6.0, _clear)

    PAGES = ("dash", "chat", "workers", "miclab", "settings",
             "doctor", "memory", "stt")

    def _tick(self) -> None:
        # TopBar + TabStrip carry states/tabs/ticker; modal screens
        # (palette/help) restore (tui4 flake #2) — skip then.
        # _PT_DEBUG: swallow-to-file so pty flakes print their cause
        # instead of vanishing into the except.
        try:
            strip = self.query(TopBar)  # pi-lens-ignore: python-sql-injection
            if strip:
                strip.first().render_from(self)
            strip = self.query(TabStrip)  # pi-lens-ignore: python-sql-injection
            if strip:
                strip.first().render_from(self)
        except Exception as e:
            import os as _os, time as _t
            with open("/tmp/tui4_tick_err.log", "a") as f:
                f.write(f"{_t.strftime('%H:%M:%S')} {type(e).__name__}: {e}\n")
        # FOCUS HEAL (2026-09-11): a page-switch race can leave focus on a
        # HIDDEN widget (dash speak-input while settings shows) — ↑↓/Enter
        # then vanish into the invisible input and the new page "can't be
        # selected". Self-heal: hand focus back to the displayed page.
        try:
            focused = self.focused
            # .display is the widget's OWN flag — a visible input inside a
            # hidden page reads True, so the old check never fired (2026-09-
            # 11: F4 keys vanished into the hidden dash speak-input). Walk
            # ancestors: focused is stale if any is hidden.
            if focused is not None and any(
                    not a.display for a in focused.ancestors):
                home = self.screen_stack[0]
                for wid in ("page-dash", "page-chat", "page-workers",
                            "page-miclab", "page-settings", "page-doctor",
                            "page-memory", "page-stt"):
                    w = home.query_one(f"#{wid}")
                    if w.display:
                        w.focus()
                        break
        except Exception:
            pass

    # ── actions ─────────────────────────────────────────────────────
    def _panel_mic(self, name: str) -> None:
        # Voice-loop mic policy for the page being shown (2026-09-12):
        #   chat  -> typed input; env noise must not wake or ghost-reply: mute
        #   stt   -> panel streams mic to ASR itself; wake/backchannel off via
        #            wake_enabled:false, recording stays alive for clap feed
        #   other -> unmuted, voice loop as normal
        # (stt.py streams the mic straight to ASR :8765 on its own — the
        # voice loop has nothing to add there, so full mute is correct.)
        # mic_muted is the single gate: it stops wake, clap, conversation
        # auto-record, backchannels and the phantom-reply path in one place.
        payload = {"mic_muted": name in ("chat", "stt")}

        def _push():
            if os.environ.get("TUI4_FROZEN") == "1":
                return  # snapshot gate: never touch the live engine
            try:
                _post("/config", payload)
            except Exception:
                pass  # engine offline - nothing to tell

        threading.Thread(target=_push, daemon=True).start()

    async def action_quit(self) -> None:
        # Don't leave the engine muted behind (2026-09-12 panel-mute fix).
        # F3 typing pass: base App.action_quit is async in Textual 0.89 —
        # the old sync override discarded an unawaited coroutine, so ctrl+q
        # muted the panel but never exited.
        self._panel_mic("dash")
        await super().action_quit()

    def action_page(self, name: str) -> None:
        self._panel_mic(name)
        ids = {"dash": "page-dash", "chat": "page-chat",
               "workers": "page-workers", "miclab": "page-miclab",
               "settings": "page-settings", "doctor": "page-doctor",
               "memory": "page-memory", "stt": "page-stt"}
        # pages live on the DEFAULT screen (stack[0]) — action_page can fire
        # while a modal (login gate) is active, and App.query_one would then
        # search only the modal's DOM and crash (P6 gated-boot find)
        home = self.screen_stack[0]
        page = home.query_one(f"#{ids[name]}")
        page.display = True
        # AGI §5: 150ms warp — quick fade on the incoming page (0.89's
        # animator can't blend Transform objects, so scale is set instantly
        # and opacity carries the motion feel)
        page.styles.opacity = 0.0
        page.styles.transform = "scale(0.965)"
        page.styles.animate("opacity", 1.0, duration=0.15)
        # focus must move BEFORE the old page hides — a display:none widget
        # holding focus crashes the 0.89 renderer (2026-09-11: a FocusError
        # raised here (e.g. page not yet visible) silently left focus on
        # the dash speak-input → settings' arrows dead. Retry the focus
        # AFTER the hide loop: hiding focused widgets can steal focus back.
        inputs = list(page.query(Input))  # pi-lens-ignore: python-sql-injection
        try:
            (inputs[0] if inputs else page).focus()
        except Exception:
            pass
        for key, wid in ids.items():
            if key != name:
                home.query_one(f"#{wid}").display = False
        try:
            (inputs[0] if inputs else page).focus()
        except Exception:
            pass
        home.query_one("#context-bar", ContextBar).show_page(name)
        # AGI §2: the living core runs only while F1 is on screen
        try:
            core = home.query_one("#living-core")
            (core.resume if name == "dash" else core.halt)()
        except Exception:
            pass

    def action_persona(self) -> None:
        other = PERSONA.toggle()
        self.flash(f"persona → {other}")

    # ── double-tap Tab = persona swap ────────────────────────────────
    # Single Tab → normal focus cycle. A second Tab inside the window
    # counts as the swap gesture (persona toggles once per gesture, so
    # Tab-Tab-Tab-Tab = two swaps, no runaway).
    _TAB2_WINDOW_MS = 350

    def action_focus_next(self) -> None:
        now_ms = int(time.time() * 1000)
        last = getattr(self, "_last_tab_ms", 0)
        self._last_tab_ms = now_ms
        if now_ms - last <= self._TAB2_WINDOW_MS:
            self._last_tab_ms = 0  # one swap per double-tap
            self.action_persona()
            return
        super().action_focus_next()

    def _on_persona(self, persona) -> None:
        """Crossfade hook — TopBar/TabStrip re-render on the next tick."""
        pass

    def action_help(self) -> None:
        # AGI §0: `?` opens the key reference as a MODAL overlay — the
        # running app keeps living underneath it.
        self.push_screen(HelpOverlay())

    def action_palette(self) -> None:
        self.push_screen(Palette(self))

    def action_command_palette(self) -> None:
        # Textual ships a built-in palette on ctrl+p — ours wins.
        self.action_palette()


def main() -> None:
    ap = argparse.ArgumentParser(prog="starlight tui4")
    ap.add_argument("--no-login", action="store_true")
    ap.add_argument("--page", default="dash",
                    choices=("dash", "chat", "workers", "miclab",
                             "settings", "doctor", "memory", "stt"))
    args, _ = ap.parse_known_args()
    print("\n".join(theme.astra_banner(56).splitlines()))
    print(f"  [{theme.DIM}]gpt-6 astra day build · f1–f8 · ctrl+p commands"
          f"[/{theme.DIM}]\n")
    StarlightApp(no_login=args.no_login, page=args.page).run()


if __name__ == "__main__":
    main()
