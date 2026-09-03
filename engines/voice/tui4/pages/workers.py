"""F3 Workers — engine/agent services status (v2 parity subset)."""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import Static

from ..theme import STATUS_GLYPH

# name · systemd unit (user) · what it is — audited 2026-09-03
SERVICES = [
    ("engine", "starlight-engine.service", "voice pipeline core :8760"),
    ("parakeet ASR", "parakeet-asr.service", "Parakeet-Unified EN 0.6B :8765"),
    ("SoVITS TTS", "gptsovits.service", "qiqi voice :9880"),
    ("Pocket TTS", "pocket-tts.service", "Mi=anna :9890/:9881"),
]


class WorkersPage(Widget):
    can_focus = True
    """Service rows with paired status glyphs (§R3.4). r = refresh."""

    BINDINGS = [("r", "refresh", "Refresh")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="workers-list"):
            for idx, (name, unit, desc) in enumerate(SERVICES):
                yield Static(
                    f"{STATUS_GLYPH['idle']} [b]{name}[/b]  [dim]{unit} · "
                    f"{desc}[/dim]", classes="worker-row", id=f"w-{idx}")

    def action_refresh(self) -> None:
        import subprocess
        for idx, (name, unit, _desc) in enumerate(SERVICES):
            row = self.query_one(f"#w-{idx}", Static)
            try:
                out = subprocess.run(
                    ["systemctl", "--user", "is-active", unit],
                    capture_output=True, text=True, timeout=5).stdout.strip()
            except Exception:
                out = "unknown"
            glyph = (STATUS_GLYPH["ok"] if out == "active"
                     else STATUS_GLYPH["err"] if out in ("failed", "inactive")
                     else STATUS_GLYPH["warn"])
            row.update(f"{glyph} [b]{name}[/b]  [dim]{unit} · {out}[/dim]")
