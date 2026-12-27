"""Shared mission context for the Textual cockpit; never starts a second poller."""
from __future__ import annotations

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Label

from . import theme
from .activity_view import active, phase_label, view
from .store import STORE

# Exact names are kept separate from terse labels in the F-key rail.
DESTINATIONS = {
    "dash": ("01", "Voice session", "Conversation & performance"),
    "chat": ("02", "Conversation", "Talk to your assistant & follow tool results"),
    "workers": ("03", "Workers", "Manage running services & inspect logs"),
    "miclab": ("04", "Microphone lab", "Input levels, speech detection & calibration"),
    "settings": ("05", "Settings", "Configure the engine, voice & interface"),
    "doctor": ("06", "Diagnostics", "Check local services & troubleshoot"),
    "memory": ("07", "Memory", "Search local notes & conversation history"),
    "stt": ("08", "Live transcription", "Watch audio become text"),
}


def _model_name(source):
    if not isinstance(source, dict):
        return ""
    value = source.get("display_model") or source.get("model") or ""
    return " ".join(str(value).split())[:42]


def mission_signal(core_up, activity, *, dashboard=False):
    """Return a semantic color, short caption and optional confirmed detail."""
    if core_up is False:
        return "rose", "× ENGINE OFFLINE", ""
    if core_up is None:
        return "muted", "○ CONNECTING", ""
    if not activity:
        return "muted", "○ ACTIVITY UNAVAILABLE", ""
    if activity.get("stale"):
        return "amber", "△ STALE TELEMETRY", ""
    power = activity.get("power") or {}
    lock = power.get("wake_lock") or {}
    if lock.get("locked") or (activity.get("assistant") or {}).get("locked"):
        note = "UI unlock only" if lock.get("listener") == "unavailable" else "Speech & actions paused"
        return "amber", "☾ LOCKED", note + " · /unlock"
    if power.get("transitioning") or lock.get("recovering"):
        return "lav", "◌ SWITCHING", "Checking engine readiness"
    if power.get("mode") == "partial":
        detail = (power.get("errors") or ["Check /power"])[0]
        return "amber", "△ POWER PARTIAL", detail
    pending = activity.get("pending_approvals")
    count = len(pending) if isinstance(pending, list) else 0
    if count:
        return "amber", f"◇ {count} TO REVIEW", "F9 for details"
    row = active(activity)
    if row:
        # A running task retains its model even after the user switches
        # endpoints. Its action is already shown beneath the dashboard orb.
        if dashboard:
            model = _model_name(row) or "Task model not reported"
            if model:
                return "lav", "◉ ENGINE BUSY", model
        label = " ".join(str(row.get("label") or "").split())[:72]
        return "lav", f"◉ {phase_label(row).upper()}", label
    if power.get("requested_mode") in ("power_save", "balanced", "custom"):
        label = power["requested_mode"].replace("_", " ").upper()
        detail = ("Mic paused · F11 power" if activity.get("mic_muted") else
                  "CPU wake · Starlight wake up" if lock.get("listener") == "cpu_kws" else
                  "F11 power")
        return "cyan", "◇ " + label, detail
    assistant = activity.get("assistant")
    if isinstance(assistant, dict) and assistant.get("sleeping"):
        return "lav", "☾ RESTING", ""
    provider = activity.get("provider")
    if activity.get("provider_stale"):
        return "amber", "△ MODEL DATA STALE", _model_name(provider)
    if activity.get("configured_from_providers"):
        check = activity.get("provider_connection") or {}
        detail = "Next: " + (_model_name(provider) or "model not reported")
        if check.get("ok") is False:
            return "amber", "△ MODEL CHECK FAILED", detail
        if not check and isinstance(provider, dict) and provider.get("provider") != "local":
            return "muted", "◇ MODEL NOT TESTED", detail
        if isinstance(provider, dict) and provider.get("provider") != "local":
            return "mint", "◇ ENGINE IDLE", detail
    if isinstance(provider, dict) and provider.get("provider") == "local":
        if provider.get("state") == "detecting":
            return "cyan", "○ DETECTING MODEL", ""
        if provider.get("state") == "unavailable":
            return "amber", "△ MODEL UNAVAILABLE", "F5 settings"
    return "mint", "◇ ENGINE READY", _model_name(provider)


class MissionStrip(Horizontal):
    """One line of current destination and assistant state on every page."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.destination = "dash"
        self._render_key = None

    def compose(self) -> ComposeResult:
        yield Label("", id="mission-destination")
        yield Label("", id="mission-signal")

    def on_mount(self):
        self.render_from(self.app)

    def show_page(self, name):
        self.destination = name
        self.render_from(self.app)

    def render_from(self, app):
        if not self.is_mounted:
            return
        key, title, description = DESTINATIONS.get(self.destination, DESTINATIONS["dash"])
        palette = theme.shell_pal(app)
        small = app.has_class("compact")
        width = max(1, app.size.width - 2)
        show_detail = not small
        activity = view()
        from .power import live_power
        power = live_power()
        if power:
            activity = dict(activity or {}, power=power,
                            mic_muted=(STORE.get("stats") or {}).get("mic_muted"))
        state = mission_signal(STORE.get("core_up"), activity,
                               dashboard=self.destination == "dash" and show_detail)
        cache = (key, app.theme, small, width, state)
        if cache == self._render_key:
            return
        self._render_key = cache
        route = Text(no_wrap=True, overflow="ellipsis")
        route.append(" " + key + " ", style="bold " + palette["bg"] + " on " + palette["brand"])
        route.append(" ╱ ", style=palette["faint"])
        route.append(title, style="bold " + palette["text"])
        signal = Text(no_wrap=True, overflow="ellipsis")
        role, caption, detail = state
        signal.append(caption, style="bold " + palette[role])
        if detail and show_detail:
            signal.append("  ·  " + " ".join(str(detail).split()), style=palette["text_muted"])
        signal.truncate(max(1, width * 55 // 100), overflow="ellipsis")
        extra = "   ·   " + description
        available = max(1, width - signal.cell_len - 3)
        if show_detail and route.cell_len + cell_len(extra) <= available:
            route.append(extra, style=palette["muted"])
        route.truncate(available, overflow="ellipsis")
        self.query_one("#mission-destination", Label).update(route)
        self.query_one("#mission-signal", Label).update(signal)
