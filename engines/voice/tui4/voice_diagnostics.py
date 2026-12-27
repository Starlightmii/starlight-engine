"""Audio-only diagnostics from the cached voice endpoint (never /perf)."""
from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Mapping
from typing import NamedTuple

from rich.text import Text
from textual.widget import Widget


ENDPOINT = "/voice/diagnostics"
TIMINGS = (
    ("capture_ms", "capture"),
    ("endpoint_ms", "endpoint wait"),
    ("asr_ms", "ASR finalize"),
    ("first_reply_ms", "first reply"),
    ("first_audio_out_ms", "audio queued"),
    ("end_to_end_ms", "command→complete"),
)
_LEVEL = {"info": "info", "warn": "warn", "warning": "warn",
          "error": "error", "critical": "error"}


class Alert(NamedTuple):
    level: str
    key: str
    message: str
    ts: float


def _map(value) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _number(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        if math.isfinite(v) and v >= 0:
            return v
    return None


def _clean(value, limit=96) -> str:
    # Keep remotely provided error text out of Rich markup and remove
    # controls; these surfaces should never show transcripts or raw audio.
    return " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ",
                           value[:limit * 2]).split())[:limit] if isinstance(value, str) else ""


def _ms(value) -> str:
    n = _number(value)
    if n is None:
        return "—"
    return f"{n:,.0f} ms" if n >= 10 else f"{n:.1f} ms"


def _state(value, yes, no) -> str:
    return yes if value is True else no if value is False else "—"


def _when(ts, now) -> str:
    stamp = _number(ts)
    if not stamp:
        return "time unavailable"
    age = max(0, now - stamp)
    return "just now" if age < 2 else f"{age:.0f}s ago" if age < 90 else f"{age / 60:.0f}m ago" if age < 3600 else f"{age / 3600:.0f}h ago"


def cached_payload(store=None) -> Mapping | None:
    if store is None:
        from .store import STORE
        store = STORE
    value = store.get("voice_diagnostics")
    if not isinstance(value, Mapping) or store.age("voice_diagnostics") > 12 or store.get("core_up") is False:
        return None
    return value


def alerts(payload) -> list[Alert]:
    rows = _map(payload).get("alerts")
    if not isinstance(rows, list):
        return []
    out: list[Alert] = []
    seen = set()
    for item in rows[:128]:
        row = _map(item)
        key, msg = _clean(row.get("key"), 40), _clean(row.get("message"), 160)
        ts = _number(row.get("ts"))
        level = _LEVEL.get(_clean(row.get("level"), 12).lower())
        if not level or not msg or not ts or (key, ts) in seen:
            continue
        out.append(Alert(level, key or "voice", msg, ts))
        seen.add((key, ts))
    return sorted(out, key=lambda a: a.ts, reverse=True)[:40]


def diagnostic_lines(payload, now=None) -> list[str]:
    if payload is None:
        return ["Audio timing telemetry unavailable", "Waiting for the voice engine’s audio diagnostics."]
    root = _map(payload)
    latest = _map(root.get("latest"))
    stage = _map(latest.get("stage_ms"))
    vad, mic, asr = (_map(root.get(key)) for key in ("vad", "input", "asr"))
    when = _when(latest.get("ts"), time.time() if now is None else now)
    outcome = _clean(latest.get("outcome"), 28).replace("_", " ")
    end = _clean(latest.get("capture_end_reason"), 36).replace("_", " ")
    backend = _clean(asr.get("backend"), 28) or "—"
    stream = _state(asr.get("streaming"), "streaming", "batch")
    route = _clean(latest.get("asr_source"), 16).replace("_", " ")
    threshold = _number(vad.get("threshold"))
    rms, peak = _number(mic.get("rms")), _number(mic.get("peak"))
    levels = " · ".join(f"{key} {value:.4f}" if value is not None else f"{key} —"
                        for key, value in (("RMS", rms), ("peak", peak)))
    if mic.get("muted"):
        levels = ("Input device active · assistant input paused"
                  if mic.get("capture_active") else "Assistant input paused")
    signals = [
        ("Mic paused" if mic.get("muted") else
         f"Mic {_state(mic.get('capture_active'), 'capturing', 'idle')}") +
        f" · ASR {backend} ({stream})" + (f" · last {route}" if route else ""),
        f"VAD {_state(vad.get('enabled'), 'on', 'off')} · threshold {threshold:g}" if threshold is not None
        else f"VAD {_state(vad.get('enabled'), 'on', 'off')} · threshold —",
        f"silence {_ms(vad.get('silence_ms'))} · frame {_ms(vad.get('mean_frame_ms'))}",
        levels,
    ]
    if not latest:
        return ["No audio turn measured yet", signals[0], " · ".join(signals[1:3]), levels]
    timing = [f"{label} {_ms(stage.get(key))}" for key, label in TIMINGS]
    suffix = " · ".join(filter(None, (outcome, end)))
    return [f"Last audio turn · {when}" + (f" · {suffix}" if suffix else ""),
            " · ".join(timing[:3]), " · ".join(timing[3:]),
            signals[0], " · ".join(signals[1:3]), levels]


def notice_items(payload):
    """Normalize the engine's bounded incident history for the existing drawer."""
    from .drawer import Notice
    return [Notice(row.level, row.ts, "Voice · " + row.key.replace("_", " "),
                   row.message) for row in alerts(payload)]


class VoiceTimingPanel(Widget):
    DEFAULT_CSS = """
    VoiceTimingPanel { height: auto; padding: 0 1; }
    """

    def refresh_reading(self) -> None:
        # The panel grows from unavailable to idle to a completed turn.
        # Only a change of shape requires a full layout at meter cadence.
        payload = cached_payload()
        self.display = os.environ.get("TUI4_FROZEN") != "1" or payload is not None
        shape = (payload is not None, bool(_map(_map(payload).get("latest"))))
        self.refresh(layout=shape != getattr(self, "_reading_shape", None))
        self._reading_shape = shape

    def render(self) -> Text:
        from .power import input_block
        from .store import STORE
        payload = cached_payload()
        if payload:
            stats = STORE.get("stats") or {}
            if stats and STORE.sample_age("stats") <= 6:
                block = input_block(stats)
                if block:
                    payload = dict(payload, input=dict(_map(payload.get("input")), muted=True))
        lines = diagnostic_lines(payload)
        if self.id == "mic-voice-diagnostics" and self.app.has_class("short"):
            # Compact Mic Lab reserves three rows (two on tiny screens).
            # Keep current input state visible alongside the last timing.
            if len(lines) == 6:
                lines = [f"{lines[3]} · {lines[0]}", lines[1], lines[2]]
            elif len(lines) == 4:
                lines = [lines[1], lines[0], lines[2]]
            if self.app.has_class("tiny"):
                lines = lines[:2]
        return Text("\n".join(lines), no_wrap=True, overflow="ellipsis")


class DashboardVoiceAlerts(Widget):
    """One compact headline plus access to the full N notification drawer."""
    DEFAULT_CSS = """
    DashboardVoiceAlerts { height: 1; margin: 0 1; }
    """
    def render(self) -> Text:
        payload = cached_payload()
        incidents = alerts(payload)
        text = Text(no_wrap=True, overflow="ellipsis")
        if not incidents:
            text.append("Voice notifications [N] · " +
                        ("telemetry unavailable" if payload is None else "no recent alerts"), style="dim")
            return text
        row = incidents[0]
        text.append(f"Voice notifications [N] · {len(incidents)} · ", style="bold")
        from .theme import shell_pal
        color = shell_pal(self.app)[{"error": "rose", "warn": "amber"}.get(row.level, "cyan")]
        text.append(f"{row.level.upper()} ", style=f"bold {color}")
        text.append(row.message)
        text.append(" · " + _when(row.ts, time.time()), style="dim")
        return text

    def on_click(self) -> None:
        self.app.action_notifications()
