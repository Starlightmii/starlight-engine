"""Shared mission context for the Textual cockpit; never starts a second poller."""
from __future__ import annotations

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
    "miclab": ("04", "Microphone lab", "Input levels, wake words & voice calibration"),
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
        show_detail = not small and app.size.width >= 118
        activity = view()
        state = mission_signal(STORE.get("core_up"), activity,
                               dashboard=self.destination == "dash" and show_detail)
        cache = (key, app.theme, small, show_detail, state)
        if cache == self._render_key:
            return
        self._render_key = cache
        route = Text(no_wrap=True, overflow="ellipsis")
        route.append(" " + key + " ", style="bold " + palette["bg"] + " on " + palette["brand"])
        route.append(" ╱ ", style=palette["faint"])
        route.append(title, style="bold " + palette["text"])
        if show_detail:
            route.append("   ·   " + description, style=palette["muted"])
        signal = Text(no_wrap=True, overflow="ellipsis")
        role, caption, detail = state
        signal.append(caption, style="bold " + palette[role])
        if detail and show_detail:
            signal.append("  ·  " + detail, style=palette["text_muted"])
        self.query_one("#mission-destination", Label).update(route)
        self.query_one("#mission-signal", Label).update(signal)
