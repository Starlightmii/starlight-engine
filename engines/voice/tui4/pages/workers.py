"""F3 Workers — real service registry (audited live 2026-09-03).

Row status = systemctl --user is-active, paired glyphs (§R3.4).
r = refresh. The voice loop (:8760) is deliberately start/stop from here —
it's disabled at boot (VRAM contention with moonlight-tts) and toggled
on demand; everything else is boot-resident.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import Static

from ..engine import ENGINE, EngineOffline
from ..theme import STATUS_GLYPH
from textual import work

# name · systemd unit (user) · what it is · user-startable
SERVICES = [
    ("engine core", "starlight-engine.service",
     "orchestrator :8771 (status/events bus)", False),
    ("voice loop", "starlight-voice-loop.service",
     "pipeline wake→ASR→LLM→TTS :8760 (disabled at boot)", True),
    ("parakeet ASR", "parakeet-asr.service",
     "Parakeet-Unified EN 0.6B WS :8765", False),
    ("moonlight TTS", "moonlight-tts.service",
     "SoVITS qiqi+Mi :9880", False),
    ("pocket TTS", "pocket-tts.service",
     "kyutai fallback :9890 + adapter :9881", False),
]


class WorkersPage(Widget):
    can_focus = True
    """Service rows with paired status glyphs (§R3.4). r = refresh,
    s = start/stop the voice loop (the only user-toggled service)."""

    BINDINGS = [("r", "refresh", "Refresh"), ("s", "toggle_voice", "Start/stop voice")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="workers-list"):
            for idx, (name, unit, desc, _togglable) in enumerate(SERVICES):
                yield Static(
                    f"{STATUS_GLYPH['idle']} [b]{name}[/b]  [dim]{unit} · "
                    f"{desc}[/dim]", classes="worker-row", id=f"w-{idx}")
        yield Static("Checking services…", id="workers-hint")

    def on_mount(self) -> None:
        self.action_refresh()

    @work(thread=True, exclusive=True)
    def action_refresh(self) -> None:
        import subprocess
        self.app.call_from_thread(
            self.query_one("#workers-hint", Static).update, "Checking services…")
        results = []
        for idx, (name, unit, _desc, _togglable) in enumerate(SERVICES):
            try:
                out = subprocess.run(
                    ["systemctl", "--user", "is-active", unit],
                    capture_output=True, text=True, timeout=5).stdout.strip()
            except Exception:
                out = "unknown"
            glyph = (STATUS_GLYPH["ok"] if out == "active"
                     else STATUS_GLYPH["err"] if out in ("failed", "inactive")
                     else STATUS_GLYPH["warn"])
            results.append((idx, f"{glyph} [b]{name}[/b]  [dim]{unit} · {_desc} "
                                 f"[{out}][/dim]"))
        for idx, text in results:
            self.app.call_from_thread(self.query_one(f"#w-{idx}", Static).update,
                                      text)
        active = sum("[active]" in text for _idx, text in results)
        self.app.call_from_thread(
            self.query_one("#workers-hint", Static).update,
            f"{active}/{len(SERVICES)} active · R refresh · S toggle voice loop")

    @work(thread=True, exclusive=True)
    def action_toggle_voice(self) -> None:
        # P8.6: was a sync systemctl (timeout=15) on the UI thread — start
        # froze the whole app. Worker thread + ack in topbar (§settings).
        import subprocess
        unit = next(u for n, u, _d, t in SERVICES if t)
        cur = subprocess.run(["systemctl", "--user", "is-active", unit],
                             capture_output=True, text=True).stdout.strip()
        verb = "stop" if cur == "active" else "start"
        subprocess.run(["systemctl", "--user", verb, unit],
                       capture_output=True, timeout=15)
        app = self.app
        app.call_from_thread(self.action_refresh)
        app.call_from_thread(app.flash, f"voice loop {verb} ✓")
        # settle pass: row may still read activating right after the job
        app.call_from_thread(self.set_timer, 1.5, self.action_refresh)

    def _engine_probe(self) -> str:
        try:
            ENGINE.health()
            return STATUS_GLYPH["ok"]
        except EngineOffline:
            return STATUS_GLYPH["err"]
