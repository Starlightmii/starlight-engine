"""Live voice dashboard using the shell's shared telemetry store."""
from __future__ import annotations

import math
import os
import time
from collections import deque
from dataclasses import replace
from contextlib import suppress

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Input, RichLog, Sparkline, Static

from ..composer import Composer
from ..spectrum import Analyzer, BANDS, RETRY_STATES, SpectrumPanel
from ...ui_data import FFT_FPS, SpectrumFeed
from ..engine import ENGINE
from .. import gpu_split
from ..core import BrailleCore
from ..lightfield import NAMES, Reading
from ..store import STORE, alternate_route, port_measurement, service_port_state, service_ports
from .. import theme
from .. import widgets
from ..kitwidgets import (KV, CommandInput, LevelMeter, OrbCaption,
                          PipelineStrip,
                          StateOrb, StatTile,
                          TurnWaterfall, VramBar, pal)
from ..persona import PERSONA
from .. import activity_view


def _frozen() -> bool:
    """TUI4_FROZEN=1 — the snapshot gate. Frozen frames must not
    read live machine state (the host GPU changes every second)."""
    return os.environ.get("TUI4_FROZEN") == "1"


def _f(v, default=0.0) -> float:
    """Coerce a /stats value to float, falling back on None/garbage.
    Stats dicts are internal but values arrive over HTTP as JSON — one
    shared lenient reader instead of bare float() at every call site."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


# ROUND-3 (Moonlight spec A): single-cell glyphs replace double-width emoji —
# wide icons pushed the 18-col name column right by one cell (len() pads by
# characters, not cells), ragging every EventFeed row after a wide icon.
EVENT_ICON = {
    "WakeDetected": "✷",       # wake family (single-cell)
    "SpeakerVerified": "✦",     # verify family
    "ASRCompleted": "⌇",      # asr family (single-cell)
    "ASRPartial": "⌇",
    "LLMStarted": "✧",         # llm family
    "TTSStarted": "♪",         # tts family
    "TTSFinished": "·",
    "VoiceLoopComplete": "·",
    "ClapWake": "✶",           # wake family (single-cell)
    "SpeechDetected": "⌇",     # asr family
    "CommandReady": "⌘",       # command awaiting input
    "ASRTimeout": "⧗",         # hourglass - timeout/waiting
    "SilenceDetected": "☾",    # crescent moon - silence/peace
    "ASRHealthMiss": "▲",      # warning - health check missed
    "VoiceLoopError": "✹",     # burst - error state
    "WakeTimeout": "◔",        # clock - wake timeout
    # ASR-WAKE (2026-10-17): an utterance that reached the model but
    # contained no configured wake word — she stayed quiet on purpose.
    "WakeMiss": "∅",
}


def _num_ms(ms) -> tuple[str, str]:
    """Latency split for StatTile: `1.2` + `s` / `44` + `ms`, or ('—','')."""
    if not isinstance(ms, (int, float)) or ms <= 0:
        return ("—", "")
    if ms < 1000:
        return (f"{ms:.0f}", "ms")
    return (f"{ms / 1000:.1f}", "s")


def _fmt_e2e(ms) -> str:
    """Design number format: `1.2 s` / `967 ms` (space before the unit).
    Shared lenient reader for the chat latency chips (chat.py imports)."""
    if not isinstance(ms, (int, float)) or ms <= 0:
        return "—"
    return f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.0f} ms"


def _mode_persisted() -> str:
    """Persisted LLM mode — the file realtime_voice.get_mode() and the F5
    `_mode()` read (state dir; /tmp is wiped on boot). 'omni' is the
    engine default. Frozen snapshots keep the canned 'both' so the page
    goldens stay mode-independent. The STARLIGHT_VOICE_MODE env var this
    replaces is set nowhere in the repo."""
    if os.environ.get("TUI4_FROZEN") == "1":
        return "both"
    try:
        with open(os.path.expanduser(
                "~/.local/state/starlight/voice_mode")) as f:
            return f.read().strip() or "omni"
    except OSError:
        return "omni"


def _new_turns(evs: list[dict], seen_ts: float):
    """(ttft_ms, e2e_ms) for each VoiceLoopComplete the caller has not
    consumed yet, plus the newest consumed timestamp. The store keeps only
    rolling averages; the tiles want the per-turn series. Deduped by event
    timestamp (restart-safe)."""
    turns: list[tuple] = []
    newest = seen_ts
    for e in evs:
        if e.get("event") != "VoiceLoopComplete":
            continue
        ts = _f(e.get("timestamp"))
        if ts <= seen_ts:
            continue
        d = e.get("data") or {}
        sm = d.get("stage_ms")
        ttft = sm.get("llm_ttft_ms") if isinstance(sm, dict) else None
        e2e = d.get("latency")
        turns.append((
            float(ttft) if isinstance(ttft, (int, float)) else None,
            float(e2e) * 1000.0 if isinstance(e2e, (int, float)) else None,
        ))
        newest = max(newest, ts)
    return turns, newest


def _new_asr(evs: list[dict], seen_ts: float):
    """Final ASR stage latencies (stage_ms.asr_ms) for each new
    VoiceLoopComplete — the ASR FINAL tile's own series (the ttft/e2e
    deques cover the other two)."""
    vals: list[float] = []
    newest = seen_ts
    for e in evs:
        if e.get("event") != "VoiceLoopComplete":
            continue
        ts = _f(e.get("timestamp"))
        if ts <= seen_ts:
            continue
        sm = (e.get("data") or {}).get("stage_ms")
        v = sm.get("asr_ms") if isinstance(sm, dict) else None
        if isinstance(v, (int, float)) and v > 0:
            vals.append(float(v))
        newest = max(newest, ts)
    return vals, newest


# the caption state → the orb's shape vocabulary (kit screens4.py)
_ORB_SHAPE = {
    "listening": "listening",
    "recording": "listening",
    "hearing": "listening",     # your voice on the mic
    "transcribing": "thinking",  # the ASR is working on it
    "thinking": "thinking",
    "speaking": "speaking",
    "wake": "wake",
    "error": "error",
    "offline": "idle",
    "idle": "idle",
}


def _persona() -> str:
    """The persona the shell shows — the engine's active persona, falling
    back to the local persona engine when the engine is offline. The card
    title and the caption MUST agree with the header."""
    return str(STORE.get("persona") or PERSONA.current.key)


def _aec_label(aec: dict) -> str:
    mode = aec.get("mode")
    if aec.get("enabled") is False or mode == "none":
        return "off"
    if aec.get("reference_state") in ("waiting_reference","stale_reference","frame_mismatch","processing_failed"):
        return "no ref"
    if aec.get("reference_state") == "reference_unmatched":
        return "no match"
    return mode or "—"


def _aec_barge(stats: dict) -> str:
    """Echo-canceller mode + barge-in interrupts this session — room
    telemetry the dash fetched but never surfaced before."""
    aec = stats.get("aec") or {}
    bi = stats.get("barge_in") or {}
    # the row key already says "aec" — the value must not repeat it
    aec_seg = _aec_label(aec)
    n = bi.get("interrupt_count")
    enabled = bi.get("enabled")
    if not isinstance(enabled, bool):
        enabled = isinstance(n, (int, float)) and int(n) > 0
    n_seg = "barge-in on" if enabled else "barge-in off"
    return f"{aec_seg} · {n_seg}"


def _fmt_up(s) -> str:
    """Engine session uptime — 2h14m / 45m / 12s / —."""
    try:
        s = int(s)
    except (TypeError, ValueError):
        return "—"
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m"
    return f"{s}s"


def _llm_model(stats: dict) -> str:
    """Use the running task's route or the configured next-turn route."""
    data=stats.get("activity") or {}
    provider=data.get("configured_provider") or data.get("provider") or {}
    task=activity_view.active(data)
    if task:
        return str(task.get("display_model") or task.get("model") or "Task model not reported")[:48]
    if data.get("provider_stale"):
        return "Model configuration stale"
    if provider.get("display_model") or provider.get("model"):
        return str(provider.get("display_model") or provider["model"])[:48]
    if provider.get("provider")=="local":
        return "Detecting model…" if provider.get("state")=="detecting" else "Local model unavailable"
    return "Configured model not reported"


def _last_exchange(evs: list[dict]) -> tuple[str, str]:
    """A new utterance must not inherit the previous response."""
    you = reply = ""
    for event in evs:
        name = event.get("event")
        data = event.get("data") or {}
        if not isinstance(data, dict):
            continue
        if name in ("ASRCompleted", "CommandReady", "ChatText"):
            line = data.get("transcript") or data.get("text")
            if line:
                you, reply = str(line), ""
        elif name == "ReplyText":
            reply = str(data.get("text") or data.get("response") or reply)
        elif name == "VoiceLoopComplete":
            if data.get("transcript") and data["transcript"] != you:
                reply = ""
            you = str(data.get("transcript") or you)
            reply = str(data.get("response") or data.get("text") or reply)
        elif name == "VoiceLoopError":
            reply = "Reply interrupted. Check F9 for details."
    return you, reply


class Exchange(Widget):
    """Reserve room for both speakers, even on a long turn."""

    def present(self, persona, you, reply, partial, status):
        content = (persona, you, reply, partial, status)
        if getattr(self, "_exchange", None) != content:
            self._exchange = content
            self.refresh()

    def render(self):
        p = pal(self.app)
        persona, you, reply, partial, status = getattr(
            self, "_exchange", ("Assistant", "", "", "", "Connecting…"))
        width, height = max(1, self.size.width), max(2, self.size.height)
        voice = self.app.has_class("voice-view")
        out = Text(no_wrap=True, overflow="crop", justify="center" if voice else "left")
        stacked = height >= 7
        gap = 2 if height >= 10 else int(height >= 5)

        def message(name, line, key, limit, tail=False):
            label = name.upper() + "  "
            body = Text(" ".join(str(line or "—").split())[:3000], style=p["text"])
            if not stacked:
                body = Text(label, style="bold " + p[key]) + body
            else:
                out.append("● " if key != "muted" else "○ ", style=p[key])
                out.append(label + "\n", style="bold " + p[key])
                limit -= 1
            rows = body.wrap(self.app.console, width, overflow="fold")
            if len(rows) > limit:
                if tail:
                    rows = rows[-limit:]
                else:
                    rows = rows[:limit]
                    rows[-1].truncate(max(1, width-1))
                    rows[-1].append("…", style=p["muted"])
            out.append_text(Text("\n").join(rows))
            return len(rows) + int(stacked)

        if not (partial or you or reply):
            welcome = Text("○  " + status, style=p["text"])
            welcome.truncate(width, overflow="ellipsis")
            out.append("\n" * max(0, (height - 3) // 2))
            out.append_text(welcome)
            if height >= 3:
                out.append("\n\n" if height >= 4 else "\n")
                hints = Text()
                for key, action in (("/", "Type"), ("F2", "Chat"), ("F9", "Activity"), ("F11", "Power")):
                    if hints.cell_len + len(key) + len(action) + (5 if hints else 3) > width:
                        break
                    if hints:
                        hints.append("  ")
                    hints.append(" " + key + " ", style="bold " + p["cyan"] + " on " + p["panel"])
                    hints.append(" " + action, style=p["muted"])
                out.append_text(hints)
            return out
        if voice and partial:
            message("You · live", partial, "cyan", height, True)
            return out
        used = message("You · live" if partial else "You", partial or you,
                       "cyan", max(1, (height-gap)//2), bool(partial))
        out.append("\n" * (1+gap))
        if reply and not partial:
            message(persona.replace("_", " "), reply, "pink", height-gap-used)
        else:
            message("Status", status, "muted", height-gap-used)
        return out


def _turn_rows(evs: list[dict], n: int = 6,
               total: int | float | None = None) -> list[dict]:
    """Kit TurnWaterfall rows: `{n, heard, asr, llm, tts, audio}` per
    VoiceLoopComplete, oldest→newest, straight off the /events ring.
    `n` turns into the session's turn ids when the caller passes the
    store's `turn_count` (ids match the TURNS tile); without it the rows
    keep 1..k. `audio` = the residual after the measured stages — lanes
    must SUM to the end-to-end latency (`bar = end-to-end`), never
    double-count it."""
    rows: list[dict] = []
    for e in evs:
        if e.get("event") != "VoiceLoopComplete":
            continue
        d = e.get("data") or {}
        sm = d.get("stage_ms")
        sm = sm if isinstance(sm, dict) else {}
        e2e = d.get("latency")
        asr = _f(sm.get("asr_ms"))
        llm = _f(sm.get("llm_ttft_ms"))
        tts = _f(sm.get("tts_first_sentence_ms"))
        e2e_ms = float(e2e) * 1000.0 if isinstance(e2e, (int, float)) else 0.0
        rows.append({
            "n": len(rows) + 1,
            "heard": str(d.get("transcript") or d.get("text") or ""),
            "asr": asr,
            "llm": llm,
            "tts": tts,
            "audio": max(e2e_ms - (asr + llm + tts), 0.0),
        })
    rows = rows[-n:]
    if total is not None:
        try:
            base = int(total) - len(rows)
        except (TypeError, ValueError):
            pass
        else:
            for i, r in enumerate(rows):
                r["n"] = max(base + i + 1, i + 1)
    # a row carrying zero of everything is noise, drop it
    return [r for r in rows
            if any((r.get(k) or 0) > 0
                   for k in ("asr", "llm", "tts", "audio"))]


def _perf_turn_rows(turns: list | None, n: int = 6,
                    total: int | float | None = None) -> list[dict]:
    """The same rows from the engine's OWN turn log (/perf).

    The waterfall answers "where did each reply's time go" — that is the
    engine's turn record, not the conversation ring. The ring only holds
    the exchanges (and a voice-path turn arrives there as a completion
    with no reply), so reading the waterfall from the ring would mix
    the two views. The ring stays the fallback when /perf is unavailable.
    """
    rows: list[dict] = []
    for t in (turns or [])[-n:]:
        if not isinstance(t, dict):
            continue
        sm = t.get("stage_ms")
        sm = sm if isinstance(sm, dict) else {}
        asr = _f(sm.get("asr_ms"))
        llm = _f(sm.get("llm_ttft_ms"))
        tts = _f(sm.get("tts_first_sentence_ms"))
        total_ms = _f(t.get("total_ms"))
        rows.append({
            "n": len(rows) + 1,
            "heard": str(t.get("transcript") or ""),
            "asr": asr, "llm": llm, "tts": tts,
            "audio": max(total_ms - (asr + llm + tts), 0.0),
        })
    rows = rows[-n:]
    if total is not None:
        try:
            base = int(total) - len(rows)
        except (TypeError, ValueError):
            pass
        else:
            for i, r in enumerate(rows):
                r["n"] = max(base + i + 1, i + 1)
    return [r for r in rows
            if any((r.get(k) or 0) > 0
                   for k in ("asr", "llm", "tts", "audio"))]


_SUMMARY_KEYS = ("text", "transcript", "response", "word", "chars",
                 "persona", "error", "misses", "confidence", "score",
                 "device", "latency")


def _event_summary(data: dict) -> str:
    """First meaningful payload field for a feed row: real values
    (transcript/response/word/chars) outrank generic ones, latency is the
    fallback — the old tuple dropped every turn-carrying field, so
    VoiceLoopComplete rows rendered name-only."""
    for k in _SUMMARY_KEYS:
        if k in data:
            return f"{k}={str(data[k])[:22]}"
    return ""


class EventFeed(RichLog):
    """v1's event bus with icons → RichLog scrollback (RESEARCH §2.4).

    Chronological (oldest top, newest bottom, tail kept in view via
    scroll_end). The dash hides it now (chat owns the feed card), but it
    keeps collecting: live_check and the chat wave read its history.
    """

    def __init__(self, **kw) -> None:
        super().__init__(markup=True, highlight=False, wrap=False,
                         max_lines=400, **kw)
        # fingerprint ring ≥ engine's 50-entry /events ring — required by
        # new_events for the live engine's id-less events (dash had the
        # P8.7 parity bug: no `seen` ⇒ every id-less event dropped, feed
        # empty forever)
        self._seen = deque(maxlen=64)
        self._last_id = 0

    can_focus = False  # scrollback feed is view-only; Tab must reach speak bar

    def feed_lines(self, evs: list[dict]) -> None:
        # P8.7: shared id-dedupe (restart-safe) with chat — one code path.
        # Imported here, not at module top: chat imports `_f` from this
        # module, so a top-level import would be a circular-import cycle.
        from .chat import new_events
        fresh, self._last_id = new_events(evs, self._last_id, self._seen)
        for e in fresh:
            self._write_event(e)

    # severity by event class — drives the row glyph + tint (P10)
    _SEV = {"ok": ("✓", "HEALTHY"), "info": ("·", "MUTED"),
            "warn": ("!", "WAITING"), "fail": ("✗", "FAILED")}
    _SEV_OF = {"TTSFinished": "ok", "VoiceLoopComplete": "ok",
               "WakeDetected": "info", "SpeakerVerified": "info",
               "SpeechDetected": "info", "CommandReady": "info",
               "ClapWake": "info", "ASRTimeout": "warn",
               "SilenceDetected": "warn", "ASRHealthMiss": "warn",
               "VoiceLoopError": "fail", "kv_resize": "warn",
               "voice_load_alert": "warn", "WakeMiss": "info"}

    def _write_event(self, e: dict) -> None:
        name = e.get("event", "?")
        icon = EVENT_ICON.get(name, "·")
        data = e.get("data") or {}
        summary = _event_summary(data)
        ts = e.get("timestamp") or 0
        try:
            dt = time.time() - float(ts) if ts else None
        except (TypeError, ValueError, OverflowError):
            dt = None
        try:
            ago = ("now" if dt is not None and dt < 5
                   else f"{int(dt):>3d}s" if dt is not None and dt < 60
                   else f"{int(dt) // 60:>3d}m" if dt is not None and dt < 3600
                   else f"{int(dt) // 3600:>3d}h" if dt is not None else "  —")
        except (ValueError, OverflowError):
            ago = "  —"
        sev = self._SEV_OF.get(name, "info")
        gly, col_name = self._SEV[sev]
        col = getattr(theme, col_name)
        line = Text()
        if dt is not None and dt >= 5:
            line.append(f" {ago} ", style=theme.DIM)
        else:
            line.append(" now  ", style=col)
        line.append(f"{gly} {icon} ", style=col)
        # ROUND-3 (Moonlight spec A): pad the name column by CELL length,
        # not len() — future-proof against any wide token in the map.
        _pad = " " * max(0, 18 - cell_len(name))
        line.append(f"{name}{_pad}", style=col)
        line.append(f" {summary}", style=theme.DIM)
        self.write(line)


def _wake_words() -> dict:
    """What she answers to, from the engine (empty when offline)."""
    try:
        stats = STORE.get("stats") or {}
        words = stats.get("wake_words")
        return words if isinstance(words, dict) else {}
    except Exception:
        return {}


def _port_dot(ports: dict, p, loop_up: bool | None = None) -> bool:
    """JSON keys arrive as strings ("8765") — look up both spellings,
    else every dot renders dead while the panels show them alive.

    :8760 is the voice loop's OWN port: the engine cannot probe itself, so
    /stats `ports` has no key for it and it would read dead forever while
    the pipeline is demonstrably running. Its truth is the loop's /health,
    which the store already polls — pass loop_up for that one port."""
    if p == 8760 and loop_up is not None:
        return bool(loop_up)
    return port_measurement(ports, p) is True


# services rail names (kit §3: healthy services are quiet — names only;
# a down service shows its port and the word)
_SERVICE_NAMES = {8760: "voice", 8771: "orchestrator", 8780: "asr",
                  8765: "asr-legacy", 8081: "llm", 20128: "router",
                  9880: "sovits", 9881: "kokoro", 9890: "pocket-tts"}

# The rail lists the services this project ACTUALLY runs (kit goal-01:
# voice · orchestrator · asr · llm · router · sovits). kokoro :9881 and
# pocket-tts :9890 are not part of the stack any more — only gsv-lite
# TTS (:9880) is — so they are not services we report as up or down.
# The full engine port map still lives on F6.
RAIL_PORTS = (8760, 8771, 8780, 8081, 20128, 9880)


class DashPage(Widget):
    can_focus = True
    """Pipeline overview. v toggles the visualizer scope, /mute mutes."""

    BINDINGS = [("v", "toggle_viz", "Spectrum"),
                ("V", "spectrum_mode", "Spectrum history"),
                # the speak bar is NOT focused on arrival (a focused
                # Input eats every printable key — the app's m/n/z and
                # the dash's v were dead). "/" opens the bar; enter
                # sends what it holds, or opens it.
                ("slash", "focus_speak", "Type"),
                ("enter", "speak_enter", "Send")]

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._samples = deque(maxlen=24)
        self._sample_at = None
        self._last_hearing = False
        self._rms_hist: deque = deque(maxlen=24)
        self._vad_hist: deque = deque(maxlen=10)   # recent gate probs
        self._ttft_hist: deque = deque(maxlen=40)   # per-turn LLM TTFT
        self._e2e_hist: deque = deque(maxlen=40)    # per-turn e2e latency
        self._asr_hist: deque = deque(maxlen=40)    # per-turn ASR finals
        self._gpu_hist: deque = deque(maxlen=48)    # gpu util samples
        self._turn_ts = 0.0              # newest consumed VoiceLoopComplete
        self._asr_ts = 0.0               # newest consumed for ASR finals
        self._wake_miss_at = 0.0         # last transcript w/o a wake word
        self._viz = False                # scope is opt-in
        self._spec = None                # SpectrumFeed while viz is on
        self._scope_timer = None
        self._history_view = False
        self._analyzer = Analyzer()
        self._play_t: float | None = None   # playback onset (speak stage)

    def compose(self) -> ComposeResult:
        persona = _persona()
        with Horizontal(id="dash-main"):
            with Vertical(id="orb-card", classes="card") as oc:
                oc.border_title = "Voice link"
                oc.border_subtitle = "F8 captions"
                yield StateOrb(state="offline", level=0., animate=self._anim_ok(), id="orb")
                yield BrailleCore(id="sphere")
                yield OrbCaption("idle", persona, "Waiting for voice telemetry",
                                 "—", "—", id="orb-cap")
            with Vertical(id="dash-side"):
                with Vertical(id="exchange-card", classes="card") as exchange:
                    exchange.border_title = "◌  Conversation"
                    exchange.border_subtitle = "F2 open chat"
                    yield Exchange(id="live-exchange")
                yield SpectrumPanel(id="viz-scope")
                with Horizontal(id="tiles"):
                    yield StatTile("turns", "—", sub="this session ·",
                                   id="tile-turns")
                    yield StatTile("median turn", "—", sub="no turns yet ·",
                                   tone="mint", id="tile-e2e")
                    yield StatTile("ASR final", "—", sub="flush ·",
                                   tone="cyan", id="tile-asr")
                    yield StatTile("first token", "—", sub="", tone="lav",
                                   id="tile-ttft")
                with Horizontal(id="dash-lower"):
                    with Vertical(id="hearing-card", classes="card") as hc:
                        hc.border_title = "∿  Audio input"
                        yield LevelMeter("Mic", 0.0, 0.0, id="meter-mic")
                        yield LevelMeter("Voice", 0.0, 0.0, id="meter-vad")
                        yield KV([("aec", "— · —"), ("verify", "—")],
                                 key_width=7, id="hearing-kv")
                    with Vertical(id="gpu-card", classes="card") as gc:
                        gc.border_title = "▦  GPU memory"
                        yield VramBar([], 1, id="vram-bar")
                        yield Sparkline([], id="gpu-spark",
                                        summary_function=max)
        # the kit's compact layout (80x24): the orb, the last turn and
        # this turn's numbers — the full dash does not fit
        with Horizontal(id="dash-compact"):
            with Vertical(id="compact-orb-card", classes="card") as co:
                co.border_title = "Voice link"
                yield StateOrb(state="offline", level=0., animate=self._anim_ok(), id="compact-orb")
                yield BrailleCore(id="compact-sphere")
            with Vertical(id="compact-side"):
                with Vertical(id="compact-turn", classes="card") as last:
                    last.border_title = "Last exchange"
                    last.border_subtitle = "F2 chat"
                    yield Exchange(id="compact-exchange")
                yield SpectrumPanel(id="compact-spectrum")
                with Vertical(id="compact-stats", classes="card") as stats:
                    stats.border_title = "◷  Session telemetry"
                    yield Static("", id="compact-stats-body")
        with Horizontal(id="session-band"):
            with Vertical(id="assistant-activity-card", classes="card") as ac:
                ac.border_title = "◇  Agent activity"
                ac.border_subtitle = "F9 inspect"
                yield Static(Text("Connecting…"), id="activity-body")
            with Vertical(id="turns-card", classes="card") as tc:
                tc.border_title = "◷  Turn latency"
                tc.border_subtitle = "end to end"
                yield TurnWaterfall([], id="turn-waterfall")
        from ..voice_diagnostics import DashboardVoiceAlerts, cached_payload
        alert_strip = DashboardVoiceAlerts(id="voice-notification-panel")
        # Frozen fixtures with seeded diagnostics still show the strip; an
        # empty frozen frame hides it so the golden stays compact.
        alert_strip.display = self._anim_ok() or cached_payload() is not None
        yield alert_strip
        with Horizontal(id="signal-band"):
            yield PipelineStrip(-1, id="pipeline")
            yield Static(Text(""), id="rail")
        with Composer(id="speak-bar"):
            yield Static("❯", id="voice-prompt")
            yield CommandInput(
                placeholder="Press / to type a message or task",
                id="speak-input")
            yield Static("", id="voice-submit", classes="send-action")
        # hidden — chat owns the feed card (see class docstring)
        yield EventFeed(id="event-feed")

    @staticmethod
    def _anim_ok() -> bool:
        """Freeze visual fixtures without changing live voice states."""
        return os.environ.get("TUI4_FROZEN") != "1"

    def refresh_theme(self):
        self.style_voice()
        for scope in self.query(SpectrumPanel):
            scope.refresh()

    def style_voice(self):
        """Mirror the selected persona and effect on both layouts."""
        persona = _persona()
        shader = getattr(self.app, "voice_shader", "live")
        paused = getattr(self.app, "motion_paused", False)
        key = (persona, shader, paused, self.app.theme)
        if key == getattr(self, "_voice_style", None):
            return
        self._voice_style = key
        self.query_one("#orb-cap").refresh()
        for orb in self.query(StateOrb):
            orb.display = shader != "sphere"
            orb._rose = persona == "zero_two"
            orb.refresh()
        for sphere in self.query(BrailleCore):
            sphere.display = shader == "sphere"
            if sphere.display:
                sphere.resume()
            else:
                sphere.halt()
        for name in ("orb-card", "compact-orb-card"):
            panel = self.query_one("#"+name)
            panel.border_title = pal(self.app)["mark"] + "  Voice link"
            panel.border_subtitle = NAMES[shader] + (" · paused" if paused else "") + "  ·  F10"

    def _present_voice(self, shape, signal, level):
        for orb in self.query(StateOrb):
            orb.state = shape
            if not self.app.motion_paused or shape in ("offline", "idle"):
                orb.level = level
                orb.set_signal(signal)
            else:
                orb.set_signal(replace(signal, levels=orb.signal.levels))
        for sphere in self.query(BrailleCore):
            sphere.feed("hearing" if signal.hearing else
                        "tool" if shape == "thinking" and signal.task_phase == "tool" else
                        {"error": "alert", "wake": "hearing"}.get(shape, shape))
        if self.app.voice_shader != "prism":
            self.query_one("#compact-orb-card").border_subtitle = signal.phase

    def _meter_tick(self):
        """Read cached samples only. Recompute the conversation when speech changes."""
        if (not self.display or self.screen is not self.app.screen or self.app.motion_paused
                or self.app.voice_shader not in ("prism", "live")):
            return
        orb = self.query_one("#orb", StateOrb)
        if orb.state not in ("listening", "thinking", "wake", "speaking"):
            return
        STORE.meter_until = time.monotonic() + .35
        if not STORE.meter_active():
            return
        sample, debug = STORE.voice_sample()
        if sample.t == self._sample_at or not sample.value:
            return
        cap = sample.value.get("capture") or {}
        hearing = (debug.get("vad_gate") or {}).get("is_speech")
        if (self._phase_key(sample.value) != getattr(self, "_last_phase_key", None)
                or cap.get("running") is False
                or (hearing is not None and hearing != self._last_hearing)):
            self._poll()
            self.app.query_one("TopBar").render_from(self.app)
            return
        if cap.get("rms") is None:
            return
        mic = self._record_level(sample.t, _f(cap["rms"]))
        if not self.app.has_class("compact") and not self.app.has_class("voice-view"):
            self._input_meters(sample.value, debug.get("vad_gate") or {})
        signal = orb.signal
        metric = mic if signal.metric == signal.mic else signal.metric
        reading = replace(signal, mic=mic, metric=metric, levels=tuple(self._samples))
        for target in self.query(StateOrb):
            target.set_signal(reading)

    @staticmethod
    def _phase_key(stats):
        task = activity_view.active(stats.get("activity") or {}) or {}
        return (task.get("id"), task.get("phase"), task.get("label"),
                STORE.playing(stats), bool(stats.get("post_wake")))

    @staticmethod
    def _mic_scale(rms):
        """Use the same -60 to 0 dBFS scale for the history, meter and peak."""
        if rms <= 0:
            return 0., "Silent"
        db = 20 * math.log10(rms)
        return max(0., min(1., (db + 60)/60)), f"{db:.0f} dBFS"

    def _record_level(self, stamp, rms):
        level, label = self._mic_scale(rms)
        if stamp != self._sample_at:
            self._samples.append(level)
            self._sample_at = stamp
        return label

    def on_mount(self) -> None:
        from .. import cadence
        self.style_voice()
        if self._anim_ok():
            self.set_interval(.1, self._meter_tick)
        self._timer = self.set_interval(cadence.MS / 1000, self._poll)

    def on_show(self):
        if self._viz:
            self._start_scope()

    def on_hide(self):
        self._stop_scope()

    def on_unmount(self):
        self._stop_scope()

    def reschedule(self, period_s: float) -> None:
        """P8.3: rebuild the poll timer at the new UI cadence."""
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()
        self._timer = self.set_interval(period_s, self._poll)

    def action_toggle_viz(self) -> None:
        self._set_viz(not self._viz, ack=True)

    def action_focus_speak(self) -> None:
        """Open the speak bar (the page holds the focus by default)."""
        with suppress(Exception):
            self.query_one("#speak-input").focus()

    async def action_speak_enter(self) -> None:
        """Enter on the page: send what the bar holds, else open it.

        The bar submits on its own Enter (the Input's own binding) — this
        only runs while the PAGE has the focus.
        """
        with suppress(Exception):
            bar = self.query_one("#speak-input")
            if bar.has_focus:
                return
            if (bar.value or "").strip():
                await bar.action_submit()
            else:
                bar.focus()

    def _spectrum_feed(self):
        # A snapshot must never attach to the user's audio server.
        return None if _frozen() else SpectrumFeed(bars=BANDS, analyzer=True)

    def _start_scope(self):
        if self._scope_timer is not None:
            return
        self._analyzer = Analyzer()
        self._spec = self._spectrum_feed()
        if self._spec is not None:
            self._spec.start()
        self._scope_timer = self.set_interval(1 / FFT_FPS, self._scope_tick)
        self._scope_tick()

    def _stop_scope(self):
        if self._scope_timer is not None:
            self._scope_timer.stop()
            self._scope_timer = None
        if self._spec is not None:
            self._spec.stop(wait=False)
            self._spec = None

    def _scope_tick(self):
        if not self._viz or not self.display or self.app.screen is not self.screen:
            return
        compact = self.app.has_class("compact") and not self.app.has_class("voice-view")
        panel = self.query_one("#compact-spectrum" if compact else "#viz-scope", SpectrumPanel)
        paused = self.app.motion_paused
        if not paused:
            sample = self._spec.snapshot() if self._spec else ("unavailable", 0., ())
            self._analyzer.update(sample, time.monotonic())
        panel.present(self._analyzer.frame, self._history_view, paused)

    def action_spectrum_mode(self):
        if not self._viz:
            self._history_view = True
            self._set_viz(True)
        elif self._analyzer.frame.state in RETRY_STATES:
            self._stop_scope()
            self._start_scope()
        else:
            self._history_view = not self._history_view
            self._scope_tick()

    def _set_viz(self, on: bool, ack: bool = False) -> None:
        """Replace the timing tiles without resizing the orb or opening a mic."""
        self._viz = on
        self.set_class(on, "show-spectrum")
        if on:
            self._start_scope()
        else:
            self._stop_scope()
            self._history_view = False
        self.app._refresh_context()
        if ack:
            self.app.flash("Output spectrum · Shift+V for history" if on else "Spectrum off")

    # ── services rail (kit §3: quiet when healthy) ──────────────────
    def _rail_text(self, stats: dict | None) -> Text:
        p = pal(self.app)
        t = Text(no_wrap=True, overflow="crop")
        if stats is None and STORE.get("core_up") is not False:
            t.append("Waiting for telemetry", style=p["muted"])
        elif stats is None:
            # Name what is actually down — a blanket "offline" hid the real
            # failure for weeks (the voice loop :8760 dies while :8771 and
            # the LLM keep serving; the old line read like the machine died).
            why = STORE.why or "no answer"
            t.append("voice loop :8760 offline", style=f"bold {p['rose']}")
            t.append(f" ({why}) · F6 diagnostics", style=p["muted"])
        else:
            power = stats.get("power") or {}
            if power.get("transitioning"):
                t.append("◌ Switching engines · F11", style=p["cyan"])
                return t
            asr, speech = service_ports(stats)
            measured = {}
            off = 0
            for default in RAIL_PORTS:
                if default == 20128 and stats.get("llm_mode") == "local":
                    continue
                port = {8780: asr, 9880: speech}.get(default, default)
                if alternate_route(stats, port):
                    continue
                if port == 8760:
                    observed = {True: "ok", False: "down"}.get(STORE.get("core_up"), "unknown")
                else:
                    observed = service_port_state(stats, port)
                if observed == "standby":
                    off += 1
                    continue
                measured[port] = observed
            n_up = sum(value == "ok" for value in measured.values())
            label = "local" if stats.get("llm_mode") == "local" else "services"
            t.append(f"{label} {n_up}/{len(measured)}  ", style=f"bold {p['muted']}")
            if off:
                t.append(f"○ {off} off  ", style=p["muted"])
            for port in sorted(measured, key=lambda k: ("down", "warn", "unknown", "ok").index(measured[k])):
                if measured[port] == "ok" and self.app.size.width < 132:
                    continue
                name = _SERVICE_NAMES.get(port, f":{port}")
                if measured[port] == "unknown":
                    t.append(f"○ {name} unknown  ", style=p["amber"])
                elif measured[port] == "warn":
                    t.append(f"▲ {name} still up  ", style=p["amber"])
                elif measured[port] == "ok":
                    t.append("● ", style=theme.blend(p["mint"], p["bg"], 0.7))
                    t.append(f"{name}  ", style=p["faint"])
                else:
                    t.append(f"✕ {name} :{port} down  ",
                             style=f"bold {p['rose']}")
        if getattr(self.app, "_muted", False):
            t.append(" · ✉ muted", style=p["amber"])
        return t

    def _update_rail(self, stats: dict | None) -> None:
        with suppress(Exception):
            self.query_one("#rail", Static).update(self._rail_text(stats))

    # ── the four stat tiles (kit §3) ────────────────────────────────
    def _update_tiles(self, stats: dict | None) -> None:
        """turns · median e2e · asr final · llm ttft. Every number
        measured; '—' dim when nothing landed. Subs carry p95 / worst /
        model so the value line never lies twice."""
        if stats is None:
            for tid, sub in (("tile-turns", "this session ·"),
                             ("tile-e2e", "no turns yet ·"),
                             ("tile-asr", "flush ·"),
                             ("tile-ttft", "")):
                self.query_one(f"#{tid}", StatTile).set("—", "", sub, None)
            return
        n = STORE.get("turn_count")
        n_s = str(int(n)) if isinstance(n, (int, float)) else "—"
        perf = [t for t in (STORE.get("turns") or []) if isinstance(t, dict)]
        e2e = widgets.turn_totals(perf) or self._e2e_hist
        med, p95 = widgets.pct(e2e, 0.5), widgets.pct(e2e, 0.95)
        stages = [t["stage_ms"] for t in perf if isinstance(t.get("stage_ms"), dict)]
        ttft = [s["llm_ttft_ms"] for s in stages if widgets.valid_ms(s.get("llm_ttft_ms"))] or self._ttft_hist
        tmed = widgets.pct(ttft, 0.5)
        asr = [s["asr_ms"] for s in stages if widgets.valid_ms(s.get("asr_ms"))] or self._asr_hist
        amed, ap95 = widgets.pct(asr, 0.5), widgets.pct(asr, 0.95)

        mv, mu = _num_ms(med)
        pv, pu = _num_ms(p95)
        med_sub = "" if med is None else (
            f"p95 {pv} {pu}".replace("  ", " "))
        av, au = _num_ms(amed)
        apv, apu = _num_ms(ap95)
        asr_sub = ((f"p95 {apv} {apu}".replace("  ", " "))
                   if amed is not None else "no timed turn ·")
        tv, tu = _num_ms(tmed)
        ttft_sub = "past turns · median" if tmed is not None else ""
        self.query_one("#tile-turns", StatTile).set(
            n_s, "", "session",
            None)
        self.query_one("#tile-e2e", StatTile).set(mv, mu, med_sub, "mint")
        self.query_one("#tile-asr", StatTile).set(av, au, asr_sub, "cyan")
        self.query_one("#tile-ttft", StatTile).set(tv, tu, ttft_sub, "lav")

    def _render_compact(self, stats: dict | None) -> None:
        """The compact panes: the last exchange + this turn's numbers."""
        p = pal(self.app)
        if not self.app.has_class("compact"):
            return
        st_body = self.query_one("#compact-stats-body", Static)
        g = ((stats or {}).get("gpu") or {}) if _frozen() or STORE.gpu_age(stats) <= 6 else {}
        turn_count = STORE.get("turn_count") if stats is not None else None
        asr_ms = ((stats or {}).get("live_asr") or {}).get("finish_latency_ms")
        gpu_used, gpu_total = g.get("vram_used_gb"), g.get("vram_total_gb")
        s2 = Text(no_wrap=True, overflow="ellipsis")
        for i, (label, value) in enumerate((
            ("TURNS", str(turn_count) if isinstance(turn_count, int) else "—"),
            ("ASR", f"{asr_ms:.0f} ms" if isinstance(asr_ms, (int, float)) else "—"),
            ("VRAM", f"{gpu_used:.1f}/{gpu_total:.0f} G"
             if isinstance(gpu_used, (int, float)) and isinstance(gpu_total, (int, float))
             else "—"),
        )):
            if i:
                s2.append("  ·  ", style=p["muted"])
            s2.append(label + " ", style=p["muted"])
            s2.append(value, style=f"bold {p['text']}")
        st_body.update(s2)

    def _input_meters(self, stats, gate):
        mic = self.query_one("#meter-mic", LevelMeter)
        speech = self.query_one("#meter-vad", LevelMeter)
        cap = stats.get("capture") or {}
        if (stats.get("mic_muted") or stats.get("voice_loop_enabled") is False
                or cap.get("running") is False or not stats):
            self._vad_hist.clear()
            mic.set_level(0., 0., None, None, readout="Paused" if stats.get("mic_muted") else "—")
            speech.set_level(0., 0., None, None, readout="—")
            return
        if cap.get("rms") is None:
            mic.set_level(0., 0., None, None, readout="—")
        else:
            level, label = self._mic_scale(_f(cap["rms"]))
            peak, _ = self._mic_scale(_f(cap.get("peak")))
            mic.set_level(level, max(peak, max(self._samples, default=0.)), readout=label)
        # A measured zero is valid. Only use legacy confidence if no
        # probability was published by the gate.
        value = gate.get("prob")
        if value is None:
            value = (stats.get("vad") or {}).get("confidence")
        if value is None:
            speech.set_level(0., 0., None, None, readout="—")
            return
        strength = max(0., min(1., _f(value)))
        self._vad_hist.append(strength)
        speech.set_level(strength, max(self._vad_hist), _f(gate.get("speech_on"), .5),
                         _f(gate.get("speech_off"), .2), readout=f"{strength:.0%}")

    def _render_hearing(self, stats, gate, backend):
        with suppress(Exception):
            hc = self.query_one("#hearing-card")
            kv = self.query_one("#hearing-kv", KV)
            self._input_meters(stats or {}, gate)
            if stats is None:
                hc.border_subtitle = ""
                kv.set_rows([("aec", "— · —"), ("verify", "—")])
                return
            ver = (stats.get("verifier") or {}).get("enabled")
            n = (stats.get("barge_in") or {}).get("interrupt_count")
            bseg = (f" · {int(n)} barge-ins"
                    if isinstance(n, (int, float)) else "")
            if kv.size.width < 34:
                kv.set_rows([("echo", _aec_label(stats.get("aec") or {})),
                             ("breaks", str(n) if n is not None else "—")])
            else:
                kv.set_rows([("aec", _aec_barge(stats)),
                             ("verify", ("on" if ver else "off") + bseg)])
            hc.border_subtitle = (
                f"{backend} VAD"
                if backend not in ("unknown", "UNAVAILABLE", "") else "")

    def _render_gpu(self, stats: dict | None) -> None:
        """GPU card: the kit's stacked VRAM bar (llm · asr · tts) + legend
        + free line, and the util spark.

        Live per-process values and aggregate come from a shared sample.
        Older CSV samples, if available, are marked with their actual age.
        """
        with suppress(Exception):
            gc = self.query_one("#gpu-card")
            bar = self.query_one("#vram-bar", VramBar)
            spark = self.query_one("#gpu-spark", Sparkline)
            age = STORE.gpu_age(stats)
            stale_gpu = not _frozen() and age > 6
            if stats is None or stale_gpu:
                bar.parts, bar.total = [], 1
                bar.refresh()
                spark.data = []
                gc.border_subtitle = "Telemetry stale" if stats is not None else "No GPU reading"
                return
            g = stats.get("gpu") or {}
            vu, vt = _f(g.get("vram_used_gb")), _f(g.get("vram_total_gb"))
            parts: list = []
            total = int(vt * 1024) if vt > 0 else 0
            hist = g.get("hist")
            canned = g.get("parts")
            if canned and not _frozen() and sum(int(m) for _, m in canned) > int(vu * 1024) + 256:
                canned = None  # process sample cannot explain a smaller, newer aggregate
            sample_label = "" if _frozen() else f" · {age:.1f}s ago"
            if canned:
                parts = [(str(k), int(m), gpu_split.KIND_KEY.get(str(k), "faint"))
                         for k, m in canned]
                total = int(vt * 1024)
                remainder = max(0, int(vu * 1024) - sum(m for _,m,_ in parts))
                if remainder:
                    parts.append(("system", remainder, "faint"))
            elif not _frozen() and vt <= 0:
                live = STORE.get("gpu_history")
                if live and 0 <= time.time()-live["sampled_at"] <= gpu_split.STALE_S:
                    parts = [(k, mib, gpu_split.KIND_KEY.get(k, "faint"))
                             for k, mib in live["parts"]]
                    total = live["total_mib"]
                    vu, vt = live["used_mib"] / 1024, total / 1024
                    sample_label = f" · sample {time.time()-live['sampled_at']:.0f}s ago"
                    hist = hist or live.get("history")
            if not parts:
                # the aggregate fallback — one honest part, no fiction
                if vt > 0:
                    parts = [("used", int(vu * 1024), "pink")]
                    total = int(vt * 1024)
            if parts and total:
                reserved = max(0, int(_f(g.get("vram_reserved_gb")) * 1024))
                if reserved:
                    parts.append(("driver", reserved, "faint"))
                bar.parts, bar.total = parts, total
                free = g.get("vram_free_gb")
                if not _frozen() and isinstance(free, (int,float)):
                    gc.border_subtitle = f"{free * 1024:.0f} MiB free" + sample_label
                else:
                    gc.border_subtitle = f"{vu:.1f} / {vt:.1f} GB" + sample_label
            else:
                bar.parts, bar.total = [], 1
                gc.border_subtitle = ""
            bar.refresh()
            # NO truncation: Textual's Sparkline BUCKETS the series
            # (max per bucket) — cutting it to 24 shifts the curve
            spark.data = list(hist) if hist else list(self._gpu_hist)[-24:]
            # the kit's GPU card is the vram bar + the util sparkline —
            # the context floor lives on the Doctor and in F5 (one fact,
            # one place)

    @staticmethod
    def _pipeline_active(stats: dict, hearing: bool,
                         wake_recent: bool) -> int:
        """Where in the turn the pipeline is (position, kit §3) — never a
        health verdict. speak(6) → asr(3) → vad(2) → mic(0); recording is
        mic-level capture; offline is -1 (all dim)."""
        bi = stats.get("barge_in") or {}
        cb = stats.get("command_buffer") or {}
        asr = stats.get("live_asr") or {}
        if stats.get("worker_speaking") or bi.get("is_playing"):
            return 6
        if cb.get("recording") and (cb.get("buffer_samples", 0) > 8000):
            return 0
        if hearing:
            return 3 if asr.get("active") else 2
        if asr.get("active") and asr.get("last_partial") and not asr.get("last_final"):
            return 3
        if stats.get("post_wake"):
            return 4
        if wake_recent:
            return 1
        return 0

    def _poll(self) -> None:
        if not self.display:
            return
        self.style_voice()
        with suppress(Exception):
            from ..voice_diagnostics import cached_payload
            alert_strip = self.query_one("#voice-notification-panel")
            alert_strip.display = self._anim_ok() or cached_payload() is not None
            alert_strip.refresh()
        offline = STORE.get("core_up") is False
        sample, gate = STORE.voice_sample()
        stamp = sample.t
        stale = sample.value is not None and STORE.sample_age("stats") > 6
        stats = None if offline or stale else sample.value
        self._last_phase_key = self._phase_key(stats) if stats else None
        av = activity_view.view(stats) if stats is not None else None
        task=activity_view.active(av)
        with suppress(Exception):
            widget=self.query_one("#activity-body",Static)
            card=self.query_one("#assistant-activity-card")
            if not av or av.get("stale"):
                card.border_subtitle = "disconnected"
            elif (av.get("desktop") or {}).get("connected"):
                card.border_subtitle = "desktop live · F9 inspect"
            else:
                card.border_subtitle = "F9 details"
            widget.update(activity_view.dashboard(self.app, av, max(1, widget.size.height)))
        evs = (STORE.get("timeline") or {}).get("timeline") or (STORE.get("events") or {}).get("events") or []
        # the feed stays fed even though it is hidden — chat owns the
        # visible feed card, live_check reads this ring's history
        with suppress(Exception):
            self.query_one("#event-feed", EventFeed).feed_lines(evs)
        # "She ignored me" is not the same as "she wasn't listening": when a
        # turn was opened and dropped for having no wake word, say THAT.
        now = time.time()
        for e in evs:
            if e.get("event") == "WakeMiss":
                self._wake_miss_at = _f(e.get("timestamp"), now)
                break

        # ── FireRed wake-gate truth (fetched BEFORE the state machine so
        # the orb label and meters can never contradict). /stats carries
        # vad_telemetry only; the numeric gate state lives on /debug/wake
        # (ENGINE.vad_debug). Older engines can fall back to /stats.
        tel = gate.get("vad_telemetry") or (stats or {}).get("vad_telemetry") or {}
        backend = (tel.get("backend", "") if isinstance(tel, dict) else "") or ""
        if not backend or backend.lower() in ("unknown", "unavailable", ""):
            # The engine publishes vad_telemetry as a METRICS dict (no
            # "backend" key — engines/voice/main.py), so there is no
            # name to read. Its only VAD is FireRed (user directive
            # 2026-10-18: "FireRed is the only VAD"), so the card names
            # the product the kit names. An empty subtitle used to
            # leave the card nameless in the live app.
            backend = "FireRed"
        in_speech = bool((gate.get("vad_gate") or {}).get("is_speech"))
        gate_present = bool(gate.get("vad_gate"))
        hearing = (in_speech if gate_present else
                   _f(((stats or {}).get("vad") or {}).get("confidence")) > 0.5)

        self._last_hearing = hearing
        you_txt, her_txt = _last_exchange(evs)
        partial = ""
        status = "Waiting for speech"
        if stats is None:
            status = ("Voice loop offline · F6 diagnostics" if offline else
                      "Voice signal lost · F6 diagnostics" if stale else "Connecting…")
        else:
            from ..power import input_block
            blocked = input_block(stats)
            live = stats.get("live_asr") or {}
            capturing = (hearing or live.get("active")
                         or (stats.get("command_buffer") or {}).get("recording"))
            if blocked:
                status = blocked[0] + (" · F11 to unlock" if blocked[0] == "Locked" else " · text available")
            elif capturing:
                partial = live.get("last_partial") or ""
                status = "Listening…" if hearing else "Transcribing…"
            elif you_txt:
                status = "No reply yet"
            # Speech detection can overlap work. Keep live words visible,
            # but don't replace the task status with a generic VAD message.
            if task and (not blocked or blocked[0] != "Locked"):
                status = ("Waiting for the tool result…" if task.get("phase") == "tool"
                          else "Preparing a reply…")
        for exchange in self.query(Exchange):
            exchange.present(_persona(), you_txt, her_txt, partial, status)

        if stats is None:
            # ── OFFLINE: orb idles dim, cards dim, rail names what's gone ──
            with suppress(Exception):
                self._samples.clear()
                self._sample_at = None
                self._play_t = None
                phase = "Offline" if offline else "Signal lost" if stale else "Connecting"
                self._present_voice("offline", Reading(phase, mic="Unavailable", agent=phase), 0.)
                self.query_one("#orb-cap", OrbCaption).set(
                    "offline", label=phase.lower(),
                    hint="F6 diagnostics" if offline else "Waiting for voice telemetry",
                    you=None, her=None)
                self._render_compact(None)
            with suppress(Exception):
                self.query_one("#turn-waterfall", TurnWaterfall).set_turns([])
            self._update_tiles(None)
            self._render_hearing(None, {}, "unknown")
            self._render_gpu(None)
            with suppress(Exception):
                self.query_one("#pipeline", PipelineStrip).active = -1
            self._update_rail(None)
            return

        cap = stats.get("capture") or {}
        asr = stats.get("live_asr") or {}
        bi = stats.get("barge_in") or {}
        cb = stats.get("command_buffer") or {}
        rms = _f(cap.get("rms"))
        self._rms_hist.append(rms)
        gpu = stats.get("gpu") or {}
        sample_id = ((stats.get("telemetry") or {}).get("instance_id"), gpu.get("sample_sequence"))
        if (gpu.get("util_pct") is not None and (_frozen() or STORE.gpu_age(stats) <= 6)
                and (sample_id[1] is None or sample_id != getattr(self, "_gpu_sample_id", None))):
            self._gpu_sample_id = sample_id
            self._gpu_hist.append(_f(gpu.get("util_pct")))

        # per-turn series (first poll back-fills from the ring so the
        # tiles/waterfall have depth immediately)
        turns, self._turn_ts = _new_turns(evs, self._turn_ts)
        for ttft_ms, e2e_ms in turns:
            if ttft_ms is not None:
                self._ttft_hist.append(ttft_ms)
            if e2e_ms is not None:
                self._e2e_hist.append(e2e_ms)
        asr_vals, self._asr_ts = _new_asr(evs, self._asr_ts)
        for v in asr_vals:
            self._asr_hist.append(v)

        # ── orb state machine: the newest truth wins ───────────────
        last_err_t = None
        for e in evs:
            nm = e.get("event")
            if nm and str(nm).endswith("Error"):
                ts = _f(e.get("timestamp"))
                last_err_t = ts if ts > (last_err_t or 0) else last_err_t
        err_fresh = bool(last_err_t) and (time.time() - last_err_t) < 6.0
        # one persona source: the card mirrors the header (the engine's
        # active persona) — the wake event's per-turn persona belongs to
        # the history page, not here
        persona = _persona()
        wake_recent = bool(self._wake_miss_at and now - self._wake_miss_at < 8.0
                           and not stats.get("listen_all") and stats.get("wake_scoring") != "off")
        playing = STORE.playing(stats)
        playing_since = self._play_t or now
        self._play_t = playing_since if playing else None
        mic_off = cap.get("running") is False
        muted = bool(stats.get("mic_muted"))
        disabled = stats.get("voice_loop_enabled") is False
        sleeping = (av or {}).get("assistant") or {}
        waiting = (av or {}).get("pending_approvals") or []
        recording = cb.get("recording")
        phase, metric, hint = "", "", ""
        from ..power import voice_state
        power_state = voice_state(stats)
        if power_state and (not playing or power_state[0] in ("Locked", "Switching")):
            phase, hint = power_state
            orb_key = "listening" if phase == "CPU wake" else "idle"
        elif playing:
            orb_key, phase = "speaking", "Speaking"
            metric = f"{max(0., now-playing_since):.1f} s"
            voice = str(stats.get("worker_speaking") or persona).replace("_", " ").title()
            hint = voice + " is speaking"
            if bi.get("enabled") and not (muted or mic_off):
                hint += " · speak to interrupt"
        elif sleeping.get("sleeping"):
            orb_key, phase = "idle", "Sleeping"
            hint = ("Say Moonlight wake up" if sleeping.get("wake_listener")
                    else "Mic paused · type Moonlight wake up")
        elif waiting:
            orb_key, phase, metric = "wake", "Approval", f"{len(waiting)} pending"
            hint = "Waiting for you · F9 to review"
        elif task:
            orb_key, phase = "thinking", activity_view.phase_label(task).title()
            hint = str(task.get("label") or phase)
            if task.get("started"):
                metric = f"{activity_view.elapsed(task, now):.1f} s"
        elif muted or disabled or mic_off:
            orb_key = "idle"
            if muted:
                phase, hint = "Mic paused", "Press M to resume"
            elif mic_off:
                phase, hint = "Mic stopped", "F6 to check audio input"
            else:
                phase, hint = "Disabled", "Voice loop disabled · F5 settings"
        elif err_fresh:
            orb_key, phase, hint = "error", "Error", "F6 diagnostics"
        elif recording or hearing:
            orb_key, phase = ("recording", "Recording") if recording else ("hearing", "Hearing you")
            hint = "Recording your request" if recording else "Voice detected"
            if partial:
                count = len(partial.split())
                hint = f"Live transcript · {count} word" + ("" if count == 1 else "s")
            if recording and cb.get("elapsed") is not None:
                metric = f"{_f(cb.get('elapsed')):.1f} s"
        elif asr.get("active"):
            orb_key, phase = "transcribing", "Transcribing"
            hint = "Converting speech to text"
        elif stats.get("post_wake"):
            orb_key, phase, hint = "thinking", "Thinking", "Processing your request"
        elif wake_recent:
            orb_key, phase = "wake", "Wake word"
            hint = "Wake word missed · say " + persona.replace("_", " ").title()
        else:
            orb_key, phase = "listening", "Listening"
            first = ((_wake_words() or {}).get(persona) or [persona.replace("_", " ")])[0]
            hint = ("Speak naturally · no wake word" if stats.get("wake_scoring") == "off"
                    or stats.get("listen_all") else f"Say “{first}” to start")

        shape = _ORB_SHAPE.get(orb_key, orb_key)
        level = max(0., min(rms / max(_f(cap.get("peak")) or max(self._rms_hist, default=0.), 1e-6), 1.))
        measured = cap.get("rms") is not None and not (muted or mic_off or disabled)
        mic = ("Paused" if muted else "Stopped" if mic_off else "Disabled" if disabled
               else "No reading" if not measured else self._record_level(stamp, rms))
        if not measured:
            self._samples.clear()
            self._sample_at = None
        if shape == "listening" and not metric:
            metric = mic
        provider = (av or {}).get("provider") or {}
        name = str(provider.get("display_model") or provider.get("model") or "Model not reported")
        detail = ("Last confirmed · stale: " if (av or {}).get("provider_stale") else "Next: ") + name
        if task or waiting:
            agent = str((task or {}).get("provider") or "Assistant").title()
            detail = "Running: " + str((task or {}).get("display_model") or (task or {}).get("model") or "Task model not reported")
            if playing:
                # If a brief spoken update overlaps work, keep that work visible.
                agent = activity_view.phase_label(task).title() if task else "Approval pending"
                detail = str(task.get("label") or "") if task else "F9 to review"
        elif playing:
            agent = "Voice output"
            detail = str(stats.get("tts_engine") or voice)
        elif orb_key == "transcribing":
            agent = "Speech recognition"
            detail = str(stats.get("asr_backend") or asr.get("backend") or "")
        elif shape == "listening":
            agent = "Capturing speech" if hearing or recording else ("Ready" if av else "No activity data")
        else:
            agent = "Text input" if shape == "idle" and not sleeping.get("sleeping") else phase
        signal = Reading(phase, metric, mic, agent, detail, tuple(self._samples),
                         orb_key in ("recording", "hearing"), (task or {}).get("phase", ""))
        self._present_voice(shape, signal, level)
        self.query_one("#orb-cap", OrbCaption).set(
            shape, label=phase, persona=persona, hint=hint,
            you=partial or you_txt or "—", her=her_txt or "—")

        # ── cards + waterfall + strip + rail ────────────────────────
        with suppress(Exception):
            # keep the placeholder in step with the mute state (the page
            # can be re-composed under the shell at any time)
            self.query_one("#speak-input").placeholder = \
                self._speak_placeholder()
        self._update_tiles(stats)
        self._render_compact(stats)
        self._render_hearing(stats, gate.get("vad_gate") or {}, backend)
        self._render_gpu(stats)
        with suppress(Exception):
            wf = self.query_one("#turn-waterfall", TurnWaterfall)
            limit = max(1, min(6, wf.parent.content_size.height - 1))
            wf.set_turns(_perf_turn_rows(
                STORE.get("turns"), limit, total=STORE.get("turn_count"))
                or _turn_rows(evs, limit, total=STORE.get("turn_count")))
        with suppress(Exception):
            strip = self.query_one("#pipeline", PipelineStrip)
            strip.direct_listen = bool(stats.get("listen_all") or
                                       stats.get("wake_scoring") in ("off", "sleep gate"))
            if playing:
                strip.active = 6
            elif sleeping.get("sleeping"):
                strip.active = -1 if muted else (3 if hearing else 0)
            elif task:
                strip.active = 4
            elif muted or mic_off or disabled:
                strip.active = -1
            elif orb_key == "transcribing":
                strip.active = 3
            else:
                strip.active = self._pipeline_active(stats, hearing, wake_recent)
        self._update_rail(stats)

    def _speak_placeholder(self) -> str:
        data=activity_view.view()
        if data and not data.get("stale") and data.get("assistant",{}).get("sleeping"):
            return "sleeping · say or type Moonlight wake up"
        return ("Voice muted · text replies only · /mute to restore voice"
                if getattr(self.app, "_muted", False) else
                "Enter to send" if self.query_one("#speak-input").has_focus else
                "Press / to type a message or task")

    async def on_click(self, event):
        if event.button != 1:
            return
        target = getattr(event.widget, "id", None)
        if target in ("orb", "compact-orb", "orb-cap", "orb-card", "compact-orb-card",
                      "sphere", "compact-sphere"):
            self.app.action_voice_view()
        elif target in ("activity-body", "assistant-activity-card"):
            self.app.action_activity_console()
        elif target in ("exchange-card", "live-exchange", "compact-turn", "compact-exchange"):
            self.app.action_page("chat")
        elif target in ("hearing-card", "meter-mic", "meter-vad", "hearing-kv"):
            self.app.action_page("miclab")
        elif target in ("gpu-card", "gpu-spark", "vram-bar", "rail"):
            self.app.action_page("workers")
        elif target in ("turns-card", "turn-waterfall"):
            self.app.action_page("doctor")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "speak-input":
            return
        composer = self.query_one(Composer)
        text = composer.take_submission(event)
        if text is None:
            return
        if text == "/persona" or text.startswith("/persona "):
            from ..power import persona_command
            request = persona_command(text)
            if request:
                composer.send(ENGINE, request, speak=not getattr(self.app, "_muted", False))
            else:
                self.app.flash("Session style · /persona jarvis, cat, cat off, mi, default · F2 for voice settings")
            return
        if text == "/viz":  # same toggle as `v` — cava spectrum on/off
            self._set_viz(not self._viz, ack=True)
            return
        if text == "/mute":  # docstring promise: /mute toggles outbound audio
            # The flag lives on the APP: pages may be re-composed, and the
            # chat/dash views must agree on whether outbound TTS is muted.
            self.app.set_outbound_muted(not getattr(self.app, "_muted", False))
            # placeholder + rail are updated by the app helper immediately.
            return
        composer.send(ENGINE, text, speak=not getattr(self.app, "_muted", False))
