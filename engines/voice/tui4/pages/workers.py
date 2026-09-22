"""F3 Workers — real service registry (audited live 2026-09-03).

Row status = systemctl --user is-active, paired glyphs (§R3.4).
R = refresh, ↑↓ = select, Enter = start/stop the selected unit.

2026-09-11: after `starlight off` every engine is down, so every unit
that power_off stops is listed here and startable individually — the
dashboard is the restart button. ASR/LLM rows include their CPU twins
(Settings ▸ ASR/LLM device does the exclusive gpu↔cpu swap; this page
just start/stops whichever unit is named).
"""
from __future__ import annotations

from textual import work
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import Static

from ..engine import ENGINE, EngineOffline
from ..theme import STATUS_GLYPH

# name · systemd unit (user) · what it is
SERVICES = [
    ("voice loop", "starlight-voice-loop.service",
     "pipeline wake→ASR→LLM→TTS :8760 (disabled at boot)"),
    ("engine core", "starlight-engine.service",
     "orchestrator :8771 (status/events bus)"),
    ("moonlight TTS", "moonlight-tts.service",
     "SoVITS qiqi+Mi :9880"),
    ("parakeet ASR (GPU)", "parakeet-asr.service",
     "Parakeet-Unified EN 0.6B fp16 WS :8765"),
    ("parakeet ASR (CPU)", "parakeet-cpu.service",
     "sherpa-onnx int8 WS :8765 — 0 VRAM, slower", "standby"),
    ("local LLM (GPU)", "starlight-llm.service",
     "Qwen3.5-0.8B llama.cpp :8081"),
    ("local LLM (CPU)", "starlight-llm-cpu.service",
     "Qwen3.5-0.8B -ngl 0 :8081 — 0 VRAM, slower", "standby"),
    ("omniroute", "omniroute.service",
     "cloud LLM router :20128 (Fastest mode)"),
    ("pocket TTS", "pocket-tts.service",
     "kyutai fallback :9890"),
    ("pocket adapter", "pocket-persona-adapter.service",
     "pocket→persona bridge :9881"),
]


class WorkersPage(Widget):
    can_focus = True
    """Service rows with paired status glyphs (§R3.4).
    R refresh · ↑↓ select · Enter start/stop."""

    BINDINGS = [("r", "refresh", "Refresh"),
                ("up", "move(-1)", ""),
                ("down", "move(1)", ""),
                ("enter", "toggle_selected", "Start/stop")]

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._sel = 0
        self._states: list[str] = ["unknown"] * len(SERVICES)  # last probe

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="workers-list"):
            for idx, row in enumerate(SERVICES):
                name, unit, desc = row[0], row[1], row[2]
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
        for idx, row in enumerate(SERVICES):
            name, unit, desc = row[0], row[1], row[2]
            try:
                out = subprocess.run(
                    ["systemctl", "--user", "is-active", unit],
                    capture_output=True, text=True, timeout=5).stdout.strip()
            except Exception:
                out = "unknown"
            self._states[idx] = out
        self.app.call_from_thread(self._render_rows)

    def _render_rows(self) -> None:
        """P10: cursor moves re-render from cache — no systemctl storm."""
        # STANDBY-AWARE (user report: CPU fallback rows read as failures →
        # "restart" spam on a healthy standby). 4th tuple field marks
        # standby units: when inactive they render DIM "○ (standby — the
        # GPU primary is serving :8765/:8081)", never ✗/down. failed stays
        # a hard ✗ even for standby — a crash is a failure, by design.
        for idx, (row, out) in enumerate(zip(SERVICES, self._states)):
            name, unit, desc = row[0], row[1], row[2]
            role = row[3] if len(row) > 3 else "primary"
            if out == "active":
                glyph, note = STATUS_GLYPH["ok"], ""
            elif role == "standby" and out == "inactive":
                glyph, note = STATUS_GLYPH["idle"], " (standby — idle by design)"
            elif out in ("failed", "inactive"):
                glyph, note = STATUS_GLYPH["err"], ""
            else:
                glyph, note = STATUS_GLYPH["warn"], ""
            sel = "▸ " if idx == self._sel else "  "
            self.query_one(f"#w-{idx}", Static).update(
                f"{sel}{glyph} [b]{name}[/b]  [dim]{unit} · "
                f"{desc}{note} [{out}][/dim]")
        active = self._states.count("active")
        down = sum(1 for row, out in zip(SERVICES, self._states)
                   if out != "active"
                   and (len(row) <= 3 or out == "failed"))
        self.query_one("#workers-hint", Static).update(
            f"● {active} active · ○ {down} down · ↑↓ select · "
            f"Enter start/stop · R refresh")

    def action_move(self, d: int) -> None:
        self._sel = max(0, min(len(SERVICES) - 1, self._sel + d))
        self._render_rows()

    @work(thread=True, exclusive=True)
    def action_toggle_selected(self) -> None:
        """Start the selected unit if inactive, stop it if active.

        Worker thread (P8.6: sync systemctl on the UI thread froze the
        app); ack in topbar, refresh + settle pass after the job.
        """
        import subprocess
        _name, unit, _desc = SERVICES[self._sel]
        cur = subprocess.run(["systemctl", "--user", "is-active", unit],
                             capture_output=True, text=True).stdout.strip()
        verb = "stop" if cur == "active" else "start"
        subprocess.run(["systemctl", "--user", verb, unit],
                       capture_output=True, timeout=30)
        app = self.app
        app.call_from_thread(app.flash, f"{unit.replace('.service', '')} "
                                        f"{verb} ✓")
        app.call_from_thread(self.action_refresh)
        # settle pass: row may still read activating right after the job
        app.call_from_thread(self.set_timer, 1.5, self.action_refresh)
