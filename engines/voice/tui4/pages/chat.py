"""F2 Chat & personas — transcript pane over the engine event log (v1 parity).

Data: GET /events → engine ring buffer (ChatText, VoiceLoopComplete,
VoiceLoopError …). Enter sends via POST /chat (speak in background).
/persona switches the outbound persona; /mute stops outbound audio.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widget import Widget
from textual.widgets import Input, Static

from ..engine import ENGINE, EngineOffline
from .. import theme
from ..theme import STATUS_GLYPH

EVENT_COLOR = {
    "VoiceLoopComplete": "green",
    "VoiceLoopError": "red",
    "ChatText": "cyan",
}


def _fmt(ev: dict) -> str:
    name = ev.get("event", "?")
    data = ev.get("data") or {}
    color = EVENT_COLOR.get(name, "dim")
    if name == "VoiceLoopComplete":
        body = (data.get("response") or data.get("transcript") or "")[:70]
        lat = data.get("latency") or 0
        return f"[{color}]▸ reply[/] {body} [dim]({lat*1000:.0f}ms)[/]"
    if name == "VoiceLoopError":
        return f"[red]✗ error[/] {(data.get('error') or '')[:70]}"
    if name == "ChatText":
        return f"[cyan]▸ you[/] {(data.get('text') or '')[:70]}"
    bits = " ".join(f"{k}={v}" for k, v in list(data.items())[:2])
    return f"[dim]· {name}[/] {bits[:60]}"


def new_events(events: list, last_id: int) -> tuple[list, int]:
    """P8.7: id-based dedupe (dash EventFeed parity).

    Count-slicing (old `events[seen:]`) double-rendered or skipped lines
    across engine restart / ring-buffer wrap. Events carry a monotonic
    `id`; drop anything ≤ watermark, return fresh tail + new watermark.
    """
    fresh = []
    hi = last_id
    ids = [ev.get("id", 0) for ev in events]
    live = [i for i in ids if i]
    if live and max(live) < hi:
        hi = 0  # engine restarted — ring ids reset, start over
    for ev, eid in zip(events, ids):
        if eid and eid <= hi:
            continue
        hi = max(hi, eid)
        fresh.append(ev)
    return fresh, hi


class ChatPage(Widget):
    can_focus = True
    """Transcript of engine events + direct speak. Keys: Enter sends."""

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="chat-log"):
            yield Static(
                f"{STATUS_GLYPH['idle']} No messages yet — type below or use /help",
                id="chat-state", classes="chat-ev")
        with Horizontal(id="chat-bar"):
            yield Input(placeholder="speak · /help · /persona · /mute",
                        id="chat-input")

    def on_mount(self) -> None:
        from .. import cadence
        self._last_id = 0
        self._persona = "moonlight"
        self._muted = False
        self._offline_shown = False
        self._timer = self.set_interval(cadence.MS / 1000, self._poll)

    def reschedule(self, period_s: float) -> None:
        """P8.3: rebuild the poll timer at the new UI cadence."""
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()
        self._timer = self.set_interval(period_s, self._poll)

    def _poll(self) -> None:
        log = self.query_one("#chat-log", VerticalScroll)
        try:
            payload = ENGINE.events()
        except EngineOffline:
            if not self._offline_shown:
                self._offline_shown = True
                log.mount(Static(
                    f"{STATUS_GLYPH['err']} Engine offline — messages cannot be sent",
                    classes="chat-ev"))
            return
        self._offline_shown = False
        events = payload.get("events", [])
        # P8.7: id-based dedupe (dash EventFeed parity) — count slicing
        # double-rendered or skipped lines across engine restart / wrap.
        fresh, self._last_id = new_events(events, self._last_id)
        for ev in fresh[-8:]:
            state = self.query("#chat-state")
            if state:
                state.first().remove()
            log.mount(Static(_fmt(ev), classes="chat-ev"))
        if fresh:
            log.scroll_end(animate=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "chat-input":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        log = self.query_one("#chat-log", VerticalScroll)
        # ── B5: slash commands (local logic; engine commands POST /chat) ──
        if text == "/help":
            log.mount(Static(
                "[b]commands[/b]\n"
                f"  [{theme.DIM}]/help[/]    this list\n"
                f"  [{theme.DIM}]/persona[/] show · /persona <moonlight|"
                "zero_two> set\n"
                f"  [{theme.DIM}]/mute[/]     toggle outbound audio\n"
                f"  [{theme.DIM}]/memory[/]   what she remembers (live)\n"
                f"  [{theme.DIM}]/clear[/]    clear transcript",
                classes="chat-ev"))
            return
        if text == "/persona" or text.startswith("/persona "):
            want = text[9:].strip().lower()
            if want in ("moonlight", "zero_two"):
                self._persona = want
                ack = f"{STATUS_GLYPH['ok']} persona → {want}"
            elif not want:
                ack = (f"{STATUS_GLYPH['idle']} persona is "
                       f"{self._persona}")
            else:
                ack = (f"{STATUS_GLYPH['warn']} unknown persona "
                       f"{want!r} — moonlight | zero_two")
            log.mount(Static(ack, classes="chat-ev"))
            return
        if text == "/mute":
            self._muted = not self._muted
            state = "muted" if self._muted else "voice on"
            glyph = STATUS_GLYPH["warn"] if self._muted else STATUS_GLYPH["ok"]
            log.mount(Static(f"{glyph} {state}", classes="chat-ev"))
            return
        if text == "/memory":
            # live /memory read (same 2s-timeout HTTP as the poll path)
            try:
                mem = ENGINE.memory() or {}
                keys = [(k, v) for k, v in mem.items()
                        if not isinstance(v, (dict, list))]
                body = "  ".join(f"{k}={v}" for k, v in keys[:8]) \
                    or "(empty)"
                log.mount(Static(f"{STATUS_GLYPH['ok']} memory — {body}",
                                 classes="chat-ev"))
            except EngineOffline:
                log.mount(Static(f"{STATUS_GLYPH['err']} memory — engine "
                                 f"offline", classes="chat-ev"))
            return
        if text == "/clear":
            log.remove_children()
            log.mount(Static(f"{STATUS_GLYPH['idle']} transcript cleared",
                             classes="chat-ev"))
            return
        try:
            ENGINE.chat(text, persona=self._persona, speak=not self._muted,
                        wait=False)
        except EngineOffline:
            log.mount(Static(f"{STATUS_GLYPH['err']} send failed — engine "
                             f"offline", classes="chat-ev"))
