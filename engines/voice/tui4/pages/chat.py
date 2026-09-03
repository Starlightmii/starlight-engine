"""F2 Chat & personas — transcript pane + persona switch (v1 parity)."""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widget import Widget
from textual.widgets import Input, Static

from ..engine import ENGINE
from ..theme import STATUS_GLYPH


class ChatPage(Widget):
    can_focus = True
    """Transcript of engine events + direct speak. Keys: Enter sends."""

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="chat-log"):
            yield Static(f"{STATUS_GLYPH['idle']} session start", id="chat-line0")
        with Horizontal(id="chat-bar"):
            yield Input(placeholder="speak · /persona <name> · /mute",
                        id="chat-input")

    def on_mount(self) -> None:
        self.set_interval(0.7, self._poll)
        self._seen = 0

    def _poll(self) -> None:
        log = self.query_one("#chat-log", VerticalScroll)
        events = ENGINE.events()
        new = events[self._seen:]
        self._seen = len(events)
        for ev in new[-8:]:
            line = Static(str(ev), classes="chat-ev")
            log.mount(line)
        if new:
            log.scroll_end(animate=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "chat-input":
            return
        text = event.value.strip()
        event.input.value = ""
        if text:
            ENGINE.speak(text)
