"""Public activity timeline with a separate local approval review screen."""
from __future__ import annotations

import math
import time

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from . import activity_view
from .kitwidgets import pal
from .store import subscribe, unsubscribe

_TABS = {"all": "All", "tools": "Tools", "attention": "Needs attention"}
_ATTENTION = {"error", "approval", "cancelled", "partial"}
_PERSONAS = {"moonlight": "Moonlight", "zero_two": "Zero Two"}


def _records(value: object) -> list[dict]:
    if not isinstance(value, (list, tuple)):
        return []
    return [row for row in value if isinstance(row, dict)]


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _label(value: object, limit: int = 120) -> str:
    """Single-line, literal terminal text; no embedded markup or escape codes."""
    if not isinstance(value, (str, int, float)):
        return ""
    text = "".join(ch if ch.isprintable() else " " for ch in str(value))
    return " ".join(text.split())[:limit]


def _number(value: object) -> float | None:
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _time_of_day(value: object) -> str:
    number = _number(value)
    if number is not None:
        try:
            return time.strftime("%H:%M:%S", time.localtime(number))
        except (ValueError, OverflowError, OSError):
            pass
    return "—"


def _duration(value: object) -> str:
    ms = _number(value)
    if ms is None or ms < 0:
        return ""
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.2f} s"


def _persona(row: dict) -> str:
    key = _label(row.get("persona"), 24)
    return _PERSONAS.get(key, key or "Assistant")


def recent_rows(data: dict, mode: str) -> list[dict]:
    """Return actual published events, in reverse arrival order."""
    rows = reversed(_records(data.get("recent"))[-40:])
    if mode == "tools":
        return [row for row in rows if row.get("phase") == "tool"]
    if mode == "attention":
        return [row for row in rows if _label(row.get("status")) in _ATTENTION]
    return list(rows)


def render_snapshot(
    data: dict | None, mode: str, colors: dict, *,
    paused: bool = False, connected: bool | None = None, now: float | None = None,
) -> tuple[Text, Text, Text]:
    p = colors
    body = Text(overflow="fold")
    if not data:
        tag = "○  DISCONNECTED"
        if paused:
            tag = ("Ⅱ  VIEW PAUSED  /  ENGINE CONNECTED" if connected
                   else "○  DISCONNECTED  /  VIEW PAUSED")
        return (
            Text(tag, style=f"bold {p['amber']}"),
            Text("No activity captured at pause." if paused else
                 "Waiting for activity from the voice engine.", style=p["muted"]),
            Text("Resume the view to receive telemetry." if paused else
                 "No telemetry yet. When the engine reports events, they will appear here.", style=p["muted"]),
        )

    offline = bool(data.get("stale")) if connected is None else not connected
    stale = offline or bool(data.get("stale"))
    if offline:
        tag, color = ("○  DISCONNECTED  /  VIEW PAUSED  /  LAST KNOWN" if paused else
                      "○  DISCONNECTED  /  LAST KNOWN"), "amber"
    elif paused:
        tag, color = "Ⅱ  VIEW PAUSED  /  ENGINE CONNECTED", "amber"
    else:
        tag, color = "◉  LIVE  /  ENGINE TELEMETRY", "mint"
    header = Text(tag, style=f"bold {p[color]}", no_wrap=True, overflow="ellipsis")
    provider = _object(data.get("provider"))
    model = _label(provider.get("model"), 36)
    if model:
        header.append("   " + model, style=p["muted"])

    counts = _object(data.get("counts"))
    summary = Text(no_wrap=True, overflow="ellipsis")
    for i, (title, key, color) in enumerate((
        ("Tasks", "tasks", "text"), ("Tools", "tools", "cyan"),
        ("Done", "completed", "mint"), ("Failed", "errors", "rose"),
    )):
        if i:
            summary.append("   ·   ", style=p["faint"])
        summary.append(f"{title} ", style=p["muted"])
        summary.append(_label(counts.get(key), 10) or "—", style=f"bold {p[color]}")

    active = [] if stale else _records(data.get("active"))
    assistant = _object(data.get("assistant"))
    body.append("TASKS AT PAUSE\n" if paused and not stale else "CURRENT TASKS\n",
                style=f"bold {p['lav']}")
    if active:
        for row in sorted(active, key=lambda r: _number(r.get("updated")) or 0, reverse=True)[:8]:
            label = _label(row.get("label")) or activity_view.PHASE.get(_label(row.get("phase")), "working")
            body.append(f"  ◉ {_persona(row)}  ·  {label}", style=p["text"])
            stamp = _number(row.get("started"))
            if stamp is not None:
                delta = (time.time() if now is None else now) - stamp
                body.append(f"   T+{max(0, delta):.1f}s", style=p["muted"])
            body.append("\n")
    else:
        msg = ("Current task state unavailable." if stale else
               ("Assistant was asleep." if paused else "Assistant asleep.") if assistant.get("sleeping") else
               "No task at pause." if paused else "No active task.")
        body.append("  " + msg + "\n", style=p["muted"])

    approvals = data.get("pending_approvals")
    show_approvals = mode != "tools" or bool(approvals)
    if show_approvals:
        body.append("\nAPPROVALS AT PAUSE" if paused and not stale else "\nAPPROVALS",
                    style=f"bold {p['amber']}")
        if stale:
            body.append("  ·  last known\n", style=p["muted"])
        else:
            body.append("\n")
        rows = _records(approvals)
        if rows:
            for row in rows[:8]:
                ident = _label(row.get("id"), 28) or "unknown"
                expires = _time_of_day(row.get("expires"))
                body.append(f"  ◇ {ident}  ·  expires {expires}\n", style=p["text"])
            if len(rows) > 8:
                body.append(f"  … {len(rows) - 8} more\n", style=p["muted"])
            body.append("  R  Review · approve or deny a command\n", style=p["muted"])
        else:
            message = ("Approval status unavailable." if approvals is None or stale else
                       "No approvals at pause." if paused else "No approvals pending.")
            body.append("  " + message + "\n", style=p["muted"])

    body.append(f"\nRECENT EVENTS  /  {_TABS[mode].upper()}\n", style=f"bold {p['lav']}")
    rows = recent_rows(data, mode)
    if not rows:
        body.append("  No matching events in the current snapshot.", style=p["muted"])
    for row in rows:
        status = _label(row.get("status"), 22) or "unknown"
        glyph, style = activity_view.STATUS.get(status, ("·", "muted"))
        phase = _label(row.get("phase"), 24) or "event"
        label = _label(row.get("label")) or "—"
        duration = _duration(row.get("ms"))
        body.append(f"  {_time_of_day(row.get('at'))}  ", style=p["faint"])
        body.append(f"{glyph} {status.upper()} ", style=f"bold {p[style]}")
        body.append(f"  {_persona(row)}  ·  {phase}  ·  ", style=p["muted"])
        body.append(label, style=p["text"])
        if duration:
            body.append(f"  {duration}", style=p["cyan"])
        body.append("\n")
    return header, summary, body


class ActivityScroll(VerticalScroll, can_focus=True):
    """Keyboard-scrolling timeline with a non-editable focus target."""


class ActivityConsole(ModalScreen[None]):
    """F9: cached engine data, rendered as an inspectable activity timeline."""

    BINDINGS = [
        Binding("escape,f9", "dismiss", "Close", priority=True),
        Binding("1", "filter('all')", "All"),
        Binding("2", "filter('tools')", "Tools"),
        Binding("3", "filter('attention')", "Attention"),
        Binding("r", "review", "Review"),
        Binding("p", "pause_feed", "Pause view"),
    ]

    CSS = """
    ActivityConsole { align: center middle; background: $background 75%; }
    #activity-console {
        width: 94%; max-width: 112; height: 90%; max-height: 38;
        border: round $primary 75%; border-title-color: $primary; padding: 0 2;
        background: $surface;
    }
    #ac-title, #ac-summary { height: 1; }
    #ac-tabs { height: 3; margin-top: 1; width: 1fr; }
    #ac-tabs Button { min-width: 6; width: 1fr; margin: 0 1 0 0; }
    #ac-scroll { height: 1fr; margin-top: 1; border-top: solid $primary 55%; }
    #ac-body { height: auto; }
    #ac-keys { height: 1; color: $text-muted; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._filter = "all"
        self._paused = False
        self._snapshot: dict | None = None
        self._paused_at: float | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="activity-console") as panel:
            panel.border_title = "Starlight · Activity Console"
            yield Static(id="ac-title")
            yield Static(id="ac-summary")
            with Horizontal(id="ac-tabs"):
                yield Button("1  All", id="ac-all", variant="primary")
                yield Button("2  Tools", id="ac-tools")
                yield Button("3  Attention", id="ac-attention")
                yield Button("Pause", id="ac-pause")
                yield Button("Review", id="ac-review", variant="warning")
            with ActivityScroll(id="ac-scroll"):
                yield Static(id="ac-body")
            yield Static("↑↓ Scroll   R Review   P Pause view   Esc Back", id="ac-keys", markup=False)

    def on_mount(self) -> None:
        subscribe(self._paint)
        self._paint()
        self.query_one("#ac-scroll", VerticalScroll).focus()

    def on_unmount(self) -> None:
        unsubscribe(self._paint)

    def _paint(self) -> None:
        if not self.query("#ac-title"):
            return
        live = activity_view.view()
        if not self._paused:
            self._snapshot = live
        # Keep the captured view immutable. Connection status can still
        # change in either direction while the user reads a paused event.
        header, summary, feed = render_snapshot(
            self._snapshot, self._filter, pal(self.app),
            paused=self._paused, connected=bool(live) and not live.get("stale"), now=self._paused_at,
        )
        for selector, text in (
            ("#ac-title", header), ("#ac-summary", summary), ("#ac-body", feed),
        ):
            widget = self.query_one(selector, Static)
            previous = widget.renderable
            if (isinstance(previous, Text) and previous.plain == text.plain
                    and previous.spans == text.spans and previous.style == text.style):
                continue
            # Static.update requests a full layout. Keep cached frames
            # cheap even when the shared poll tick is running on a quiet PC.
            widget.update(text)

    def action_filter(self, mode: str) -> None:
        if mode not in _TABS:
            return
        self._filter = mode
        for tab in _TABS:
            self.query_one(f"#ac-{tab}", Button).variant = "primary" if tab == mode else "default"
        self._paint()
        scroll = self.query_one("#ac-scroll", VerticalScroll)
        scroll.scroll_home(animate=False)
        scroll.focus()

    def action_pause_feed(self) -> None:
        self._paused = not self._paused
        self._paused_at = time.time() if self._paused else None
        self.query_one("#ac-pause", Button).label = "Resume" if self._paused else "Pause"
        self._paint()
        self.query_one("#ac-scroll", VerticalScroll).focus()

    def action_review(self):
        from .approval_review import ApprovalReview
        self.app.push_screen(ApprovalReview())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        key = event.button.id or ""
        if not key.startswith("ac-"):
            return
        event.stop()
        if key == "ac-review":
            self.action_review()
        elif key == "ac-pause":
            self.action_pause_feed()
        else:
            self.action_filter(key.removeprefix("ac-"))
