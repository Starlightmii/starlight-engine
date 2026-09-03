"""F1 Dashboard — pipeline cards, live meters, speak bar (Mono §12.3)."""
from __future__ import annotations

from collections import deque

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Input, Static

from ..engine import ENGINE
from ..theme import STATUS_GLYPH

# braille sparkline (Mono §R6): 8 levels × 4 columns of dots per cell
_BRAILLE_ROWS = (0x01, 0x02, 0x04, 0x40, 0x08, 0x10, 0x20, 0x80)


def _spark(values: deque, lo: float = 0.0, hi: float = 1.0) -> str:
    if not values:
        return " "
    out = []
    for v in values:
        lvl = min(7, max(0, int((v - lo) / max(1e-6, hi - lo) * 8)))
        ch = 0x2800
        for row in range(4):
            if lvl >= row * 2:
                ch |= _BRAILLE_ROWS[row]
        out.append(chr(ch))
    return "".join(out[-24:])


class MeterCard(Widget):
    """One metric card (Mono §R4.7): label · glyph · sparkline · value."""

    def __init__(self, title: str, ident: str) -> None:
        super().__init__(id=ident)
        self.title = title
        self.hist: deque = deque(maxlen=24)
        self.value = 0.0

    def render(self) -> str:
        bar = "▁▂▃▄▅▆▇█"
        lvl = min(7, int(self.value * 7.999))
        return (f"[b]{self.title}[/b]\n"
                f"{_spark(self.hist)} [dim]{self.value:5.2f}[/dim]\n"
                f"{bar[:lvl]}[dim]{bar[lvl:]}[/dim]")


class DashPage(Widget):
    can_focus = True
    """Pipeline overview + type-to-talk. Keys: Enter sends, /mute toggles."""

    def compose(self) -> ComposeResult:
        with Horizontal(id="dash-cards"):
            yield MeterCard("MIC", "card-mic")
            yield MeterCard("WAKE", "card-wake")
            yield MeterCard("TTS", "card-tts")
            yield MeterCard("GPU", "card-gpu")
        with Horizontal(id="dash-pipeline"):
            yield Static("", id="pipe-row")
        with Horizontal(id="speak-bar"):
            yield Input(placeholder="type to talk · /mute · /persona <name>",
                        id="speak-input")

    def on_mount(self) -> None:
        self.set_interval(0.4, self._poll)

    def _poll(self) -> None:
        wake = ENGINE.wake_debug() or {}
        for cid, key in (("card-mic", "rms"), ("card-wake", "score"),
                         ("card-tts", "level"), ("card-gpu", "load")):
            card = self.query_one(f"#{cid}", MeterCard)
            v = wake.get(key)
            card.value = float(v) if isinstance(v, (int, float)) else 0.0
            card.hist.append(card.value)
            card.refresh()
        playing = ENGINE.tts_playing()
        pipe = self.query_one("#pipe-row", Static)
        state = f"{STATUS_GLYPH['ok']} speaking" if playing \
            else f"{STATUS_GLYPH['idle']} listening"
        pipe.update(f"ASR ▸ VAD ▸ LLM ▸ TTS   ·   {state}")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "speak-input":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        if text in ("/mute", "/q"):
            self.app.query_one("#tb-stage", Static).update("/mute toggled")
        elif text.startswith("/persona"):
            name = text.split(maxsplit=1)[-1]
            self.app.query_one("#tb-persona", Static).update(name)
        else:
            ENGINE.speak(text)
