"""F1 Dashboard — live pipeline cards, meters, speak bar (Mono §12.3).

Data sources (all via EngineClient, degrade gracefully when offline):
  /stats  → stage cards: capture / vad / wake / live_asr / barge_in
  /mic    → RMS sparkline + peak
  /events → last event line (topbar stage hint on the dash)
Keys: Enter sends speak bar text, /mute toggles capture mute (P5 wiring).
"""
from __future__ import annotations

from collections import deque

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widget import Widget
from textual.widgets import Input, Static

from ..engine import ENGINE, EngineOffline, safe
from ..theme import STATUS_GLYPH

# braille sparkline (Mono §R6): fill from bottom, 8 levels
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
        self.detail = "—"

    def update_value(self, v: float, detail: str) -> None:
        self.value = max(0.0, min(1.0, v))
        self.detail = detail
        self.hist.append(self.value)
        self.refresh()

    def render(self) -> str:
        bar = "▁▂▃▄▅▆▇█"
        lvl = min(7, int(self.value * 7.999))
        return (f"[b]{self.title}[/b]\n"
                f"{_spark(self.hist)} [dim]{self.value:5.2f}[/dim]\n"
                f"{bar[:lvl]}[dim]{bar[lvl:]}[/dim] {self.detail}")


def _stage_glyph(ok: bool) -> str:
    return STATUS_GLYPH["ok"] if ok else STATUS_GLYPH["warn"]


class DashPage(Widget):
    can_focus = True
    """Pipeline overview + type-to-talk. Keys: Enter sends, /mute toggles."""

    def compose(self) -> ComposeResult:
        with Horizontal(id="dash-cards"):
            yield MeterCard("MIC", "card-mic")
            yield MeterCard("VAD", "card-vad")
            yield MeterCard("WAKE", "card-wake")
            yield MeterCard("ASR", "card-asr")
            yield MeterCard("TTS", "card-tts")
        yield Static("", id="pipe-row")
        with Horizontal(id="speak-bar"):
            yield Input(placeholder="type to talk · enter sends",
                        id="speak-input")

    def on_mount(self) -> None:
        # ambient ~18k RMS: scale the mic meter so speech is visible
        self._rms_hist: deque = deque(maxlen=24)
        self.set_interval(0.5, self._poll)

    def _poll(self) -> None:
        stats = safe(ENGINE.stats, None)
        offline = stats is None
        health = safe(ENGINE.health, None)
        running = bool(health.get("running")) if health else False
        head = (f"{STATUS_GLYPH['err']} engine offline (:8760)" if offline
                else f"{STATUS_GLYPH['ok']} pipeline "
                     f"{'running' if running else 'idle'}")
        if offline:
            for cid in ("card-mic", "card-vad", "card-wake", "card-asr",
                        "card-tts"):
                self.query_one(f"#{cid}", MeterCard).update_value(0.0, "offline")
            self.query_one("#pipe-row", Static).update(head)
            return

        cap = stats.get("capture", {})
        vad = stats.get("vad", {})
        wake = stats.get("wake", {})
        asr = stats.get("live_asr", {})
        rms = float(cap.get("rms", 0.0) or 0.0)
        self._rms_hist.append(rms)
        ambient = max(self._rms_hist) or 1.0

        self.query_one("#card-mic", MeterCard).update_value(
            min(1.0, rms / max(ambient, 1e-6)),
            f"{cap.get('device_label') or cap.get('device') or '?'} "
            f"{cap.get('chunks_per_sec', 0):.0f}c/s")
        self.query_one("#card-vad", MeterCard).update_value(
            float(vad.get("confidence", 0.0) or 0.0),
            "speaking" if vad.get("is_speaking") else "silence")
        wake_scores = wake.get("last_scores") or {}
        top = max(wake_scores.values()) if wake_scores else 0.0
        self.query_one("#card-wake", MeterCard).update_value(
            min(1.0, float(top or 0.0)),
            f"{wake.get('mode', '?')}·{wake.get('consecutive_frames', 0)}")
        self.query_one("#card-asr", MeterCard).update_value(
            1.0 if asr.get("active") else 0.0,
            (asr.get("last_partial") or "—")[:18])
        tts_on = safe(ENGINE.tts_playing, False)
        worker = stats.get("worker_speaking")
        self.query_one("#card-tts", MeterCard).update_value(
            1.0 if tts_on else 0.0,
            f"worker:{worker}" if worker else ("speaking" if tts_on
                                               else "idle"))

        persona = stats.get("last_wake_persona") or "—"
        self.query_one("#pipe-row", Static).update(
            f"{head}  ·  persona {persona}  ·  post_wake "
            f"{stats.get('post_wake') or '—'}")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "speak-input":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        try:
            ENGINE.chat(text, speak=True, wait=False)
        except EngineOffline:
            self.query_one("#pipe-row", Static).update(
                f"{STATUS_GLYPH['err']} send failed — engine offline")
