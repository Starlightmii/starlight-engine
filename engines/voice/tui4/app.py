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
import time

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, Label, Static
from textual import work

from .pages.dash import DashPage
from .pages.chat import ChatPage
from .pages.workers import WorkersPage
from .pages.miclab import MicLabPage
from .pages.settings import SettingsPage
from .pages.doctor import DoctorPage
from .pages.memory import MemoryPage  # noqa: F401  (B2, F7 page)
from .palette import Palette
from . import theme
from .theme import STATUS_GLYPH, STARLIGHT_THEME, ALL_THEMES
from .engine import ENGINE, safe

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
    """§1.3 Region A — identity + live state, one row, never moves."""

    def compose(self) -> ComposeResult:
        yield Label(f"🌙 {theme.astra_wordmark()}", id="tb-title")
        yield Label("", id="tb-persona")
        yield Label("", id="tb-speak")
        yield Label("", id="tb-face")
        yield Label("", id="tb-gpu")
        yield Label("", id="tb-health")
        yield Label("", id="tb-clock")


class HelpOverlay(Screen):
    """`?` full-help overlay (Mono progressive-disclosure tier 2)."""

    BINDINGS = [("escape", "dismiss", "Close"), ("?", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        groups = [
            ("PAGES", [
                ("F1 / 1", "Dashboard"), ("F2 / 2", "Chat & personas"),
                ("F3 / 3", "Workers"), ("F4 / 4", "Mic Lab"),
                ("F5 / 5", "Settings"), ("F6 / 6", "Doctor"),
                ("F7 / 7", "Memory & timeline"),
            ]),
            ("GENERAL", [
                ("Enter", "Send / activate"), ("Esc", "Back one level"),
                ("ctrl+p", "Command palette"), ("?", "This help"),
                ("ctrl+q", "Quit"),
            ]),
        ]
        out = ["[b]KEYS[/b]\n"]
        for title, rows in groups:
            out.append(f"\n[dim]{title}[/dim]")
            out.extend(f"  [b]{k}[/b]  {v}" for k, v in rows)
        # live snapshot line — context under the keys, not a wall of text
        app = self.app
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
    """Password gate — ported from v1; `--no-login` skips (dev only)."""

    def compose(self) -> ComposeResult:
        yield Static(f"{APP_TITLE} · access", id="login-title")
        yield Input(placeholder="passphrase", password=True, id="login-pass")
        yield Label("", id="login-msg")

    BINDINGS = [("escape", "dismiss", "Cancel")]

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.value == LOGIN_PASSWORD:
            self.dismiss()
        else:
            self.query_one("#login-msg", Label).update("✗ nope")

    CSS = """
    LoginGate { align: center middle; }
    #login-title { margin-bottom: 1; text-style: bold; }
    #login-pass { width: 34; }
    #login-msg { color: $error; }
    """


class StarlightApp(App):
    TITLE = APP_TITLE
    CSS_PATH = "theme.tcss"
    # §2.2: both F-key and common key for every page action.
    BINDINGS = [
        Binding("f1,1", "page('dash')", "Dash", show=False),
        Binding("f2,2", "page('chat')", "Chat", show=False),
        Binding("f3,3", "page('workers')", "Workers", show=False),
        Binding("f4,4", "page('miclab')", "Mic Lab", show=False),
        Binding("f5,5", "page('settings')", "Settings", show=False),
        Binding("f6,6", "page('doctor')", "Doctor", show=False),
        Binding("f7,7", "page('memory')", "Memory", show=False),
        Binding("ctrl+p", "palette", "Commands", show=False),
        Binding("question_mark", "help", "Help"),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, no_login: bool = False, page: str = "dash") -> None:
        super().__init__()
        self._no_login = no_login
        self._page = page
        self._t0 = time.time()
        self._last_health: bool | None = None  # None = unknown/probing
        # topbar chip state (live /stats telemetry, worker-fetched only)
        self._last_stats: dict | None = None
        self._last_latency_ms: int | None = None
        self._speak_msg: str = ""  # transient acks surfacing in the topbar
        self._tts_ts = 0.0
        self._tts_state = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield TopBar()
        with Horizontal(id="pages"):
            yield DashPage(id="page-dash")
            yield ChatPage(id="page-chat")
            yield WorkersPage(id="page-workers")
            yield MicLabPage(id="page-miclab")
            yield SettingsPage(id="page-settings")
            yield DoctorPage(id="page-doctor")
            yield MemoryPage(id="page-memory")
        yield Footer()

    def on_mount(self) -> None:
        # RESEARCH §3.1: real Theme object — TCSS $primary/$accent/$success
        # resolve from tui4.theme (single palette source), not textual-dark.
        self.register_theme(STARLIGHT_THEME)
        for _t in ALL_THEMES:
            self.register_theme(_t)  # B6: alternates, cycle via settings
        self.theme = "starlight"
        for pid in ("page-chat", "page-workers", "page-miclab",
                    "page-settings", "page-doctor", "page-memory"):
            self.query_one(f"#{pid}").display = False
        if not self._no_login:
            self.push_screen(LoginGate())
        # defer: pages aren't mounted yet inside on_mount — show/hide now
        # silently no-ops layout (dash rendered nothing, #1 pty-test find)
        self.call_after_refresh(self.action_page, self._page)
        self.set_interval(1.0, self._tick)
        self.set_interval(5.0, self._health_poll)  # cheap; renders in _tick

    @work(thread=True, exclusive=True)
    def _health_poll(self) -> None:
        # P8.1: topbar glyph reflects REAL engine state (§R3.4) — the old
        # hardcoded "◉ live" lied offline. Thread worker: the 2s-timeout
        # HTTP probe must never block the UI loop. Renders via _tick.
        t0 = time.perf_counter()
        payload = safe(ENGINE.health, None)
        self._last_health = payload is not None
        if payload is not None:
            self._last_latency_ms = int((time.perf_counter() - t0) * 1000)
        # chips ride the same 5s poll (dash's 2s sysrow refresh also feeds
        # them when mounted — freshest source wins, worker-writes only)
        stats = safe(ENGINE.stats, None)
        if stats is not None:
            self._last_stats = stats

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
             "doctor", "memory")

    def _tick(self) -> None:
        # modal screens (palette/help) replace the DOM — the topbar is not
        # queryable then; skip instead of crashing the pump (tui4 flake #2)
        try:
            clock = self.query_one("#tb-clock", Label)
        except Exception:
            return
        clock.update(time.strftime("%H:%M:%S")
                     + (f" · up {fmt_uptime(time.time() - self._t0)}"
                        if self._t0 else ""))
        # v1 page tabs: bright = active page, dim = rest. Narrow terminals
        # drop inactive tabs (§1.6 compact band) — title/health stay.
        active_id = getattr(self.screen, "_active_page_id", None)
        parts = []
        shown = 0
        cols = self.size.width
        for pg in self.PAGES:
            if pg == active_id:
                parts.append(f"[{theme.MOONLIGHT} bold]◆ {pg}"
                             f"[/{theme.MOONLIGHT} bold]")
            elif cols >= 100 or shown < 2:
                parts.append(f"[{theme.DIM}]◇ {pg}[/{theme.DIM}]")
                shown += 1
        self.query_one("#tb-persona", Label).update("  ".join(parts))
        stats = self._last_stats or {}  # cached /stats, worker-refreshed
        # speaking badge: badge-or-nothing (§R3.4 — presence, not color)
        speak = self.query_one("#tb-speak", Label)
        if self._tts_alive():
            speak.update(f"[{theme.ACCENT}]◉ speaking[/{theme.ACCENT}]")
        elif self._speak_msg:
            speak.update(f"[{theme.DIM}]{self._speak_msg}[/{theme.DIM}]")
        else:
            speak.update("")
        # persona chip: which face she's wearing (last woken persona, from
        # /stats.persona). Blank offline.
        face = self.query_one("#tb-face", Label)
        p = str(stats.get("persona") or "") if stats else ""
        face.update(f"[{theme.MOONLIGHT}]☾ {p}[/{theme.MOONLIGHT}]"
                    if p else "")
        # GPU chip: real /stats telemetry (2s-fresh server-side). Blank
        # offline; util goes accent-colored only above the quiet threshold.
        gpu = self.query_one("#tb-gpu", Label)
        g = stats.get("gpu") or {}
        if g.get("vram_total_gb"):
            util = g.get("util_pct") or 0
            mem = (f"{g.get('vram_used_gb'):.1f}/{g['vram_total_gb']:.0f}G")
            if util >= 40:
                gpu.update(f"gpu [{theme.ACCENT}]{util}%[/{theme.ACCENT}]"
                           f" · {mem}")
            else:
                gpu.update(f"gpu {util}% · {mem}")
        else:
            gpu.update("")
        # health glyph pair per §R3.4 (color + symbol, never color alone)
        # P8.1: real state — ◉ live / ▲ … / ✗ offline + client-side probe
        # latency, so 'live' also says how live.
        health = self.query_one("#tb-health", Label)
        lat = self._last_latency_ms
        lat_s = f" {lat:.0f}ms" if lat is not None else ""
        if self._last_health is True:
            health.update(f"{STATUS_GLYPH['ok']} live{lat_s}")
        elif self._last_health is None:
            health.update(f"{STATUS_GLYPH['warn']} …")
        else:
            health.update(f"{STATUS_GLYPH['err']} offline")

    # ── actions ─────────────────────────────────────────────────────
    def action_page(self, name: str) -> None:
        ids = {"dash": "page-dash", "chat": "page-chat",
               "workers": "page-workers", "miclab": "page-miclab",
               "settings": "page-settings", "doctor": "page-doctor",
               "memory": "page-memory"}
        # pages live on the DEFAULT screen (stack[0]) — action_page can fire
        # while a modal (login gate) is active, and App.query_one would then
        # search only the modal's DOM and crash (P6 gated-boot find)
        home = self.screen_stack[0]
        page = home.query_one(f"#{ids[name]}")
        page.display = True
        # v1 look: page tabs in topbar track the active page (stack[0]:
        # survives modal push/pop, unlike self.screen)
        home._active_page_id = name
        # §10.1 Standard tier (150–300ms): quick fade on the incoming page
        page.styles.opacity = 0.0
        page.styles.animate("opacity", 1.0, duration=0.18)
        # focus must move BEFORE the old page hides — a display:none widget
        # holding focus crashes the 0.89 renderer
        inputs = [w for w in page.query(Input)]
        (inputs[0] if inputs else page).focus()
        for key, wid in ids.items():
            if key != name:
                home.query_one(f"#{wid}").display = False

    def action_help(self) -> None:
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
                             "settings", "doctor", "memory"))
    args, _ = ap.parse_known_args()
    print("\n".join(theme.astra_banner(56).splitlines()))
    print(f"  [{theme.DIM}]gpt-6 astra day build · f1–f7 · ctrl+p commands"
          f"[/{theme.DIM}]\n")
    StarlightApp(no_login=args.no_login, page=args.page).run()


if __name__ == "__main__":
    main()
