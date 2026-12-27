"""StarlightApp — shell: topbar, page tabs, footer, login gate, help overlay.

Mono standard mapping:
  §1.3 three-region layout → topbar / content pages / footer key strip
  §1.4 footer shows keys for the CURRENT context, always visible
  §2.2 case-insensitive commands; Esc = back; ? = help; q = quit
  §8.3 disabled = dim, never hidden
  §R3.4 semantic colors + paired status symbols

L0 (one truth): the shell owns THE poller (app._poll_loop) and THE UI
publish tick; pages read STORE and never open their own HTTP timer.
"""
# Textual 0.89's stubs type Widget.styles/children narrowly and know
# nothing of this package's own widget methods, so Pyright reports
# framework-typing artifacts here (styles.transform, core.resume, ...).
# Same pragma settings.py already ships for the same reason; the runtime
# gates (smoke 68 + pty 8 + 8 goldens) are what actually verify this file.
# pyright: reportAttributeAccessIssue=false, reportOptionalMemberAccess=false
from __future__ import annotations

import argparse
import contextlib
import os
import tempfile
import threading
import time

from rich.cells import cell_len
from rich.markup import escape
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Label, Static
from textual import work

from .pages.dash import DashPage
from .pages.chat import ChatPage
from .pages.workers import WorkersPage
from .pages.miclab import MicLabPage
from .pages.settings_kit import SettingsKitPage
from .pages.doctor import DoctorPage
from .pages.memory import MemoryPage  # noqa: F401  (B2, F7 page)
from .pages.stt import SttPage  # B3, F8 page — live ASR transcription
from .palette import Palette
from .mission_strip import MissionStrip
from . import cadence, theme
from . import fx, lightfield
from .persona import PERSONA
from .store import STORE, alternate_route, service_ports, notify as store_notify
from .kitwidgets import BannerStack, KeyMap, StateOrb, card
from . import cockpit_themes
from .engine import ENGINE, _post

APP_TITLE = "STARLIGHT"




def fmt_uptime(s: float) -> str:
    """3h12m / 45m / 12s — topbar uptime, engine-session wall time."""
    try:
        s = int(s)
    except (TypeError, ValueError, OverflowError):
        return "—"
    if s < 0:
        return "—"
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m"
    return f"{s}s"


# The frozen epoch (TUI4_FROZEN=1): one fixed instant the whole
# frame agrees on — the clock, the event stamps, the message times.
# 2025-06-15 22:24:14 local (the kit's own demo session starts here).
FROZEN_NOW = 1750006454.0


class TopBar(Horizontal):
    """One-line status header (design kit, 2026-10-19).

    Left: `✦ starlight` brand · persona · one voice-state pill. Right:
    resources (api · cpu · ram · vram · gpu), swap alert, uptime, clock.
    Replaces the rainbow shimmer wordmark + flanking stat soup — session
    stats live on the Dash tiles only, and the header repaints on the
    app's 1 Hz tick instead of a 4 Hz shimmer pump.
    """

    def compose(self) -> ComposeResult:
        yield Label("", id="hb-left")
        yield Label("", id="hb-right")

    def on_mount(self) -> None:
        # one immediate paint; live refreshes ride the app tick (1 Hz)
        self.render_from(self.app)

    @staticmethod
    def _brand(p, compact=False):
        star = p["mark"] + ("" if compact else " ")
        return f"[b {p['cyan']}]{star}[/] [b {p['text']}]STARLIGHT[/]"

    @staticmethod
    def _clock():
        now = FROZEN_NOW if os.environ.get("TUI4_FROZEN") == "1" else time.time()
        return time.strftime("%H:%M:%S", time.localtime(now))

    def _render_compact(self, app, left: Label) -> None:
        """The kit's CompactHeader: brand · persona · the state pill."""
        p = theme.shell_pal(app)
        segs = [self._brand(p, compact=True)]
        persona = str(STORE.get("persona") or "")
        if persona:
            segs.append(f"[b {p['pink']}]{escape(persona.replace('_', ' ').title())}[/]")
        segs.append(" " + self._pill(app))
        line = Text.from_markup(" ".join(segs))
        left.update(line)
        right = self.query_one("#hb-right", Label)
        room = max(0, app.size.width - line.cell_len - 4)
        if app._speak_msg:
            ack = self._ack(app, p)
            ack.truncate(room, overflow="ellipsis")
            right.update(ack)
            return
        g = ((STORE.get("stats") or {}).get("gpu") or {}) if STORE.gpu_age() <= 6 else {}
        used, total = g.get("vram_used_gb"), g.get("vram_total_gb")
        vram = "—"
        if type(used) in (int, float) and type(total) in (int, float) and 0 <= used <= total and total > 0:
            vram = f"{used:.1f}/{total:.0f}G"
        clock = self._clock()
        tail = Text("", no_wrap=True)
        if room >= len(clock) + len(vram) + 7:
            tail.append(f"vram {vram}  ", style=p["muted"])
        if room >= len(clock):
            tail.append(clock, style=p["text"])
        right.update(tail)

    @staticmethod
    def _ack(app, p):
        message = " ".join(app._speak_msg.strip(" ·").split())
        role = "rose" if message.startswith(("×", "✗")) else "mint" if message.startswith("✓") else "cyan"
        ack = Text(message, style="bold "+p[role], no_wrap=True, overflow="ellipsis")
        if app.has_class("compact") or app.has_class("voice-view"):
            ack.truncate(max(8, app.size.width // 2 - 2), overflow="ellipsis")
        return ack

    def _pill(self, app) -> str:
        """Pair the state with a glyph and a tint from the current theme."""
        p = theme.shell_pal(app)

        def chip(col: str, glyph: str, word: str) -> str:
            slot = theme.blend(col, p["surface"], .14)
            return f"[b {col} on {slot}] {glyph} {word} [/]"

        sample, debug = STORE.voice_sample()
        stats = sample.value
        if STORE.has("core_up") and not STORE.get("core_up"):
            return chip(p["rose"], "✕", "offline")
        if stats is None:
            return chip(p["amber"], "○", "voice unavailable") if STORE.has("core_up") else f"[{p['faint']}]○ probing[/{p['faint']}]"
        if STORE.sample_age("stats") > 6:
            return chip(p["amber"], "○", "signal lost")
        from .power import voice_state
        state = voice_state(stats)
        if state and state[0] in ("Locked", "Switching"):
            return chip(p["amber"], "☾", state[0].lower())
        if STORE.playing(stats):
            return chip(p["pink"], "◉", "speaking")
        from .activity_view import active,view,phase_label
        av=view(stats)
        if av and not av.get("stale") and av.get("assistant",{}).get("sleeping"):
            return chip(p["lav"],"☾","sleeping")
        if av and not av.get("stale") and av.get("pending_approvals"):
            return chip(p["amber"], "◇", "approval")
        task=active(av)
        if task:
            return chip(p["lav"],"◉",phase_label(task))
        if state:
            return chip(p["cyan"], "○", state[0])
        if stats.get("mic_muted"):
            return (chip(p["cyan"], "◉", "ASR lab") if stats.get("mic_muted_owner") == "tui4:stt"
                    else chip(p["amber"], "○", "mic paused"))
        if stats.get("voice_loop_enabled") is False:
            return chip(p["amber"], "○", "voice disabled")
        if (stats.get("capture") or {}).get("running") is False:
            return chip(p["amber"], "○", "mic stopped")
        if (stats.get("command_buffer") or {}).get("recording"):
            return chip(p["cyan"], "◉", "hearing")
        if stats.get("mic_muted_owner") == "tui4:stt":
            return chip(p["cyan"], "◉", "ASR lab")
        gate = debug.get("vad_gate") or {}
        if gate.get("is_speech"):
            return chip(p["cyan"], "◉", "hearing")
        if (stats.get("live_asr") or {}).get("active"):
            return chip(p["lav"], "◌", "transcribing")
        if stats.get("post_wake"):
            return chip(p["lav"], "◉", "thinking")
        return chip(p["cyan"], "◉", "listening")

    def render_from(self, app) -> None:
        try:
            left = self.query_one("#hb-left", Label)
        except Exception:
            return  # modal screen replaced the DOM (tui4 flake #2)
        live = STORE.get("core_up")
        asr_up = STORE.get("asr_up")
        tts_up = STORE.get("tts_up")
        # Publish the triad for F6/F8 to reconcile against. Only claim what
        # rests on data: before the first poll lands, an empty dict beats a
        # phantom "all down" that the doctor would flag as a conflict.
        tri: dict[str, bool | None] = {}
        stats = STORE.get("stats") or {}
        asr_port, tts_port = service_ports(stats)
        if STORE.has("core_up"):
            tri["core"] = live
        if STORE.has("asr_up") and not alternate_route(stats, asr_port):
            tri["asr"] = asr_up
        if STORE.has("tts_up") and not alternate_route(stats, tts_port):
            tri["tts"] = tts_up
        mode = STORE.live_llm_mode()
        power = stats.get("power") or {}
        local_off = (power.get("components") or {}).get("llm") is False and not alternate_route(stats, 8081)
        local, cloud = STORE.get("llm_up"), STORE.get("omni_up")
        if mode == "local" and not local_off:
            tri["llm"] = local
        elif mode in ("omni", "both") and not alternate_route(stats, 20128):
            # A local socket check cannot report on an external gateway.
            tri["llm"] = (cloud if mode == "omni" or local_off else
                          True if local is True or cloud is True else
                          False if local is False and cloud is False else None)
        app._last_triad = tri
        if live is False or STORE.sample_age("stats") > 6:
            app._last_triad = {k: v for k, v in tri.items() if k == "core"}
        if app.has_class("voice-view"):
            p = theme.shell_pal(app)
            name = str(STORE.get("persona") or PERSONA.current.key).replace("_", " ").title()
            left.update(self._brand(p) + f"  [{p['muted']}]╱[/]  [b {p['pink']}]{escape(name)}[/]  " + self._pill(app))
            detail = lightfield.NAMES[app.voice_shader] + ("  ·  paused" if app.motion_paused else "")
            if app._speak_msg:
                detail = self._ack(app, p)
            self.query_one("#hb-right", Label).update(detail)
            return
        if app.has_class("compact"):
            self._render_compact(app, left)
            return
        # Brand, active persona, current voice state and transient feedback.
        sp = theme.shell_pal(app)
        text = self._brand(sp)
        p = str(STORE.get("persona") or "")
        if p:
            text += f"[{sp['faint']}]  ╱  [/]"
            text += f"[b {sp['pink']}]{escape(p.replace('_', ' ').title())}[/]"
            text += "  "
        from .power import live_power
        preset = live_power().get("persona")
        if preset and preset != "default":
            style = "J.A.R.V.I.S." if preset == "jarvis" else str(preset).replace("_", " ").title()
            text += f"[{sp['muted']}]·  {escape(style)}[/]  "
        text += self._pill(app)
        if app._speak_msg:
            left_part = Text.from_markup(text)
            left_part.append("  ")
            ack = self._ack(app, sp)
            ack.truncate(max(12, app.size.width-left_part.cell_len-29), overflow="ellipsis")
            left_part.append_text(ack)
            text = left_part
        left.update(text)
        # ── right: resources · alert · uptime · clock ──
        right = self.query_one("#hb-right", Label)
        segs_r = []
        # The kit's header carries the RESOURCES only — brand · persona ·
        # state pill | vram · cpu · ram · up · clock. The api round-trip
        # and the gpu util were duplicates of other surfaces.
        if STORE.has("core_up") and not live:
            why = STORE.why
            if why:
                segs_r.append(f"[{sp['rose']}]"
                              f"{escape(why.replace('offline ', ''))}[/{sp['rose']}]")

        # LIVE SWITCH ALERT (2026-09-11): "GPU asr · loading… 47s" while a
        # device swap loads — amber while running.
        from .engine import alert_line
        alert = alert_line()
        if alert:
            segs_r.append(f"[{sp['amber']}]⧗ {escape(alert)}[/{sp['amber']}]")
        # host resources (kit field order: vram cpu ram; quiet when
        # healthy, amber near, rose hot); hidden below 100 cols so the
        # brand and pill always win.
        if app.size.width >= 100:
            # L0.2: /stats.gpu carries {vram_used_gb, vram_total_gb,
            # util_pct} — the engine's own reading is the single source.
            util = STORE.get("gpu_util")
            mu = STORE.get("vram_used_gb")
            mt = STORE.get("vram_total_gb")
            if util is not None and mt and mu is not None and (os.environ.get("TUI4_FROZEN") == "1" or STORE.gpu_age() <= 6):
                fill = 100 * (mu or 0) / max(mt, 1)
                v_col = (sp['mint'] if fill < 70 else
                         sp['amber'] if fill < 88 else sp['rose'])
                # at_floor = the VRAM cliff (L5) — marked right in the chip
                floor = STORE.get("vram_at_floor")
                cliff = f" [{sp['rose']}]⚠[/{sp['rose']}]" if floor else ""
                segs_r.append(f"[{sp['muted']}]vram "
                              f"[/{sp['muted']}][{v_col}]"
                              f"{(mu or 0):.1f}/{mt:.0f} G{cliff}"
                              f"[/{v_col}]")
            elif live:
                segs_r.append(f"[{sp['faint']}]vram —[/{sp['faint']}]")
            cpu = getattr(app, "_last_cpu_pct", None)
            if cpu is not None:
                c_col = (sp['mint'] if cpu < 60 else
                         sp['amber'] if cpu < 85 else sp['rose'])
                segs_r.append(f"[{sp['muted']}]cpu "
                              f"[/{sp['muted']}][{c_col}]"
                              f"{cpu}%[/{c_col}]")
            ram = getattr(app, "_last_ram_pct", None)
            if ram is not None:
                r_col = (sp['mint'] if ram < 70 else
                         sp['amber'] if ram < 88 else sp['rose'])
                segs_r.append(f"[{sp['muted']}]ram "
                              f"[/{sp['muted']}][{r_col}]"
                              f"{ram}%[/{r_col}]")
        # kit: `up` is faint, the clock bold text — right-aligned tail.
        uptime = (STORE.get("stats") or {}).get("uptime_s")
        if not live or STORE.sample_age("stats") > 6:
            uptime = None
        segs_r.append(f"[{sp['faint']}]up {fmt_uptime(uptime)}[/{sp['faint']}]")
        segs_r.append(f"[b {sp['text']}]{self._clock()}[/]")
        divider = f"[{sp['panel']}] │ [/]" if app.size.width >= 120 else "  "
        # Fit complete readings even when the acknowledgement grows.
        left_len = text.cell_len if isinstance(text, Text) else Text.from_markup(text).cell_len
        available = app.size.width - 4 - left_len
        while segs_r and Text.from_markup(divider.join(segs_r)).cell_len > available:
            index = next((i for term in ("ram ", "cpu ", "vram ", "up ")
                          for i, part in enumerate(segs_r) if term in part), len(segs_r)-1)
            segs_r.pop(index)
        right.update(divider.join(segs_r))


class TabStrip(Vertical):
    """Adaptive page tabs with matching hit areas and a two-tone underline."""

    LABELS = (("dash", "dash"), ("chat", "chat"), ("workers", "workers"),
              ("miclab", "mic lab"), ("settings", "settings"),
              ("doctor", "doctor"), ("memory", "memory"), ("stt", "live stt"))

    def compose(self) -> ComposeResult:
        yield Label("", id="ts-tabs")
        yield Label("", id="ts-under")

    def on_mount(self) -> None:
        self.render_from(self.app)

    def _doctor_badge(self, app) -> str:
        """The kit's `doctor ▲` badge — the tab shouts when the doctor
        has something to say."""
        try:
            doc = app.query_one("#page-doctor")
            rows = getattr(doc, "_rows", None) or []
            if any(r.get("level") in ("warn", "fail") for r in rows):
                return " ▲"
        except Exception:
            pass
        return ""

    @staticmethod
    def _active(app) -> str | None:
        """Which page is displayed — read from the display flags, the one
        truth the page switcher writes (never a parallel state copy)."""
        try:
            home = app.screen_stack[0]
            for pg in app.PAGES:
                if home.query_one(f"#page-{pg}").display:
                    return pg
        except Exception:
            pass
        return None

    def render_from(self, app) -> None:
        from rich.text import Text
        tabs = self.query_one("#ts-tabs", Label)
        under = self.query_one("#ts-under", Label)
        active = self._active(app)
        palette = theme.shell_pal(app)
        width = app.size.width or self.size.width or 1
        badge = self._doctor_badge(app)
        hover = getattr(self, "_hover_page", None)
        key = (width, active, app.theme, badge, hover)
        if getattr(self, "_tab_key", None) == key:
            return
        self._tab_key = key
        # Use the full row without clipping the last tab. Recalculate hit
        # targets and the underline from the same cell widths as the text.
        long = ("Dashboard", "Chat", "Workers", "Mic lab", "Settings",
                "Doctor", "Memory", "Live STT")
        short = ("Dash", "Chat", "Work", "Mic", "Set", "Doc", "Mem", "STT")
        for names in (long, short, ("",)*8):
            parts = [f"F{i}" + (f" {name}" if name else "") +
                     (badge if i == 6 and name else "")
                     for i, name in enumerate(names, 1)]
            space = width - sum(map(cell_len, parts))
            if space >= 9:
                break
        gap = max(0, min(6, space//9))
        inset = max(0, (space - 7*gap)//2)
        labels = Text(" "*inset, no_wrap=True, overflow="crop")
        hits = {}
        for (pid, _), name in zip(self.LABELS, parts):
            start = labels.cell_len
            if pid == hover and pid != active:
                fill = theme.blend(palette["cyan"], palette["surface"], .13)
                labels.append(name, style=f"bold {palette['cyan']} on {fill}")
            elif pid == active:
                shortcut, _, title = name.partition(" ")
                labels.append(shortcut, style="bold " + palette["bg"] + " on " + palette["cyan"])
                if title:
                    labels.append(" " + title, style="bold " + palette["text"])
            else:
                shortcut, _, title = name.partition(" ")
                labels.append(shortcut, style=palette["muted"])
                if title:
                    labels.append(" " + title, style=palette["text"])
            hits[pid] = (start, labels.cell_len)
            labels.append(" "*gap)
        self._tab_hits = hits
        tabs.update(labels)
        start, end = hits.get(active, (0, 0))
        # One index mark for each destination, under the matching key.
        rail = Text(no_wrap=True, overflow="crop")
        rail_color = palette["line"] if palette["signature"] == "pitch-black" else palette["panel"]
        for pid, (lo, hi) in hits.items():
            rail.append("─" * (lo-rail.cell_len), style=rail_color)
            if pid == hover and lo != start:
                rail.append("─"*(hi-lo), style=palette["cyan"])
                continue
            if lo != start:
                rail.append("┴", style=palette["faint"])
                continue
            for i in range(hi-lo):
                color = theme.blend(palette["brand"], palette["cyan"], i/max(1,end-start-1))
                rail.append("╺" if not i else "╸" if i == hi-lo-1 else "━", style=color)
        rail.append("─"*max(0, width-rail.cell_len), style=rail_color)
        under.update(rail)

    def _at(self, event):
        # Both rows are interactive, including the index rail.
        x = event.screen_x - self.content_region.x
        return next((page for page, (lo, hi) in getattr(self, "_tab_hits", {}).items()
                     if lo <= x < hi), None)

    def _highlight(self, page):
        if page != getattr(self, "_hover_page", None):
            self._hover_page = page
            self.render_from(self.app)

    def on_mouse_move(self, event):
        self._highlight(self._at(event))

    def on_leave(self):
        self._highlight(None)

    def on_click(self, event):
        page = self._at(event)
        if event.button == 1 and page:
            event.stop()
            if self._active(self.app) != page:
                self.app.action_page(page)


class ContextBar(Horizontal):
    """HintBar (design kit, 2026-10-19): key-chip hints for the current
    page on the left, the global key block right-aligned. Replaces the
    wordy one-line sentence + the duplicated session-stat tail — session
    stats live on the Dash tiles only.
    """

    HINTS = {
        "dash": (("m", "mic"), ("v", "spectrum"), ("F10", "voice view"),
                 ("ctrl+s", "orb"), ("ctrl+g", "motion")),
        "chat": (("enter", "send"), ("e", "events"), ("y", "copy reply"),
                 ("↑↓", "scroll")),
        "workers": (("↑↓", "select"), ("enter", "start/stop"),
                    ("l", "follow log"), ("p", "place"), ("/", "filter"),
                    ("r", "refresh")),
        "miclab": (("r", "record"), ("t", "autotune"), ("i", "train"),
                   ("d", "diagnose")),
        # the kit's footer promises "←→ nudge" — it is a REAL key now:
        # settings.nudge() steps a number row in either direction (the
        # router's own cycle still walks forward for the palette).
        "settings": (("↑↓", "move"), ("←→", "nudge"), ("/", "filter"), ("d", "detail"),
                     ("p", "presets")),
        "doctor": (("↑↓", "check"), ("enter", "fix"), ("r", "re-run"),
                   ("w", "pause checks"), ("d", "detail"), ("x", "report")),
        "memory": (("/", "recall"), ("↑↓", "hub"), ("e", "raw bus"),
                   ("r", "refresh"), ("h", "history")),
        # the history sub-view has a session cursor, so the kit's
        # "enter open" is real here — the variant is swapped by the page.
        "memory-history": (("↑↓", "session"), ("enter", "open"),
                           ("ctrl+f", "search"), ("y", "copy"),
                           ("x", "export"), ("h", "memory")),
        "stt": (("p", "pause view"), ("c", "clear"), ("y", "copy"),
                ("b", "bench"), ("f", "finals only"), ("x", "export")),
    }
    # the kit's three global chips (F1–F8 · ctrl+p · ?)
    GLOBAL = (("F9", "activity"), ("F11", "power"), ("ctrl+p", "commands"),
              ("?", "help"))

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._page = "dash"

    def compose(self) -> ComposeResult:
        yield Label("", id="cb-keys")
        yield Label("", id="cb-global")

    _hover_key = None
    _directions = {"↑↓": ("up", "down"), "←→": ("left", "right")}

    def on_mount(self) -> None:
        self._paint_bar()

    def on_resize(self):
        if self.is_mounted:
            self._paint_bar()

    def _hints(self):
        app = self.app
        focus = getattr(app.focused, "id", "")
        hints = self.HINTS.get(self._page, self.HINTS["dash"])
        if ((focus == "speak-input" and self._page == "dash")
                or (focus == "chat-input" and self._page == "chat")):
            return (("enter", "send"), ("esc", "keep draft"), ("ctrl+p", "commands"))
        if focus == "set-filter" and self._page == "settings":
            return (("enter", "view matches"), ("esc", "close filter"))
        if self._page == "doctor":
            page = app.screen_stack[0].query_one(DoctorPage)
            label = "pause" if page._watch else "resume"
            return tuple((key, label if key == "w" else desc) for key, desc in hints)
        if self._page == "workers":
            page = app.screen_stack[0].query_one(WorkersPage)
            if page._filter_open:
                return (("enter", "keep filter"), ("esc", "clear"), ("↑↓", "select"))
            label = "pause log" if page._follow else "resume log"
            return tuple((key, label if key == "l" else desc) for key, desc in hints)
        if self._page == "stt":
            page = app.screen_stack[0].query_one(SttPage)
            labels = {}
            if page._st.paused:
                labels["p"] = "resume"
            if page._bench:
                labels["b"] = "shared"
            if page._finals_only:
                labels["f"] = "live view"
            return tuple((key, labels.get(key, label)) for key, label in hints)
        if self._page == "memory":
            if focus == "recall":
                return (("enter", "search memory"), ("esc", "cancel"))
            if app.screen_stack[0].query_one("#page-memory").has_class("recalling"):
                return (("↑↓", "match"), ("enter", "details"), ("/", "search"), ("esc", "clear"), ("r", "refresh"))
        if self._page == "dash":
            if app.has_class("voice-view"):
                hints = (("F10", "dashboard"), ("v", "spectrum"), ("ctrl+s", "orb"),
                         ("ctrl+g", "motion"), ("m", "mic"))
            elif app.has_class("compact"):
                hints = (("m", "mic"), ("v", "spectrum"), ("F10", "voice"),
                         ("F9", "activity"), ("F11", "power"), ("?", "help"))
            elif app.has_class("small-hints"):
                hints = hints[:4]
            labels = {}
            if app.motion_paused:
                labels["ctrl+g"] = "resume"
            if app._mic_muted:
                labels["m"] = "unmute"
            if getattr(app.screen_stack[0].query_one(DashPage), "_viz", False):
                labels["v"] = "hide spectrum"
            hints = tuple((key, labels.get(key, label)) for key, label in hints)
        elif self._page == "settings":
            hints = hints[:2] + (("enter", "apply"),) + hints[2:]
        return hints

    def _paint_bar(self):
        """Paint and hit-test the same strings, fitting only whole controls."""
        if not self.is_mounted:
            return
        p = theme.shell_pal(self.app)
        hints = self._hints()
        width = self.content_size.width or self.app.size.width-2
        keys = self.GLOBAL[1:] if self.app.has_class("small-hints") else self.GLOBAL
        if self.app.has_class("compact"):
            keys = ()
        hints = tuple(pair for pair in hints if pair not in keys)
        self._hit_ranges = {}
        def line(name, items, limit):
            text = Text(no_wrap=True, overflow="crop")
            hits = self._hit_ranges[name] = []
            gap = 3 if width >= 120 else 2 if width >= 76 else 1
            for key, desc in items:
                start = text.cell_len + (gap if text else 0)
                if start + cell_len(key+desc)+3 > limit:
                    continue
                if text:
                    text.append(" "*gap)
                hover = self._hover_key == key
                accent = p["cyan"] if hover else p["brand"]
                fill = theme.blend(accent, p["surface"], .25 if hover else .14)
                text.append(" "+key+" ", style="bold "+accent+" on "+fill)
                text.append(" "+desc, style="bold "+p["text"] if hover else p["muted"])
                hits.append((start, text.cell_len, key))
            self.query_one("#"+name, Label).update(text)
            return text.cell_len
        used = line("cb-global", keys, width)
        line("cb-keys", hints, width-used-(2 if used else 0))

    def _at(self, event):
        for name, ranges in getattr(self, "_hit_ranges", {}).items():
            region = self.query_one("#"+name).content_region
            if not region.contains(event.screen_x, event.screen_y):
                continue
            x = event.screen_x-region.x
            for lo, hi, key in ranges:
                if lo <= x < hi:
                    return key, x-lo
        return None, 0

    def _highlight(self, key):
        if self._hover_key != key:
            self._hover_key = key
            self._paint_bar()

    def on_mouse_move(self, event):
        self._highlight(self._at(event)[0])

    def on_leave(self):
        self._highlight(None)

    async def on_click(self, event):
        key, offset = self._at(event)
        if not key or event.button != 1 or self.app.screen is not self.screen:
            return
        event.stop()
        page = self._current_page_widget()
        if not page.display:
            return
        focus = self.app.focused
        if isinstance(focus, Input) and focus.id in ("speak-input", "chat-input", "set-filter", "recall"):
            if key == "enter":
                await focus.action_submit()
                return
            if key == "esc":
                if focus.id == "recall":
                    page.action_mem_esc()
                    return
                if focus.id == "set-filter":
                    focus.value = ""
                page.focus()
                return
        if key in self._directions:
            key = self._directions[key][int(offset > 1)]
        key = {"/": "slash", "?": "question_mark", "esc": "escape"}.get(key, key.lower())
        # Use the actual command registered for this page, even if a
        # printable shortcut would otherwise be typed into a text field.
        for target in (page, self.app):
            for binding in target.BINDINGS:
                keys, action = ((binding.key, binding.action) if isinstance(binding, Binding)
                                else binding[:2])
                if key in keys.split(","):
                    await self.app.run_action(action, target)
                    if self.is_mounted:
                        self._paint_bar()
                    return

    def _current_page_widget(self):
        name = "memory" if self._page == "memory-history" else self._page
        return self.screen.query_one("#page-"+name)

    def show_page(self, page: str) -> None:
        self._page = page
        self._hover_key = None
        self._paint_bar()


class HelpOverlay(ModalScreen):
    """Scrollable, contextual keyboard reference."""

    BINDINGS = [("escape,question_mark,ctrl+h", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        with card("✦  Keyboard shortcuts", "↑ ↓ scroll", id="help-card"):
            with VerticalScroll(id="help-scroll"):
                yield KeyMap()
            yield Static("Esc  Close", id="help-close")

    def on_click(self, event):
        if event.button == 1 and (event.widget is self or event.widget.id == "help-close"):
            event.stop()
            self.dismiss()

    CSS = """
    HelpOverlay { align: center middle; background: $background 75%; }
    #help-card {
        width: 94%; max-width: 118; height: 92%; max-height: 40;
        padding: 0 1; background: $surface;
        border: round $primary 70%; border-title-color: $primary;
    }
    #help-scroll { height: 1fr; padding: 1; scrollbar-size: 1 1; }
    #help-close { width: 100%; height: 1; text-align: center; background: $panel; color: $primary; }
    #help-close:hover { background: $primary 30%; color: $text; }
    """


class StarlightApp(App):
    TITLE = "Starlight"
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
        Binding("f9", "activity_console", "Activity", show=False),
        Binding("ctrl+p", "palette", "Commands", show=False),
        Binding("ctrl+alt+p", "persona", "Persona",
                show=False, priority=True),
        # "?" is typed into a focused Input (Textual strips app bindings
        # for keys a widget consumes) and a page may bind its own "?"
        # (the mic lab key map) — so "?" stays a normal binding and
        # ctrl+h is the always-available help key.
        Binding("question_mark", "help", "Help", show=False),
        Binding("ctrl+h", "help", "Help", show=False, priority=True),
        Binding("escape", "page('dash')", "Dashboard", show=False),
        Binding("ctrl+q", "quit", "Quit", show=False),
        Binding("ctrl+s", "shader", "Change orb", show=False),
        Binding("ctrl+g", "motion", "Pause animation", show=False),
        Binding("f10", "voice_view", "Voice view", show=False),
        Binding("f11", "power", "Power & wake lock", show=False),
        Binding("ctrl+t", "theme", "Theme", show=False),
        Binding("n", "notifications", "Notifications", show=False),
        # the kit's boot checklist (round 3) — page bindings win on a page
        # that binds the same letter (F8's b swaps gpu/cpu), so the
        # palette entry is the always-available door
        Binding("b", "boot", "Boot", show=False),
        # the kit's round-4 "z" — the quiet-hours screen
        Binding("z", "sleep", "Sleep", show=False),
        Binding("m", "mute_mic", "Mute mic", show=False),
        Binding("f12", "zen", "Zen", show=False),
        Binding("E", "debug_dump", "Debug", show=False),
    ]

    def action_debug_dump(self) -> None:
        """P2 escape hatch: dump the raw syslog ring into the chat log.

        Non-conversation events (ASRSwapRestart / SysmonAlert /
        ASRRecovered / ConfigChanged) are humanised into the F2 Events
        card, never the transcript, so the measured detail needs a home.
        shift+E writes the last DEBUG_TAIL ring entries verbatim; the
        transcript stays signal-only without hiding anything. Shift-bound
        (kit legend `raw: shift+e`) so a bare `e` stays free for the
        page's events-card toggle; a focused Input still consumes
        printable keys before bindings see them.
        """
        from .pages.chat import DEBUG_TAIL, SYS_NOISE
        from rich.text import Text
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
        log.write(Text(f"── raw syslog tail ({len(rows)} of ring) ──",
                       style="dim"))
        for ev in rows[-DEBUG_TAIL:]:
            data = " ".join(f"{k}={v}" for k, v in (ev.get("data") or {}).items())
            # Text, not a markup string: a "[..." sequence in the payload must
            # survive verbatim in a dump advertised as RAW, and must never
            # raise MarkupError out of a key binding.
            log.write(Text(f"{ev.get('event', '?')} {data[:100]}", style="dim"))

    def action_zen(self) -> None:
        """F12: hide every bar (masthead, tabs, context strip) — pure
        content. The flash ack rides the topbar's speak chip, so turning
        zen OFF is confirmed the moment the bars return."""
        on = not self.has_class("zen")
        self.set_class(on, "zen")
        self.flash(f"zen · {'on' if on else 'off'}")

    def _paint_banners(self) -> None:
        """The banner row under the tabs: degraded / offline / recovered.

        The store is the only source — a banner never invents a fault.
        """
        try:
            banner = self.query_one("#banners", BannerStack)
        except Exception:
            return
        items: list[tuple[str, str, str, str]] = []
        try:
            triad = getattr(self, "_last_triad", {}) or {}
        except Exception:
            triad = {}
        from .power import live_power
        power = live_power()
        components = power.get("components") or {}
        for key, label in (("core", "voice loop"), ("asr", "ASR"),
                           ("tts", "TTS"), ("llm", "LLM")):
            if key != "core" and power.get("transitioning"):
                continue
            if key in ("asr", "tts") and components.get("stt" if key == "asr" else key) is False:
                continue
            state = triad.get(key)
            if state is False:
                items.append(("down", f"{label} is down",
                              "F6 for diagnostics", "F6"))
            elif state is None and key in triad and STORE.has("stats") and time.time() - self._t0 > 8:
                items.append(("warn", f"{label} is unknown",
                              "no verdict from the last poll", "F6"))
        try:
            why = STORE.why
        except Exception:
            why = ""
        if why and not any(i[0] == "down" for i in items):
            items.insert(0, ("down", "engine offline", str(why), "F6"))
        banner.set_items(items)

    def action_theme(self) -> None:
        """ctrl+t — the theme picker (kit round 4): preview, apply, revert."""
        from .themes import ThemeScreen
        self.push_screen(ThemeScreen(self.theme))

    def _refresh_art(self):
        for screen in self.screen_stack:
            for orb in screen.query(StateOrb):
                orb.refresh()
        self.screen_stack[0].query_one(DashPage).style_voice()

    def action_shader(self) -> None:
        modes = lightfield.MODES
        self.voice_shader = modes[(modes.index(self.voice_shader) + 1) % len(modes)]
        self._refresh_art()
        self.flash(f"  ·  {lightfield.NAMES[self.voice_shader]}")

    def action_motion(self) -> None:
        self.motion_paused = not self.motion_paused
        self._refresh_art()
        self.screen_stack[0].query_one(ContextBar)._paint_bar()
        self.flash("  ·  motion paused" if self.motion_paused else "  ·  motion on")

    def action_voice_view(self) -> None:
        """Make room for the live voice and captions without leaving F1."""
        if len(self.screen_stack) != 1:
            return
        enable = not self.has_class("voice-view")
        if not self.query_one(DashPage).display:
            self.action_page("dash")
        self._set_voice_view(enable)
        self.call_after_refresh(self.query_one(DashPage)._poll)

    def _set_voice_view(self, enable: bool) -> None:
        # The window can be resized while the regular dashboard is hidden.
        # Reconcile its layout before exposing it again, even between ticks.
        self._set_size_mode()
        self.set_class(enable, "voice-view")
        home = self.screen_stack[0]
        home.query_one(ContextBar)._paint_bar()
        home.query_one(TopBar).render_from(self)

    def __init__(self, no_login: bool = False, page: str = "dash",
                 force_setup: bool = False) -> None:
        super().__init__()
        self.voice_shader = lightfield.MODES[0]
        self.motion_paused = False
        self._no_login = no_login
        self._page = page
        self._page_switched = False
        # --setup: open the first-run wizard even though the marker says
        # it was done (and even in --no-login dev runs)
        self._force_setup = force_setup
        self._t0 = time.time()
        self._last_offline_why: str = ""  # "offline (2.0s /health)" diag
        self._speak_msg: str = ""  # transient acks surfacing in the topbar
        self._muted: bool = False   # outbound TTS silenced (F5 /mute)
        self._unit_pending = False  # one F3/F6 service operation across all pages
        self._notices: list = []    # toast history (the notification drawer)
        self._read_notices: set = set()      # notice signatures already viewed
        self._dismissed_diagnostics: set = set()  # cleared engine incidents
        self._mic_muted: bool = False   # explicit user mute, legacy lease fallback
        self._mic_user_mode = False
        self._mic_push_active = self._mic_lease_error = False
        self._mic_observe_after = 0.0
        self._mic_panel_pending = False
        self._panel_mic_lock = threading.Lock()
        self._mic_panel = ""
        self._tts_ts = 0.0
        self._tts_state = False
        # L0: one poller gateway + exit flag (thread-safe Event)
        self._wake = threading.Event()
        self._exiting = False

    # ── L0 back-compat: legacy attrs now PROJECT the store ──────────
    # smoke_test, dash.py and the help overlay still read
    # app._last_health / _last_stats / _last_latency_ms. Rather than
    # rewrite every consumer (and risk a second source of truth), these
    # are read-only projections of STORE — the one writer stays the loop.
    @property
    def _last_health(self) -> bool | None:
        m = STORE.metric("core_up")
        return None if m.t == 0.0 else m.value

    @property
    def _last_stats(self) -> dict | None:
        return STORE.get("stats")

    @property
    def _last_latency_ms(self) -> int | None:
        return STORE.get("api_ms")

    def _validate_theme(self, theme_name: str) -> str:
        return super()._validate_theme(cockpit_themes.canonical(theme_name))

    def _watch_theme(self, theme_name: str) -> None:
        """Apply the theme — and re-commit the pages that BAKE colours.

        A theme change repaints every widget, but a page that bakes its
        colours into a Rich Text keeps the OLD hex: the checks table's
        cells were still in the night palette on the dawn theme (near
        white text on a white card — invisible). The pages re-commit
        their data on the new theme.
        """
        for name in cockpit_themes.MARKS:
            self.set_class(theme_name == name, "skin-" + name, update=False)
        super()._watch_theme(theme_name)
        if self.is_running and self.screen_stack:
            self._repaint_themed()

    def _repaint_themed(self) -> None:
        """Let the shell and every page re-commit on the current theme."""
        from .kitwidgets import themed_pages
        # The picker is modal. The shell is still on the home screen.
        home = self.screen_stack[0]
        for strip in (TopBar, TabStrip, MissionStrip):
            for widget in home.query(strip):
                widget.render_from(self)
        for bar in home.query(ContextBar):
            bar._paint_bar()
        for orb in home.query(StateOrb):
            orb.refresh()
        for page in themed_pages(self):
            hook = getattr(page, "refresh_theme", None)
            if callable(hook):
                with contextlib.suppress(Exception):
                    hook()

    def _handle_exception(self, error: Exception) -> None:
        """Ignore the noise that arrives while the app is CLOSING.

        Textual mounts a widget's children one at a time, and a row that
        is REPLACED can have its children pruned before its own `Mount`
        event is dispatched — the Select's mount handler then reaches
        for an overlay that is no longer there → `NoMatches`. It fired
        once every few runs. The exception became the APP's exception,
        and the test harness re-raised it at the app's exit: the gate
        failed at the wrong line, for the wrong reason, in a file that
        had nothing to do with it. During shutdown the app is going away
        anyway — the error is noise, not a verdict.
        """
        if self._closing:
            self.log.warning(f"ignored while closing: {error!r}")
            return
        super()._handle_exception(error)

    def compose(self) -> ComposeResult:
        yield TopBar()
        yield TabStrip()
        yield MissionStrip(id="mission-strip")
        yield BannerStack(id="banners")
        with Horizontal(id="pages"):
            # Legacy backdrop remains available to the shell preview.
            yield fx.NebulaShader(fps=2.0, id="page-fx")
            yield DashPage(id="page-dash")
            yield ChatPage(id="page-chat")
            yield WorkersPage(id="page-workers")
            yield MicLabPage(id="page-miclab")
            yield SettingsKitPage(id="page-settings")
            yield DoctorPage(id="page-doctor")
            yield MemoryPage(id="page-memory")
            yield SttPage(id="page-stt")
        yield ContextBar(id="context-bar")

    def on_mount(self) -> None:
        for preset in theme.ALL_THEMES:
            self.register_theme(preset)
        self.theme = cockpit_themes.preferred()
        from . import cadence
        try:
            cadence.restore()
        except (OSError, ValueError):
            cadence.MS = cadence.DEFAULT_MS
            self.call_after_refresh(self.flash, "Could not read saved refresh interval; using 500 ms.")
        self.call_after_refresh(cadence.reschedule_pages, self)
        for pid in ("page-chat", "page-workers", "page-miclab",
                    "page-settings", "page-doctor", "page-memory",
                    "page-stt"):
            self.query_one(f"#{pid}").display = False
        # Scope the effect to the voice canvas, away from text and controls.
        self.query_one("#page-fx").display = False
        PERSONA.load_saved()
        PERSONA.subscribe(self._on_persona)
        if not self._no_login:
            self.push_screen(fx.IntroScreen())
        elif self._force_setup:
            self.call_after_refresh(self.maybe_first_run_setup)
        # defer: pages aren't mounted yet inside on_mount — show/hide now
        # silently no-ops layout (dash rendered nothing, #1 pty-test find)
        self.call_after_refresh(self._boot_page)
        self._set_size_mode()
        # P15: TUI4_FROZEN=1 (snapshot gate) skips every repeating timer —
        # clock, health poll, name shimmer — so golden SVGs are stable.
        # The _freeze walk in test_snapshots.py is the second line of
        # defense (pages' own timers) and the only one needed for pages.
        if os.environ.get("TUI4_FROZEN") == "1":
            # the header's cpu/ram come from the host sampler — in the
            # frozen frame they are PINNED (the kit's demo numbers), or
            # the golden would change with the machine's load
            self._last_cpu_pct = 36
            self._last_ram_pct = 95
            return
        # L0: ONE poller (daemon thread) + ONE UI tick. The tick
        # only publishes cached store state to subscribers — it does
        # no HTTP itself. Daemon (not @work) so app shutdown can
        # never deadlock waiting on the loop.
        threading.Thread(
            target=self._poll_loop, name="l0-poller",
            daemon=True).start()
        self.set_interval(1.0, self._tick)
        # Loop-lag monitor (one per process): a blocked TUI loop cannot
        # answer ASR ping frames and the session dies with 1011 while the
        # server was healthy. Doctor F6 surfaces the snapshot; stalls >=5 s
        # dump all thread stacks to ~/.local/state/starlight/tui_loop_lag.log.
        try:
            from .lag import MONITOR
            MONITOR.start()
        except Exception:
            pass

    def on_resize(self, _event=None) -> None:
        # The screen can still report its old size until the next layout.
        # Use the driver's event now and let the regular tick reconcile.
        self._set_size_mode(getattr(_event, "size", None))

    def _set_size_mode(self, measured_size=None) -> None:
        """Apply coarse layout bands; TCSS owns the actual presentation.

        L0 ROOT FIX: this method used to register the 5s health poll.
        on_resize calls it, so EVERY terminal resize added another
        interval — a long session grew an unbounded pile of pollers all
        hitting the engine on their own clocks. That is the mechanical
        origin of the header-versus-page disagreement family. Timers are
        now owned by on_mount alone; resize only sets classes.
        """
        if measured_size is None:
            measured_size = self.size
            # The screen is the actual laid-out terminal canvas. The driver
            # can still hold its launch geometry during a tiled-window resize.
            with contextlib.suppress(Exception):
                canvas = self.screen.size
                if canvas.width > 0 and canvas.height > 0:
                    measured_size = canvas
        width, height = measured_size
        # Keep the conversation and controls visible in tiled windows.
        compact = width < 100 or height < 30
        before = self.classes
        self.set_class(width < 120, "small-hints")
        self.set_class(width < 146, "narrow-form")
        self.set_class(compact, "compact")
        self.set_class(width < 100, "slim")
        self.set_class(width < 67 or height < 22, "tiny")
        self.set_class(92 <= width < 120, "md")
        self.set_class(width >= 120, "wide")
        self.set_class(height < 37, "short")
        self.set_class(height >= 45 and width >= 100, "roomy")
        changed = before != self.classes
        # Textual restyles only the active screen. A resize behind a modal
        # otherwise leaves the dashboard in the previous layout indefinitely.
        if changed and len(self.screen_stack) > 1:
            self.update_styles(self.screen_stack[0])
            self.screen_stack[0].refresh(layout=True)
        with contextlib.suppress(Exception):
            if changed or measured_size != getattr(self, "_header_size", None):
                self._header_size = measured_size
                self.screen_stack[0].query_one(TopBar).render_from(self)
                self.screen_stack[0].query_one(ContextBar)._paint_bar()
                self.screen_stack[0].query_one(TabStrip).render_from(self)
                self.screen_stack[0].query_one(MissionStrip).render_from(self)
            self.screen_stack[0].query_one(ChatPage).sync_shell_layout()

    def _restore_workspace_layout(self):
        self._set_size_mode()
        with contextlib.suppress(Exception):
            self.update_styles(self.screen_stack[0])
            self.screen_stack[0].refresh(layout=True)
        if len(self.screen_stack)==1:
            self._tick()

    def _poll_loop(self) -> None:
        """L0.1: THE poller. One thread, one cadence, every endpoint.

        Replaces six independent page timers (app 5s, dash 0.5s, miclab
        0.25s, stt 0.2s, settings 0.4s, workers 4s). STORE gates each
        endpoint to its own floor, so /stats lands ~1x/s instead of the
        ~6x/s the page timers produced, while the UI still repaints at
        the cadence the user chose.

        Runs until the app exits. The store's refresh() is blocking HTTP;
        this is a daemon thread, so the UI loop never waits on it and the
        process can always exit (a @work thread worker would deadlock
        shutdown: run_test awaits worker completion, but the loop only
        observes is_running, which clears after workers settle).
        """
        while not self._exiting and self.is_running:
            try:
                STORE.refresh()
            except Exception as e:  # never let the poller die
                self.log(f"poll loop error: {e}")
            # host cpu/ram: /proc reads belong on this worker thread, never
            # the UI loop — this is the ONLY caller (the old 5s health
            # timer was deleted in L0 and took the sample call with it,
            # so the topbar cpu/ram chips and F1 HARDWARE row never
            # rendered anything).
            self._sample_host()
            # cadence.MS is the only knob — the setting row cycles it and
            # cadence.reschedule_pages() pokes the loop through _wake.
            # Interleave only the existing mic meter. Keep the health,
            # stats and activity cadence unchanged, even in voice view.
            deadline = time.monotonic() + max(cadence.MS, 120) / 1000.
            while (left := deadline - time.monotonic()) > 0 and not self._exiting:
                live = STORE.meter_active()
                if self._wake.wait(min(.125, left) if live else left):
                    break
                if live:
                    with contextlib.suppress(Exception):
                        STORE.poll_voice_meter()
            self._wake.clear()

    def _store_tick(self) -> None:
        """UI thread, on cadence: publish store state to subscribers.

        Non-blocking. Pages that used to own a poll timer now subscribe
        here via store.subscribe() and repaint from cached values.
        """
        store_notify()
        self._tick()

    @work(thread=True, exclusive=True)
    def _health_poll(self) -> None:
        """Back-compat shim: one full store pass. Retained because
        smoke_test/goldens invoke it by name; the loop is the real path."""
        STORE.refresh(force=True)

    def _sample_host(self) -> None:
        """Host CPU/RAM from /proc (thread-worker only — never the UI
        loop). L0.2: GPU/VRAM now come from /stats.gpu via STORE — the
        nvidia-smi subprocess that used to run here every 5s is gone."""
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
        except (OSError, ValueError, KeyError):
            pass  # no /proc/meminfo here — RAM stays unmeasured

    def _tts_alive(self) -> bool:
        """Speaking verdict off the store (no HTTP here)."""
        stats = STORE.get("stats") or {}
        return bool((STORE.age("tts_playing") < 4 and STORE.get("tts_playing")) or
                    stats.get("worker_speaking") or (stats.get("barge_in") or {}).get("is_playing"))

    def _refresh_context(self):
        if self.screen_stack:
            self.screen_stack[0].query_one(ContextBar)._paint_bar()

    def on_descendant_focus(self, event):
        if getattr(event.widget, "id", "") in ("speak-input", "chat-input", "set-filter", "recall"):
            self._refresh_context()

    def on_descendant_blur(self, event):
        if getattr(event.widget, "id", "") in ("speak-input", "chat-input", "set-filter", "recall"):
            self._refresh_context()

    def flash(self, msg: str) -> None:
        """Update immediately. A repeat should extend the acknowledgement."""
        def show(value):
            self._speak_msg = value
            if self.is_running and self.screen_stack:
                header = self.screen_stack[0].query(TopBar).first(TopBar)
                header.render_from(self)

        previous = getattr(self, "_flash_timer", None)
        if previous is not None:
            previous.stop()
        show(msg)
        self._flash_timer = self.set_timer(3.6, lambda: show(""))

    def notice(self, kind: str = "info", title: str = "", body: str = ""):
        """Record a notice for the notification drawer (kit r4)."""
        from .drawer import Notice
        self._notices.insert(0, Notice(kind, time.time(), title, body))
        del self._notices[40:]

    def set_outbound_muted(self, muted: bool, *, announce: bool = True) -> None:
        """One shared outbound TTS mute flag for every page (`/mute`)."""
        self._muted = bool(muted)
        with contextlib.suppress(Exception):
            home = self.screen_stack[0]
            dash = home.query_one("#page-dash", DashPage)
            inp = dash.query_one("#speak-input", Input)
            inp.placeholder = dash._speak_placeholder()
            dash._update_rail(STORE.get("stats"))
        if announce:
            self.flash("muted — outbound TTS silenced" if self._muted
                       else "voice on")

    def action_mute_mic(self) -> None:
        """`m` — mute the microphone (the kit's F1 dash key).

        Modern engines save an explicit user mute separately from temporary
        panel leases. Legacy engines still use the fenced transient lease.
        """
        if getattr(self, "_mic_push_active", False) or getattr(self, "_mic_panel_pending", False):
            self.flash("Microphone setting request is still pending.")
            return
        if not getattr(self, "_mic_panel", ""):
            live = STORE.current_capture(after=getattr(self, "_mic_observe_after", 0.0))
            if live and type(live.get("mic_user_muted")) is bool:
                self._mic_user_mode = True
                self._mic_muted = live["mic_user_muted"]
            elif live and live["mic_muted"] and live["mic_muted_owner"] != "tui4":
                self.flash("The ASR lab holds the mic." if live["mic_muted_owner"] == "tui4:stt"
                           else "Another panel holds the mic.")
                return
            elif live:
                self._mic_muted = live["mic_muted"]
        self._push_mic_mute(target=not self._mic_muted, notify=True)

    def _finish_mic_mute(self, muted: bool, confirmed: bool, notify: bool,
                         live: dict | None = None) -> None:
        self._mic_push_active = False
        # Keep the verified sample available to an immediate second keypress.
        # Without a readback, ignore cached polls predating this result.
        self._mic_observe_after = 0.0 if live is not None else time.monotonic()
        if getattr(self, "_exiting", False):
            return
        if live is not None:
            # A fresh observation takes precedence over an earlier receipt.
            owner = live["mic_muted_owner"]
            if type(live.get("mic_user_muted")) is bool:
                self._mic_user_mode = True
                self._mic_muted = live["mic_user_muted"]
            else:
                self._mic_muted = live["mic_muted"] and owner == "tui4"
            self._mic_lease_error = False
            if live["mic_muted"] and owner not in ("tui4","user"):
                message = "The ASR lab holds the mic." if owner == "tui4:stt" else "Another panel holds the mic."
            elif self._mic_muted:
                message = ("Microphone muted for voice input (saved)."
                           if getattr(self,"_mic_user_mode",False) else "Microphone muted for voice input.")
            elif (live.get("capture") or {}).get("running") is False:
                message = "Mic unmuted, but capture stopped. Check F6."
            elif live.get("voice_loop_enabled") is False:
                message = "Mic unmuted, but voice input is disabled in F5."
            elif (live.get("capture") or {}).get("running") is True:
                message = "Microphone unmuted. Capture is running."
            else:
                message = "Microphone unmuted. Capture status unavailable."
            if notify or not confirmed or self._mic_muted != muted:
                self.flash(message)
        elif confirmed:
            self._mic_muted = muted
            self._mic_lease_error = False
            if notify:
                self.flash("Microphone mute confirmed." if muted else "Microphone unmute confirmed.")
        else:
            self._mic_lease_error = True
            self.flash("Mic change unconfirmed. Voice service unavailable or no fresh status.")
        if getattr(self, "screen_stack", None):
            self._refresh_context()
            if live is not None:
                self.screen_stack[0].query_one(DashPage)._poll()

    def _push_mic_mute(self, *, target=None, notify=False) -> None:
        """Acquire, renew or release a lease; show only confirmed results."""
        if os.environ.get("TUI4_FROZEN") == "1":
            if notify:
                self.flash("Frozen UI: microphone command was not sent.")
            return
        if getattr(self, "_mic_panel", "") == "stt":
            if notify:
                self.flash("Live transcription currently controls the microphone.")
            return
        if getattr(self, "_mic_push_active", False):
            return
        muted = bool(self._mic_muted) if target is None else bool(target)
        if not hasattr(self, "_panel_mic_lock"):
            self._panel_mic_lock = threading.Lock()
        self._mic_push_active = True
        if notify:
            self.flash("Requesting microphone mute…" if muted else "Requesting microphone unmute…")
        def _push():
            confirmed, live = False, None
            with self._panel_mic_lock:
                if getattr(self, "_exiting", False):
                    return
                try:
                    payload = ({"mic_user_muted":muted} if getattr(self,"_mic_user_mode",False)
                               else {"mic_muted":muted,"owner":"tui4"})
                    confirmed = bool(_post("/config", payload))
                except (OSError, RuntimeError, ValueError):
                    pass
                # One independent GET after a press or lost acknowledgement.
                # Successful periodic renewals need no additional polling.
                if notify or not confirmed:
                    with contextlib.suppress(OSError, RuntimeError, ValueError):
                        live = STORE.refresh_capture()
            try:
                self.call_from_thread(self._finish_mic_mute, muted, confirmed, notify, live)
            except RuntimeError:
                pass  # the UI closed while the single request was in flight
        try:
            threading.Thread(target=_push, daemon=True).start()
        except RuntimeError:
            self._finish_mic_mute(muted, False, notify)

    def action_sleep(self) -> None:
        """`z` — the quiet-hours screen (the kit's round-4 surface)."""
        from .sleep import SleepScreen
        self.push_screen(SleepScreen())

    def action_boot(self) -> None:
        """`b` — the kit's boot checklist, rebuilt from live measurements."""
        from .boot import BootScreen
        if isinstance(self.screen, BootScreen):
            return
        self.push_screen(BootScreen())

    def action_setup(self) -> None:
        """The first-run setup wizard (kit r3-02) — open it, any time.

        The wizard is re-enterable from here, from F5 → "Setup wizard"
        and from the command palette. The Mic Lab's `s` key is NOT it:
        that key is the engine's take-length command.
        """
        from .pages.setup import SetupStep
        if isinstance(self.screen, SetupStep):
            return
        self.push_screen(SetupStep(0))

    def maybe_first_run_setup(self) -> None:
        """Open the wizard on the FIRST launch (and only then).

        The marker is a file under the TUI's own state directory
        (~/.local/state/starlight/tui/setup.json): delete it and the
        wizard asks again. Dev/snapshot runs (--no-login) never get it —
        a frozen golden must not grow a wizard.
        """
        if self._no_login and not self._force_setup:
            return
        if self._force_setup:
            self.action_setup()
            return
        try:
            from .pages.setup import setup_done
            if setup_done().get("completed"):
                return
        except Exception:
            return
        self.action_setup()

    def action_notifications(self) -> None:
        """`n` — the notification drawer."""
        from .drawer import DrawerScreen
        from .voice_diagnostics import cached_payload, notice_items
        notices = []
        for item in (list(self._notices)
                     + [n for n in notice_items(cached_payload())
                        if self._notice_sig(n)
                        not in self._dismissed_diagnostics]):
            if self._notice_sig(item) in self._read_notices:
                item = item._replace(read=True)
            notices.append(item)
        notices.sort(key=lambda item: item.at, reverse=True)
        notices = notices[:40]
        # Opening the drawer marks the shown items read for the NEXT open;
        # this frame still renders the unread dots the user came to see.
        self._read_notices = {self._notice_sig(n) for n in notices}
        self.push_screen(DrawerScreen(
            notices, on_clear=self._clear_notifications))

    @staticmethod
    def _notice_sig(item) -> tuple:
        """Stable identity for a Notice across regenerated diagnostics."""
        return (item.kind, item.at, item.title, item.body)

    def _clear_notifications(self) -> None:
        """Drawer `c`: make the clear durable across drawer openings."""
        self._notices.clear()
        self._read_notices.clear()
        from .voice_diagnostics import cached_payload, notice_items
        self._dismissed_diagnostics = {
            self._notice_sig(n) for n in notice_items(cached_payload())}

    def toast(self, kind: str = "info", title: str = "", body: str = "",
              timeout: float = 4.0) -> None:
        """The kit's toast (screens.py:68) — a bottom-right surface card.

        kind: ok | info | warn | error. The topbar chip stays the quiet
        channel; the toast is the visible one.
        """
        sev = {"ok": "information", "info": "information",
               "warn": "warning", "error": "error"}.get(kind, "information")
        self.notice(kind, title or body, body)
        try:
            self.notify(body or title, title=title if body else "",
                        severity=sev, timeout=timeout)
        except Exception:
            self.flash(body or title)

    PAGES = ("dash", "chat", "workers", "miclab", "settings",
             "doctor", "memory", "stt")

    def _tick(self) -> None:
        # Recover from a missed resize event (e.g. launch in a temporary
        # small tile, expand while the intro is the active screen).
        self._set_size_mode()
        self._tick_n = getattr(self, "_tick_n", 0) + 1
        # L0: publish cached store state to every subscribed page BEFORE
        # the shell repaints. This is the single UI-side tick — pages read
        # derived values from it instead of owning an HTTP poll timer.
        store_notify()
        # TopBar + TabStrip carry states/tabs; modal screens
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
            mission = self.query(MissionStrip)
            if mission:
                mission.first().render_from(self)
            self._paint_banners()
            with contextlib.suppress(Exception):
                self.query_one("#page-settings",SettingsKitPage).sync_local_model()
            self._sync_mic_lease()
            # Visible Doctor probes stay on the 5 s cadence; the page
            # throttles hidden sweeps independently of the live store.
            if (self._tick_n % 5) == 0:
                with contextlib.suppress(Exception):
                    doc = self.query_one("#page-doctor", DoctorPage)
                    doc.tick_refresh()
        except Exception as e:
            # debug escape hatch (_PT_DEBUG): the pty flake's cause
            # lands in the system temp dir (TMPDIR-aware), never
            # a hardcoded /tmp literal.
            with contextlib.suppress(OSError), \
                    open(f"{tempfile.gettempdir()}/"
                         f"tui4_tick_err.log", "a") as f:
                f.write(f"{time.strftime('%H:%M:%S')} "
                        f"{type(e).__name__}: {e}\n")
        # FOCUS HEAL (2026-09-11): a page-switch race can leave focus on a
        # HIDDEN widget (dash speak-input while settings shows) — ↑↓/Enter
        # then vanish into the invisible input and the new page "can't be
        # selected". Self-heal: hand focus back to the displayed page.
        with contextlib.suppress(Exception):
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

    # ── actions ─────────────────────────────────────────────────────
    def _sync_mic_lease(self) -> None:
        """Reconcile a lost reply, expired lease or changed owner before renewal."""
        if self._mic_panel or self._mic_panel_pending or self._mic_push_active:
            return
        live = STORE.current_capture(after=self._mic_observe_after)
        if live and type(live.get("mic_user_muted")) is bool:
            self._mic_user_mode = True
            if self._mic_lease_error or self._mic_muted != live["mic_user_muted"]:
                self._finish_mic_mute(self._mic_muted, False, False, live)
            return
        if not (self._mic_muted or self._mic_lease_error):
            return
        if live and (self._mic_lease_error or live["mic_muted_owner"] != "tui4"):
            self._finish_mic_mute(self._mic_muted, False, True, live)
            return
        # A command with unknown outcome needs a fresh observation first.
        if self._mic_muted and not self._mic_lease_error and self._tick_n % 5 == 0:
            self._push_mic_mute()

    def _panel_mic(self, name: str, bench: bool = False) -> None:
        # F8 alone borrows the microphone. The lease must be released by
        # the same owner that acquired it, not by the destination page.
        _holds = name == "stt" and bench
        self._mic_panel = name if _holds else ""
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        stop = getattr(self, "_mic_lease_stop", None)
        if stop is not None:
            stop.set()
        self._mic_lease_stop = None
        self._mic_lease_hb = None
        if not hasattr(self, "_panel_mic_lock"):
            self._panel_mic_lock = threading.Lock()
        generation = getattr(self, "_panel_mic_generation", 0) + 1
        self._panel_mic_generation = generation
        self._mic_panel_pending = not _holds
        ev = threading.Event()

        def _push():
            with self._panel_mic_lock:
                if generation != self._panel_mic_generation:
                    return
                # Transfer directly back to manual mute without opening a
                # brief listening window between release and re-acquisition.
                restore = (not _holds and self._mic_muted and not self._exiting
                           and not getattr(self, "_mic_user_mode", False)
                           and not getattr(self, "_mic_lease_error", False))
                payload = {"mic_muted": _holds or restore,
                           "owner": "tui4" if restore else "tui4:stt"}
                try:
                    _post("/config", payload)
                except (OSError, RuntimeError, ValueError):
                    live = None
                    with contextlib.suppress(OSError, RuntimeError, ValueError):
                        live = STORE.refresh_capture()
                    expected = payload["owner"] if payload["mic_muted"] else None
                    if live and live.get("mic_lease_owner", live.get("mic_muted_owner")) == expected:
                        return
                    ev.set()
                else:
                    return
                finally:
                    if generation == self._panel_mic_generation and not _holds:
                        self._mic_observe_after = time.monotonic()
                        self._mic_panel_pending = False
            if generation == self._panel_mic_generation:
                with contextlib.suppress(RuntimeError):
                    self.call_from_thread(self._finish_panel_error, generation, live)

        threading.Thread(target=_push, daemon=True).start()
        if _holds:
            self._mic_lease_stop = ev

            def _heartbeat():
                while not ev.wait(5.0):
                    _push()

            self._mic_lease_hb = threading.Thread(
                target=_heartbeat, name="mic-lease-hb", daemon=True)
            self._mic_lease_hb.start()

    def _finish_panel_error(self, generation, live):
        if generation != self._panel_mic_generation or self._exiting or self._mic_push_active:
            return
        if self._mic_panel:
            self.flash("ASR lab mic hold unconfirmed. Pause the lab before retrying.")
        else:
            self._finish_mic_mute(self._mic_muted, False, True, live)

    async def action_quit(self) -> None:
        # Don't leave the engine muted behind (2026-09-12 panel-mute fix).
        # F3 typing pass: base App.action_quit is async in Textual 0.89 —
        # the old sync override discarded an unawaited coroutine, so ctrl+q
        # muted the panel but never exited.
        # L0: stop THE poller first — it is a `while` loop in a worker
        # thread, and an un-stopped one keeps the interpreter alive after
        # the app exits (smoke_test hung 90s on exactly this).
        self._exiting = True
        self._wake.set()
        stop = getattr(self, "_mic_lease_stop", None)
        if stop:
            stop.set()
        self._panel_mic_generation = getattr(self, "_panel_mic_generation", 0) + 1
        owners = []
        if self._mic_panel == "stt":
            owners.append("tui4:stt")
        if (self._mic_muted or self._mic_push_active) and not getattr(self,"_mic_user_mode",False):
            owners.append("tui4")
        if owners and os.environ.get("TUI4_FROZEN") != "1":
            import asyncio
            def release_mic():
                with self._panel_mic_lock:
                    for owner in owners:
                        with contextlib.suppress(OSError, RuntimeError, ValueError):
                            _post("/config", {"mic_muted": False, "owner": owner})
            await asyncio.to_thread(release_mic)
        await super().action_quit()

    def _refocus(self, widget) -> None:
        """Re-assert the focus on the page we just switched to.

        The tick-time focus heal (FOCUS HEAL, 2026-09-11) is the same
        idea: a page switch can leave the focus on a widget inside a
        HIDDEN page, and that invisible input then eats the new page's
        keys. Under TUI4_FROZEN the tick never runs, so the switch has
        to heal itself.
        """
        with contextlib.suppress(Exception):
            focused = self.focused
            stale = focused is None or any(
                not a.display for a in focused.ancestors)
            if stale and widget.display and widget.is_attached:
                widget.focus()

    def _boot_page(self) -> None:
        """Apply the constructor page only if the user has not switched."""
        if self._page_switched:
            return
        self.action_page(self._page)

    def action_page(self, name: str) -> None:
        self._page_switched = True
        if self.has_class("voice-view"):
            self._set_voice_view(False)
        # Ordinary navigation has no mic lease to release.
        if self._mic_panel == "stt" and name != "stt":
            self._panel_mic(name)
        try:
            self.title = f"Starlight · {name}"
        except Exception:
            pass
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
        # Rich cell foreground colours also encode Kitty image IDs.
        # Fading a page through black temporarily invalidates those IDs.
        page.styles.opacity = 1.0
        # focus must move BEFORE the old page hides — a display:none widget
        # holding focus crashes the 0.89 renderer (2026-09-11: a FocusError
        # raised here (e.g. page not yet visible) silently left focus on
        # the dash speak-input → settings' arrows dead. Retry the focus
        # AFTER the hide loop: hiding focused widgets can steal focus back.
        # the memory page's recall field is a search box — the page keeps
        # the focus there so its own keys (e raw bus · r refresh) work.
        # The DASH's speak bar is not a focus target either: a focused
        # Input eats every printable key, so the app's own m (mute) ·
        # n (notifications) · z (sleep) and the dash's v (visualizer)
        # were DEAD while it held the focus — the footer chips lied. The
        # dash keeps the PAGE focus; "/" (or enter) opens the bar.
        # The CHAT's field is the same case: with it focused, the "e
        # events" and "y copy reply" chips were dead (a focused Input
        # deletes every printable-key binding above it), and the kit's
        # own F2 frame draws the field UNFOCUSED. Enter opens it.
        skip = {"recall", "speak-input", "chat-input", "set-filter"}
        inputs = [w for w in page.query(Input)
                  if w.can_focus and getattr(w, "id", "") not in skip]  # pi-lens-ignore
        with contextlib.suppress(Exception):
            (inputs[0] if inputs else page).focus()
        for key, wid in ids.items():
            if key != name:
                home.query_one(f"#{wid}").display = False
        with contextlib.suppress(Exception):
            (inputs[0] if inputs else page).focus()
        # Hiding a focused widget moves the focus ASYNCHRONOUSLY, so the
        # re-focus above can land BEFORE that steal and leave the focus
        # on a hidden widget (the new page's keys then die — a page
        # switch that looks fine but eats "r"/"p"/"l"). Re-assert the
        # focus once the hides have settled.
        target = inputs[0] if inputs else page
        self.set_timer(0.12, lambda: self._refocus(target))
        home.query_one("#context-bar", ContextBar).show_page(name)
        # Quiet-tab underline follows the display switch just made. This
        # is also the ONLY repaint a frozen golden gets — presses run
        # after run_before and no tick runs under TUI4_FROZEN.
        with contextlib.suppress(Exception):
            home.query_one(TabStrip).render_from(self)
            home.query_one(MissionStrip).show_page(name)
        # AGI §2: the living core runs only while F1 is on screen
        with contextlib.suppress(Exception):
            core = home.query_one("#living-core")
            meth = "resume" if name == "dash" else "pause"
            getattr(core, meth)()

    def action_persona(self) -> None:
        """ctrl+alt+p / Tab-Tab — the kit's persona switcher (a visible
        choice, not a silent flip)."""
        from .persona_screen import PersonaScreen
        self.push_screen(PersonaScreen(voices=self._persona_voices(),
                                       wakes=self._persona_wakes()))

    def action_persona_to(self, key: str) -> None:
        """Switch to a named persona (the switcher's enter)."""
        if key == PERSONA.current.key:
            return
        try:
            PERSONA.set(key)
        except (OSError, ValueError) as exc:
            self.flash("Persona save result unconfirmed; check saved settings."
                       if getattr(exc, "committed", False)
                       else "Persona save failed; previous selection kept.")
            return
        self.flash(f"persona → {key}")

    def _persona_voices(self) -> dict:
        """The voice reference per persona, when the engine publishes one."""
        out: dict = {}
        try:
            from engines.voice.persona import load_personas
            for key, info in (load_personas() or {}).items():
                out[key] = str(info.get("voice_id") or info.get("display")
                               or "")
        except Exception:
            pass
        return out

    def _persona_wakes(self) -> dict:
        """The words she answers to, per persona.

        ENGINE truth: /stats publishes `wake_words` (the editable lists in
        engines/voice/wake_words.py). The old reader looked at
        `wake.threshold` and returned [] for every persona, so the
        switcher's "answers to" line was always empty.
        """
        out: dict = {}
        try:
            stats = STORE.get("stats") or {}
            words = stats.get("wake_words")
            if isinstance(words, dict):
                for key, vals in words.items():
                    out[str(key)] = [str(w) for w in (vals or [])
                                     if str(w).strip()]
        except Exception:
            pass
        return out

    # ── double-tap Tab = persona swap ────────────────────────────────
    # Single Tab → normal focus cycle. A second Tab inside the window
    # counts as the swap gesture (persona toggles once per gesture, so
    # Tab-Tab-Tab-Tab = two swaps, no runaway).
    _TAB2_WINDOW_MS = 350

    def action_focus_next(self) -> None:
        if len(self.screen_stack) > 1:
            self._last_tab_ms = 0
            return super().action_focus_next()
        now_ms = round(time.monotonic() * 1000)
        last = getattr(self, "_last_tab_ms", 0)
        self._last_tab_ms = now_ms
        if last and 0 <= now_ms - last <= self._TAB2_WINDOW_MS:
            self._last_tab_ms = 0  # one swap per double-tap
            self.action_persona()
            return
        super().action_focus_next()

    def _on_persona(self, persona) -> None:
        """Crossfade hook — TopBar/TabStrip re-render on the next tick."""
        # Body intentionally empty: the hook exists so subclasses
        # (and the app's own publish tick) have a typed seam.

    def action_help(self) -> None:
        # AGI §0: `?` opens the key reference as a MODAL overlay — the
        # running app keeps living underneath it.
        self.push_screen(HelpOverlay())

    def action_activity_console(self) -> None:
        from .activity_console import ActivityConsole
        self.push_screen(ActivityConsole())

    def action_palette(self) -> None:
        self.push_screen(Palette(self))

    def refresh_services(self) -> None:
        home = self.screen_stack[0]
        home.query_one(WorkersPage).services_changed()
        home.query_one(DoctorPage).services_changed()

    def service_finished(self, message: str) -> None:
        self._unit_pending = False
        self.refresh_services()
        self.flash(message)
        # The user may have opened F11 while the worker was running.
        panel = getattr(self.screen, "power_finished", None)
        if panel:
            panel(message)

    def action_power(self) -> None:
        from .power_panel import PowerPanel
        if len(self.screen_stack) == 1:
            self.push_screen(PowerPanel())

    def action_command_palette(self) -> None:
        # Textual ships a built-in palette on ctrl+p — ours wins.
        self.action_palette()


def main() -> None:
    ap = argparse.ArgumentParser(prog="starlight ui", description="Starlight Engine — local realtime voice interface")
    ap.add_argument("--skip-intro", "--no-login", dest="no_login", action="store_true", help="start directly on the selected page")
    ap.add_argument("--setup", action="store_true",
                    help="open the first-run setup wizard (even if it was "
                         "done before)")
    ap.add_argument("--page", default="dash",
                    choices=("dash", "chat", "workers", "miclab",
                             "settings", "doctor", "memory", "stt"))
    args = ap.parse_args()
    from .pages.setup import setup_done
    first_run = not setup_done().get("completed")
    StarlightApp(no_login=args.no_login, page=args.page,
                 force_setup=args.setup or (args.no_login and first_run)).run()


if __name__ == "__main__":
    main()
