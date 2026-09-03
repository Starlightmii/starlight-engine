"""F1 Dashboard — v1's classic dashboard, rebuilt in Textual.

The look Starlight approved in v1 (09372c1):
  · pipeline chips MIC → WAKE → VERIFY → ASR → LLM → TTS → SPEAK
    (active = filled chip, dead = dim)
  · listening state ring ◔◑◒◓ with state machine text
  · RMS + per-persona wake bars with REAL thresholds, █░ style
  · live ASR partial inline
  · event bus with icons (🔔 🔐 🎙 🧠 🔊 …), newest first
  · speak bar (type-to-talk)

All data via EngineClient; offline degrades to dim placeholders.
"""
from __future__ import annotations

from collections import deque

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Input, Static

from ..engine import ENGINE, EngineOffline, safe
from .. import theme

ARCS = ["◔", "◑", "◒", "◓"]  # v1 state ring
EVENT_ICON = {"WakeDetected": "🔔", "SpeakerVerified": "🔐",
              "ASRCompleted": "🎧", "ASRPartial": "🎙", "LLMStarted": "🧠",
              "TTSStarted": "🔊", "TTSFinished": "✅",
              "VoiceLoopComplete": "🔄", "ConfigChanged": "⚙",
              "ChatText": "💬", "ASRHealthMiss": "⚠",
              "VoiceLoopError": "✗", "MicDeviceChanged": "🎚",
              "WakeTimeout": "💤", "BargeIn": "✋",
              "TTSSentencePlayed": "🎵"}
WAKE_MODELS = ("moonlight", "zero_two")


def _chip(label: str, active: bool) -> str:
    """Pipeline stage chip — v1: filled when live, dim when dead."""
    color = theme.MOONLIGHT if active else theme.DIM
    mark = "●" if active else "○"
    return f"[{color}]{mark} {label}[/{color}]"


def _stage_ok(stage: str, stats: dict, mode: str, tts: bool) -> bool:
    """Mirror v1's pipeline_flow stage health."""
    wake = stats.get("wake") or {}
    scores = wake.get("last_scores") or {}
    thr = (wake.get("threshold") or {})
    if stage == "MIC":
        return True
    if stage == "WAKE":
        return bool(wake)
    if stage == "VERIFY":
        return bool(scores.get("speaker") or stats.get("verifier"))
    if stage == "ASR":
        return bool(stats.get("live_asr", {}).get("active")
                    or stats.get("live_asr", {}).get("last_partial"))
    if stage.startswith("LLM"):
        return mode != "local" or bool(stats.get("llm_local"))
    if stage == "TTS":
        return tts or bool(stats.get("worker_speaking"))
    return tts or bool(stats.get("worker_speaking"))


class ListenPanel(Widget):
    """State ring + RMS bar + wake bars + ASR partial — v1 MIC & WAKE panel."""

    can_focus = False

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._rms_hist: deque = deque(maxlen=24)
        self._render_body = "connecting…"

    def set_body(self, body: str) -> None:
        self._render_body = body
        self.refresh()

    def render(self) -> str:
        return self._render_body


class EventFeed(Static):
    """v1's event bus with icons, newest first."""

    def feed_lines(self, evs: list[dict]) -> str:
        self.update(self._fmt_feed(evs))
        return ""

    def _fmt_feed(self, evs: list[dict]) -> str:
        if not evs:
            return f"[{theme.DIM}]  (waiting for events…)[/{theme.DIM}]"
        out = [f"  [{theme.DIM}]BUS[/] [{theme.MUTED}]{len(evs)} recent"
               f"[/{theme.MUTED}]"]
        for e in reversed(evs[-9:]):
            name = e.get("event", "?")
            icon = EVENT_ICON.get(name, "·")
            data = e.get("data") or {}
            summary = ""
            for k in ("persona", "text", "error", "misses",
                      "confidence", "device"):
                if k in data:
                    summary = f"{k}={str(data[k])[:22]}"
                    break
            col = (theme.FAILED if name in ("VoiceLoopError", "ASRHealthMiss")
                   else theme.HEALTHY if name in ("TTSFinished",
                                                  "VoiceLoopComplete")
                   else theme.MUTED)
            # age: newest last in evs; walking reversed so index 0 = newest
            out.append(f"  {icon} [{col}]{name:<18}[/{col}] "
                       f"[{theme.DIM}]{summary}[/{theme.DIM}]")
        return "\n".join(out)


class DashPage(Widget):
    can_focus = True
    """Pipeline overview + type-to-talk. Keys: Enter sends, /mute toggles."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._rms_hist: deque = deque(maxlen=24)

    def compose(self) -> ComposeResult:
        with Vertical(id="dash-grid"):
            yield Static("", id="pipe-row")
            with Horizontal(id="dash-panels"):
                yield ListenPanel(id="listen-panel")
                yield EventFeed("", id="event-feed")
            with Horizontal(id="speak-bar"):
                yield Input(placeholder="type to talk · enter sends",
                            id="speak-input")

    def on_mount(self) -> None:
        self.set_interval(0.5, self._poll)

    def _poll(self) -> None:
        stats = safe(ENGINE.stats, None)
        health = safe(ENGINE.health, None)
        running = bool(health.get("running")) if health else False
        evs = (safe(ENGINE.events, {}) or {}).get("events") or []
        self.query_one("#event-feed", EventFeed).feed_lines(evs)

        if stats is None:
            self.query_one("#listen-panel", ListenPanel).set_body(
                f"[{theme.STATUS_GLYPH['err']}] engine offline (:8760)\n\n"
                f"[{theme.DIM}]start it:[/{theme.DIM}]\n"
                f"  systemctl --user start starlight-voice-loop\n\n"
                f"[{theme.DIM}]or open[/] [b]6 Doctor[/] [{theme.DIM}]to "
                f"diagnose[/{theme.DIM}]")
            self.query_one("#pipe-row", Static).update(
                f"[{theme.DIM}]" + "  ·  ".join(
                    _chip(s, False) for s in
                    ("MIC", "WAKE", "VERIFY", "ASR", "LLM", "TTS", "SPEAK"))
                + f"[/{theme.DIM}]")
            return

        mode = (stats.get("llm_mode")
                or __import__("os").environ.get("STARLIGHT_VOICE_MODE", "both"))
        cap = stats.get("capture", {})
        vad = stats.get("vad", {})
        wake = stats.get("wake", {})
        asr = stats.get("live_asr", {})
        bi = stats.get("barge_in") or {}
        cb = stats.get("command_buffer") or {}
        rms = float(cap.get("rms", 0.0) or 0.0)
        self._rms_hist.append(rms)
        ambient = max(self._rms_hist) or 1.0
        tts = safe(ENGINE.tts_playing, False)

        # ── pipeline chips (v1 flow) ────────────────────────────────
        llm_label = "LLM " + {"local": "LOCAL", "omni": "OMNI",
                              "both": "BOTH"}.get(mode, "BOTH")
        stages = [("MIC", True), ("WAKE", bool(wake)),
                  ("VERIFY", _stage_ok("VERIFY", stats, mode, tts)),
                  ("ASR", bool(asr.get("active") or asr.get("last_partial"))),
                  (llm_label, _stage_ok("LLM", stats, mode, tts)),
                  ("TTS", _stage_ok("TTS", stats, mode, tts)),
                  ("SPEAK", _stage_ok("SPEAK", stats, mode, tts))]
        pipe = "  ".join(_chip(lbl, ok) for lbl, ok in stages)
        persona = stats.get("last_wake_persona") or "—"
        self.query_one("#pipe-row", Static).update(
            f"  {pipe}  [{theme.DIM}]·[/] [{theme.ACCENT}]persona "
            f"{persona}[/{theme.ACCENT}]")

        # ── listening state machine (v1 ring) ───────────────────────
        if stats.get("worker_speaking"):
            state, col = f"WORKER {stats['worker_speaking']}", theme.ACCENT
        elif bi.get("is_playing"):
            state, col = "SPEAKING", theme.HEALTHY
        elif cb.get("recording") and (cb.get("buffer_samples", 0) > 8000):
            state, col = "RECORDING", theme.ZERO_TWO
        elif float(vad.get("confidence", 0) or 0) > 0.5:
            state, col = "HEARING YOU", theme.WAITING
        else:
            state, col = "LISTENING", theme.MOONLIGHT
        ring = ARCS[min(3, len(self._rms_hist) % 4)]

        # ── RMS bar (ambient-scaled, v1 semantics) ──────────────────
        rms_norm = min(rms / max(ambient, 1e-6), 1.0)
        rms_col = (theme.FAILED if rms_norm > 0.85
                   else theme.HEALTHY if rms_norm > 0.25 else theme.WAITING)
        rms_vad = float(vad.get("confidence", 0) or 0)

        # ── wake bars with real thresholds ──────────────────────────
        scores = wake.get("last_scores") or {}
        thr = wake.get("threshold") or {}
        wake_rows = []
        for name in WAKE_MODELS:
            sc = float(scores.get(name, 0) or 0)
            th = float(thr.get(name, 0.3))
            c = (theme.HEALTHY if sc >= th
                 else theme.WAITING if sc > th * 0.5 else theme.DIM)
            name_col = (theme.MOONLIGHT if name == "moonlight"
                        else theme.ZERO_TWO)
            wake_rows.append(f"  [{name_col}]{name:<11}[/{name_col}] "
                             + theme.bar(min(sc, 1.0), 18, c)
                             + f" [{c}]{sc:.2f}[/{c}]"
                             f" [{theme.DIM}]/ {th:.2f}[/{theme.DIM}]")

        partial = (asr.get("last_partial") or "").strip()
        asr_line = ""
        if partial:
            asr_line = (f"\n  🎙 [{theme.ACCENT} italic]{partial[:44]}"
                        f"[/{theme.ACCENT} italic]")

        # v1 sparkline: last 24 RMS samples as block wave
        blocks = "▁▂▃▄▅▆▇█"
        spark = "".join(blocks[min(7, int(v / max(ambient, 1e-6) * 7))]
                        for v in self._rms_hist)
        dev = cap.get("device_label") or f"dev {cap.get('device', '?')}"
        ver = (stats.get("verifier") or {}).get("enabled")
        ver = "on" if ver else "off"
        body = "\n".join([
            f"  [{col} bold]{ring} {state}[/{col} bold]",
            f"  [{theme.DIM}]mic {dev} · wake {wake.get('mode', '?')}"
            f" · verify {ver}[/{theme.DIM}]",
            "",
            "  " + theme.bar(rms_norm, 26, rms_col)
            + f"  [{theme.MUTED}]{rms:.3f}  vad {rms_vad:.2f}"
            f"[/{theme.MUTED}]",
            f"  [{theme.DIM}]{spark}[/{theme.DIM}]",
            "",
            *wake_rows,
            asr_line,
        ])
        self.query_one("#listen-panel", ListenPanel).set_body(body)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "speak-input":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        try:
            ENGINE.chat(text, speak=True, wait=False)
            self.query_one("#event-feed", EventFeed).update(
                f"  💬 [{theme.HEALTHY}]sent to qiqi[/{theme.HEALTHY}] "
                f"[{theme.DIM}]— she's answering…[/{theme.DIM}]")
        except EngineOffline:
            self.query_one("#event-feed", EventFeed).update(
                f"  [{theme.STATUS_GLYPH['err']}] send failed — "
                f"engine offline")

