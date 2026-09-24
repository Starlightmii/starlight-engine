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

import time
from collections import deque

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Input, RichLog, Sparkline, Static

from ..engine import ENGINE, KNOWN_PORTS, EngineOffline, safe
from ..core import BrailleCore
from .. import theme
from ..theme import offline_line
from ..persona import PERSONA, caption_for


def _f(v, default=0.0) -> float:
    """Coerce a /stats value to float, falling back on None/garbage.
    Stats dicts are internal but values arrive over HTTP as JSON — one
    shared lenient reader instead of bare float() at every call site."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


from .chat import new_events


def _caption() -> str:
    """Live persona caption for the dash core line — rotates every 30s
    (persona.py CAPTIONS); frozen mode pins line 0 for goldens."""
    return caption_for(PERSONA.current.key, time.time())


ARCS = ["◔", "◑", "◒", "◓"]  # v1 state ring
# ROUND-3 (Moonlight spec A): single-cell glyphs replace double-width emoji —
# wide icons pushed the 18-col name column right by one cell (len() pads by
# characters, not cells), ragging every EventFeed row after a wide icon.
# Families: wake ✶/✦/◇, verify ✦, asr ⌇, llm ✧, tts ♪, config ⚙, chat ⌁,
# errors ✗/!, idle ✋/💤 stay single-cell.
EVENT_ICON = {
    "WakeDetected": "✨",      # Sparkle cluster - magical awakening
    "SpeakerVerified": "🔯",    # Hexagram/magic seal - verification
    "ASRCompleted": "📜✨",     # Unfurling scroll with sparkle - completed hearing
    "ASRPartial": "👂💫",       # Ear with idea spark - partial hearing
    "LLMStarted": "⚗️💫",      # Alembic with swirling potion - processing/thinking
    "TTSStarted": "📢✨",       # Megaphone with sparkle - beginning to speak
    "TTSFinished": "·",
    "VoiceLoopComplete": "·",
    "ClapWake": "⚡",           # Lightning bolt - wake word detected
    "SpeechDetected": "👂",     # Ear listening - speech detected
    "CommandReady": "⌨️",       # Keyboard ready - command awaiting input
    "ASRTimeout": "⏳",         # Hourglass - timeout/waiting
    "SilenceDetected": "🌙",    # Crescent moon - silence/peace
    "ASRHealthMiss": "⚠️",      # Warning sign - health check missed
    "VoiceLoopError": "💥",     # Burst/collision - error state
    "WakeTimeout": "⏰",        # Alarm clock - wake timeout
}
WAKE_MODELS = ("moonlight", "zero_two")
STAGES = ("MIC", "WAKE", "VERIFY", "ASR", "LLM", "TTS", "SPEAK")


class PipeChip(Static):
    """One pipeline stage — real widget so TCSS transitions can animate it.

    v1 look: `● LABEL` when live, `○ LABEL` when dead. Color is owned by
    theme.tcss classes (.-active / .-dead), NOT Python markup — that's what
    makes the 200 ms color glide possible (RESEARCH §1.3).
    """

    DEFAULT_CSS = """
    PipeChip { color: $text-disabled; transition: color 200ms out_cubic; }
    PipeChip.-active { color: $primary; text-style: bold; }
    PipeChip.-speaking { color: #FBBF24; text-style: bold; }
    """

    def __init__(self, label: str, **kw) -> None:
        super().__init__(f"○ {label}", **kw)
        self._label = label

    def set_active(self, active: bool) -> None:
        mark = "●" if active else "○"
        self.update(f"{mark} {self._label}")
        self.set_class(active, "-active")
        self._last = active

    def set_speaking(self, speaking: bool) -> None:
        """Astra layer: the SPEAK chip pulses amber while TTS is live."""
        self.set_class(speaking, "-speaking")

    _last = False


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


class EventFeed(RichLog):
    """v1's event bus with icons → RichLog scrollback (RESEARCH §2.4).

    Chronological (oldest top, newest bottom, tail kept in view via
    scroll_end) — replaces v1's newest-first Static block for true history.
    """

    def __init__(self, **kw) -> None:
        super().__init__(markup=True, highlight=False, wrap=False,
                         max_lines=400, **kw)

    can_focus = False  # scrollback feed is view-only; Tab must reach speak bar

    def feed_lines(self, evs: list[dict]) -> None:
        # P8.7: shared id-dedupe (restart-safe) with chat — one code path
        fresh, self._last_id = new_events(evs, self._last_id)
        for e in fresh:
            self._write_event(e)

    _last_id = 0

    # severity by event class — drives the row glyph + tint (P10)
    _SEV = {"ok": ("✓", "HEALTHY"), "info": ("·", "MUTED"),
            "warn": ("!", "WAITING"), "fail": ("✗", "FAILED")}
    _SEV_OF = {"TTSFinished": "ok", "VoiceLoopComplete": "ok",
               "WakeDetected": "info", "SpeakerVerified": "info",
               "SpeechDetected": "info", "CommandReady": "info",
               "ClapWake": "info", "ASRTimeout": "warn",
               "SilenceDetected": "warn", "ASRHealthMiss": "warn",
               "VoiceLoopError": "fail", "kv_resize": "warn",
               "voice_load_alert": "warn"}

    def _write_event(self, e: dict) -> None:
        from rich.text import Text
        name = e.get("event", "?")
        icon = EVENT_ICON.get(name, "·")
        data = e.get("data") or {}
        summary = ""
        for k in ("persona", "text", "error", "misses",
                  "confidence", "device"):
            if k in data:
                summary = f"{k}={str(data[k])[:22]}"
                break
        # P10: relative timestamp (now/12s/3m/2h) + severity glyph column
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
        # not len() — event names are ASCII today, but this makes the
        # column future-proof against any wide token landing in the map.
        _pad = " " * max(0, 18 - len(name))
        line.append(f"{name}{_pad}", style=col)
        line.append(f" {summary}", style=theme.DIM)
        self.write(line)


class DashPage(Widget):
    can_focus = True
    """Pipeline overview + type-to-talk. Keys: Enter sends, /mute toggles."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._rms_hist: deque = deque(maxlen=24)

    def compose(self) -> ComposeResult:
        from ..core import BrailleCore
        with Vertical(id="dash-grid"):
            yield Static(" ✦ · ˚  " + theme.astra_wordmark() + "  ✦ · ˚",
                         id="astra-head")
            with Horizontal(id="pipe-row"):
                for s in STAGES:
                    yield PipeChip(s, id=f"chip-{s.lower()}")
                yield Static("", id="pipe-persona")
            # ── living core (AGI §2) + right-column panels (§3) ─────
            with Horizontal(id="core-row"):
                with Vertical(id="core-left"):
                    yield BrailleCore(id="living-core")
                    yield Static("", id="core-caption")
                with Vertical(id="core-right"):
                    yield ListenPanel(id="listen-panel")
                    yield Static("", id="pn-cognitive", classes="pn")
                    yield Static("", id="pn-hardware", classes="pn")
                    yield Static("", id="pn-biometric", classes="pn")
                    yield Static("", id="vad-gate-row")
                    yield Sparkline([], id="rms-spark",
                                    min_color=theme.WAITING,
                                    max_color=theme.ACCENT)
                    yield Static("", id="rms-caption")
                    yield Static("", id="spectrum-row")
            yield EventFeed(id="event-feed")
            yield Static("", id="sysrow")
            with Horizontal(id="speak-bar"):
                yield Input(placeholder="type to talk · enter sends",
                            id="speak-input")

    def on_mount(self) -> None:
        from .. import cadence
        self._timer = self.set_interval(cadence.MS / 1000, self._poll)
        # cava spectrum (B8): real FFT bars, degrade to nothing if cava dies.
        # tui3 is a sibling subpackage of engines.voice — relative import.
        self._spec = None
        try:
            from ...tui3.data import SpectrumFeed
            self._spec = SpectrumFeed(bars=22)
            self._spec.start()
        except Exception:
            self._spec = None

    def on_unmount(self) -> None:
        spec = getattr(self, "_spec", None)
        if spec is not None:
            try:
                spec.stop()
            except Exception:
                pass
            self._spec = None

    def reschedule(self, period_s: float) -> None:
        """P8.3: rebuild the poll timer at the new UI cadence."""
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()
        self._timer = self.set_interval(period_s, self._poll)

    def _update_sysrow(self, stats: dict, running: bool) -> None:
        """All-parameters strip: ports, GPU, LLM mode, TTS, uptime (P4)."""
        import os
        ports = stats.get("ports") or {}
        # JSON keys arrive as strings ("8765") — look up both spellings,
        # else every dot renders dead while the panels show them alive.
        dot = lambda p: bool(ports.get(p, ports.get(str(p), False)))
        dots = "  ".join(
            f"{theme.STATUS_GLYPH['ok'] if dot(p) else theme.STATUS_GLYPH['idle']}"
            f" [{theme.ION if dot(p) else theme.DIM}]:{p}"
            f"[/{theme.ION if dot(p) else theme.DIM}]"
            for p in KNOWN_PORTS)
        gpu = stats.get("gpu") or {}
        gu = gpu.get("util_pct")
        vu, vt = gpu.get("vram_used_gb"), gpu.get("vram_total_gb")
        if gu is not None and vu is not None:
            gpu_seg = (f"[{theme.MUTED}]GPU[/] [{theme.ACCENT}]{gu:.0f}%"
                       f"[/{theme.ACCENT}] [{theme.MUTED}]{vu:.1f}/{vt:.1f}GB"
                       f"[/{theme.MUTED}]")
        else:
            gpu_seg = f"[{theme.DIM}]GPU —[/{theme.DIM}]"
        mode = stats.get("llm_mode") or os.environ.get(
            "STARLIGHT_VOICE_MODE", "both")
        ver = (stats.get("verifier") or {}).get("enabled")
        up = stats.get("uptime_s")
        try:
            up_seg = (f"{int(up)//3600}h{int(up)%3600//60:02d}m"
                      if isinstance(up, (int, float)) else "—")
        except (ValueError, OverflowError):
            up_seg = "—"
        kvsys = stats.get("kv") or {}
        kvsys_ctx = kvsys.get("ctx_target")
        ctx_seg = (f" · [{theme.MUTED}]ctx {kvsys_ctx//1024}k"
                   f"[/{theme.MUTED}]" if kvsys_ctx is not None else "")
        # /mute is session state — surface it persistently, not just in the
        # one-shot feed ack (the placeholder hint alone is invisible).
        mute_seg = ("" if not getattr(self, "_muted", False) else
                    f" · [{theme.WAITING}]✉ muted[/]")
        self.query_one("#sysrow", Static).update(
            f"  {dots}  ·  {gpu_seg}  ·  [{theme.MUTED}]LLM "
            f"{mode}[/] · [{theme.MUTED}]verify "
            f"{'on' if ver else 'off'}[/] · [{theme.MUTED}]up "
            f"{up_seg}[/{theme.MUTED}]{ctx_seg}{mute_seg}")

    def _poll(self) -> None:
        stats = safe(ENGINE.stats, None)
        health = safe(ENGINE.health, None)
        running = bool(health.get("running")) if health else False
        evs = (safe(ENGINE.events, {}) or {}).get("events") or []
        self.query_one("#event-feed", EventFeed).feed_lines(evs)

        if stats is None:
            # ── OFFLINE: core idles dim, panels show the stale truth ──
            try:
                core = self.query_one("#living-core", BrailleCore)
                core.feed("offline")
                cap = self.query_one("#core-caption", Static)
                # PERSONA comes from the module-level import (line 26);
                # a function-local import here would shadow it for the
                # whole method and crash the online branch below.
                cap.update(f"  [{PERSONA.colors().dim} italic]"
                           f"{PERSONA.colors().caption} — offline"
                           f"[/{PERSONA.colors().dim} italic]")
            except Exception:
                pass
            self._render_panels(None)
            for s in STAGES:
                self.query_one(f"#chip-{s.lower()}", PipeChip).set_active(False)
            self.query_one("#pipe-persona", Static).update(
                f"[{theme.DIM}]· persona — [/{theme.DIM}]")
            self.query_one("#sysrow", Static).update(
                "  " + theme.offline_line("ports & GPU"))
            try:
                self.query_one("#vad-gate-row", Static).update(
                    "  " + theme.offline_line("vad-gate"))
            except Exception:
                pass
            return

        mode = (stats.get("llm_mode")
                or __import__("os").environ.get("STARLIGHT_VOICE_MODE", "both"))
        cap = stats.get("capture", {})
        vad = stats.get("vad", {})
        wake = stats.get("wake", {})
        asr = stats.get("live_asr", {})
        bi = stats.get("barge_in") or {}
        cb = stats.get("command_buffer") or {}
        rms = _f(cap.get("rms"))
        self._rms_hist.append(rms)
        ambient = max(self._rms_hist) or 1.0
        tts = safe(ENGINE.tts_playing, False)

        # ── FireRed wake-gate truth (fetched BEFORE the state machine ──
        # so label and core can never contradict). /stats carries
        # vad_telemetry only; the numeric gate state (prob/is_speech/
        # speech_on/off) lives on /debug/wake (ENGINE.vad_debug) — one
        # extra cheap GET, same cadence, silent fallback when the
        # debug route is absent.
        gate = safe(ENGINE.vad_debug, None) or {}
        if not gate.get("vad_gate") and stats.get("vad_gate"):
            gate = stats
        if not isinstance(gate, dict):
            gate = {}
        tel = gate.get("vad_telemetry") or stats.get("vad_telemetry") or {}
        backend = tel.get("backend", "unknown") if isinstance(tel, dict) else "unknown"
        in_speech = bool((gate.get("vad_gate") or {}).get("is_speech"))
        prob = _f((gate.get("vad_gate") or {}).get("prob"))
        s_on = _f((gate.get("vad_gate") or {}).get("speech_on"), 0.5)
        s_off = _f((gate.get("vad_gate") or {}).get("speech_off"), 0.2)
        _gate_present = bool(gate.get("vad_gate") or stats.get("vad_gate"))
        # Gate truth for the listening state machine: the FireRed
        # hysteresis verdict. Legacy /stats VAD-confidence heuristic
        # only when no gate data arrives at all.
        hearing = (in_speech if _gate_present
                   else _f(vad.get("confidence")) > 0.5)

        # ── pipeline chips (v1 flow) ────────────────────────────────
        llm_label = "LLM " + {"local": "LOCAL", "omni": "OMNI",
                              "both": "BOTH"}.get(mode, "BOTH")
        stages = [("mic", True), ("wake", bool(wake)),
                  ("verify", _stage_ok("VERIFY", stats, mode, tts)),
                  ("asr", bool(asr.get("active") or asr.get("last_partial"))),
                  ("llm", _stage_ok("LLM", stats, mode, tts)),
                  ("tts", _stage_ok("TTS", stats, mode, tts)),
                  ("speak", _stage_ok("SPEAK", stats, mode, tts))]
        for sid, ok in stages:
            chip = self.query_one(f"#chip-{sid}", PipeChip)
            if sid == "llm":
                chip._label = f"LLM {llm_label.split()[1]}"
                chip.update(("● " if ok else "○ ") + chip._label)
                chip.set_class(ok, "-active")
                chip._last = ok
            else:
                chip.set_active(ok)
        # Astra layer: SPEAK chip runs amber while she's actually talking
        self.query_one("#chip-speak", PipeChip).set_speaking(
            bool(stats.get("worker_speaking")) or tts)
        persona = stats.get("last_wake_persona") or "—"
        self.query_one("#pipe-persona", Static).update(
            f"  [{theme.DIM}]·[/] [{theme.ACCENT}]persona "
            f"{persona}[/{theme.ACCENT}]")

        # ── listening state machine (v1 ring) → core state (AGI §2) ──
        if stats.get("worker_speaking"):
            state, col = f"WORKER {stats['worker_speaking']}", theme.ACCENT
            core_state = "speaking"
        elif bi.get("is_playing"):
            state, col = "SPEAKING", theme.HEALTHY
            core_state = "speaking"
        elif cb.get("recording") and (cb.get("buffer_samples", 0) > 8000):
            state, col = "RECORDING", theme.ZERO_TWO
            core_state = "listening"
        elif hearing:
            # gate truth (/debug/wake vad_gate.is_speech) — not a local
            # VAD-confidence guess; core + label both read `hearing`
            state, col = "HEARING YOU", theme.WAITING
            core_state = "hearing"
        elif asr.get("active") or asr.get("last_partial"):
            state, col = "TRANSCRIBING", theme.ACCENT
            core_state = "thinking"
        else:
            # engine up, pipeline idle = genuinely listening: label and
            # core AGREE (the old idle-core/listening-label split was the
            # "she was listening but the panel showed not-listening" bug)
            state, col = "LISTENING", theme.MOONLIGHT
            core_state = "listening"
        try:
            self.query_one("#living-core", BrailleCore).feed(core_state)
        except Exception:
            pass
        # Update the ListenPanel with the state string
        try:
            self.query_one("#listen-panel", ListenPanel).set_body(state)
        except Exception:
            pass
        ring = ARCS[min(3, len(self._rms_hist) % 4)]

        # ── RMS bar (ambient-scaled, v1 semantics) ──────────────────
        rms_norm = min(rms / max(ambient, 1e-6), 1.0)
        rms_col = (theme.FAILED if rms_norm > 0.85
                   else theme.HEALTHY if rms_norm > 0.25 else theme.WAITING)
        rms_vad = _f(vad.get("confidence"))

        # ── gate row render (gate truth fetched above the state ─────
        # machine — round-5 item 3: label + core derive from ONE value)
        gcol = (theme.FAILED if backend == "UNAVAILABLE"
                else theme.HEALTHY if "omnivad" in backend.lower()
                or "firered" in backend.lower() else theme.WAITING)
        gate_mark = "◉" if in_speech else "○"
        gate_row = (f"  [b]{gate_mark} vad-gate[/b] [{gcol}]{backend:<16}[/{gcol}] "
                    + theme.bar(min(prob, 1.0), 18, gcol)
                    + f" [{gcol}]{prob:.2f}[/{gcol}]"
                    f" [{theme.DIM}]on≥{s_on:.2f} off<{s_off:.2f}"
                    f"[/{theme.DIM}]")
        try:
            self.query_one("#vad-gate-row", Static).update(gate_row)
        except Exception:
            pass

        # Sparkline widget (RESEARCH §2.5): real min/avg/max summary, colored;
        # replaces v1's hand-drawn ▁▂▃ block wave
        hist = list(self._rms_hist)
        self.query_one("#rms-spark", Sparkline).data = hist
        # P10: numeric readout under the spark — min/avg/max/now
        if hist:
            cap_spark = self.query_one("#rms-caption", Static)
            lo, hi, now = min(hist), max(hist), hist[-1]
            cap_spark.update(
                f" rms {now:.3f} · lo {lo:.3f} · hi {hi:.3f} · "
                f"avg {sum(hist) / len(hist):.3f}")

        # cava spectrum row (B8): true FFT bars — dances to mic AND TTS.
        try:
            spec = self.query_one("#spectrum-row", Static)
            heights = self._spec.bars() if self._spec else []
            if heights:
                cells = []
                for h in heights:
                    lvl = min(int(h * 8), 7)
                    col = (theme.ACCENT if h > 0.66 else
                           theme.MOONLIGHT if h > 0.33 else theme.WAITING)
                    cells.append(f"[{col}]{'▁▂▃▄▅▆▇█'[lvl]}[/{col}]")
                spec.update(" " + "".join(cells))
            else:
                spec.update(f"[{theme.DIM}]  spectrum unavailable (cava)[/{theme.DIM}]")
        except Exception:
            pass

        partial = (asr.get("last_partial") or "").strip()
        asr_line = ""
        if partial:
            asr_line = (f"\n  🎙 [{theme.ACCENT} italic]{partial[:44]}"
                        f"[/{theme.ACCENT} italic]")

        dev = cap.get("device_label") or f"dev {cap.get('device', '?')}"
        ver = (stats.get("verifier") or {}).get("enabled")
        ver = "on" if ver else "off"
        p = PERSONA.colors()
        cap = self.query_one("#core-caption", Static)
        cap.update(f"  [{p.dim} italic]{_caption()}"
                   f"[/{p.dim} italic]")
        self._render_panels(stats, state)
        self._update_sysrow(stats, running)

    # ── right column panels (AGI §3) ────────────────────────────────
    def _render_panels(self, stats: dict | None,
                       state: str = "—") -> None:
        """Cognitive / hardware / biometric — the machine's own readout
        of itself. Offline (stats=None) renders dim placeholders, never
        invented numbers."""
        app = self.app
        D, M = theme.DIM, theme.MUTED
        cognitive = self.query_one("#pn-cognitive", Static)
        hardware = self.query_one("#pn-hardware", Static)
        biometric = self.query_one("#pn-biometric", Static)

        if stats is None:
            dim_line = "  " + offline_line()
            cognitive.update(f"  [{M} bold]COGNITIVE[/{M} bold]\n"
                             f"{dim_line}\n{dim_line}")
            hardware.update(f"  [{M} bold]HARDWARE[/{M} bold]\n"
                            f"{dim_line}\n{dim_line}")
            biometric.update(f"  [{M} bold]BIOMETRIC[/{M} bold]\n"
                             f"{dim_line}\n{dim_line}")
            return

        # COGNITIVE — what the pipeline is doing right now
        wake = stats.get("wake") or {}
        scores = wake.get("last_scores") or {}
        thr = wake.get("threshold") or {}
        asr = stats.get("live_asr") or {}
        partial = (asr.get("last_partial") or "").strip()
        persona = stats.get("last_wake_persona") or "—"
        fp, fl = asr.get("first_partial_ms"), asr.get("finish_latency_ms")
        asr_lat = (f"asr first {fp:.0f}ms · final {fl:.0f}ms"
                   if fp is not None and fl is not None
                   else f"asr partials {asr.get('partial_count', 0)}")
        # KV governor (2026-09-23): local LLM context budget in the same
        # panel as the rest of the cognitive stack — voices drive it.
        kv = stats.get("kv") or {}
        kv_ctx = kv.get("ctx_target")
        if kv_ctx is not None:
            kv_col = (theme.FAILED if kv.get("at_floor")
                      else theme.HEALTHY if kv.get("full")
                      else theme.WAITING)
            kv_note = ("full" if kv.get("full")
                       else "floor" if kv.get("at_floor") else "downsized")
            voices = kv.get("voices")
            kv_line = (f"  [{kv_col}]kv ctx {kv_ctx//1024}k"
                       f"[/{kv_col}] [{D}]· {kv_note}"
                       + (f" · {voices} voice{'s' if voices != 1 else ''}"
                          if voices else "") + "[/{D}]")
        else:
            kv_line = f"  [{D}]kv ctx —[/{D}]"
        cognitive.update("\n".join([
            f"  [{M} bold]COGNITIVE[/{M} bold]",
            f"  [{theme.ACCENT}]{state}[/{theme.ACCENT}]"
            f" [{D}]· persona {persona}[/{D}]",
            f"  [{D}]wake moonlight {scores.get('moonlight', 0):.2f}"
            f"/{thr.get('moonlight', 0.3):.2f} · zero_two "
            f"{scores.get('zero_two', 0):.2f}"
            f"/{thr.get('zero_two', 0.3):.2f}[/{D}]",
            f"  🎙 [{theme.ACCENT} italic]{(partial[:40] or '—')}"
            f"[/{theme.ACCENT} italic]",
            f"  [{D}]{asr_lat}[/{D}]",
            kv_line,
        ]))

        # HARDWARE — ports + host sample (nvidia-smi, /proc)
        ports = stats.get("ports") or {}
        port_bits = "  ".join(
            f"{theme.STATUS_GLYPH['ok'] if v else theme.STATUS_GLYPH['err']}"
            f" {k}" for k, v in list(ports.items())[:4]) or f"[{D}]—[/{D}]"
        g = stats.get("gpu") or {}
        vram = getattr(app, "_last_vram_used_mb", None)
        vtot = getattr(app, "_last_vram_total_mb", None)
        if vram is not None and vtot:
            vs = f"vram {vram / 1024:.1f}/{vtot / 1024:.0f}G"
        elif g.get("vram_total_gb"):
            vs = (f"vram {g.get('vram_used_gb', 0):.1f}/"
                  f"{g.get('vram_total_gb', 0):.0f}G")
        else:
            vs = "vram —"
        gpu_u = getattr(app, "_last_gpu_util", None)
        gpu_t = getattr(app, "_last_gpu_temp", None)
        gs = (f"gpu {gpu_u}% {gpu_t}c"
              if gpu_u is not None and gpu_t is not None else "gpu —")
        # KV governor: local-LLM context next to the VRAM line it spends.
        kvh = (stats.get("kv") or {})
        kvh_ctx = kvh.get("ctx_target")
        ks = (f"llm ctx {kvh_ctx//1024}k"
              + (" (floor)" if kvh.get("at_floor") else "")
              if kvh_ctx is not None else "llm ctx —")
        cpu = getattr(app, "_last_cpu_pct", None)
        ram = getattr(app, "_last_ram_pct", None)
        lat = getattr(app, "_last_latency_ms", None)
        hardware.update("\n".join([
            f"  [{M} bold]HARDWARE[/{M} bold]",
            f"  {port_bits}",
            f"  [{D}]{vs} · {gs}[/{D}]",
            f"  [{D}]{ks}[/{D}]",
            f"  [{D}]cpu {cpu if cpu is not None else '—'}% · "
            f"ram {ram if ram is not None else '—'}% · "
            f"lat {lat if lat is not None else '—'}ms[/{D}]",
        ]))

        # BIOMETRIC — the room: mic energy, VAD, verifier
        cap_d = stats.get("capture") or {}
        vad = stats.get("vad") or {}
        rms = _f(cap_d.get("rms"))
        rms_norm = min(rms / max(max(self._rms_hist) or 1.0, 1e-6), 1.0)
        rms_col = (theme.FAILED if rms_norm > 0.85
                   else theme.HEALTHY if rms_norm > 0.25 else theme.WAITING)
        ver = "on" if (stats.get("verifier") or {}).get("enabled") else "off"
        vad_c = _f(vad.get("confidence"))
        vad_gly, vad_col = (("*", theme.HEALTHY) if vad.get("is_speaking")
                            else ("·", theme.DIM))
        biometric.update("\n".join([
            f"  [{M} bold]BIOMETRIC[/{M} bold]",
            "  " + theme.bar(rms_norm, 20, rms_col)
            + f"  [{M}]{rms:.3f}[/{M}]",
            f"  [{D}]vad {vad_c:.2f} [{vad_col}]{vad_gly} "
            f"{'speaking' if vad.get('is_speaking') else 'idle'}"
            f"[/{vad_col}] · verify {ver}[/{D}]",
        ]))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "speak-input":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        from rich.text import Text
        feed = self.query_one("#event-feed", EventFeed)
        if text == "/mute":  # docstring promise: /mute toggles outbound audio
            self._muted = not getattr(self, "_muted", False)
            state = "muted — outbound TTS silenced" if self._muted \
                else "voice on"
            g = theme.STATUS_GLYPH["warn" if self._muted else "ok"]
            feed.write(Text(f"  {g} ", style=theme.DIM)
                       .append(state, style=theme.DIM))
            # placeholder carries the state too — visible right where you type
            event.input.placeholder = ("muted — enter to unmute · /mute"
                                       if self._muted else
                                       "type to talk · enter sends")
            # repaint sysrow NOW — cadence tick would lag the chip by up to
            # the full poll interval (race caught by polish_test 4b)
            try:
                self._update_sysrow(safe(ENGINE.stats, {}) or {}, True)
            except Exception:
                pass
            return
        try:
            ENGINE.chat(text, speak=not getattr(self, "_muted", False),
                        wait=False)
            t = Text("  💬 ", style=theme.DIM)
            t.append("sent to qiqi", style=theme.HEALTHY)
            t.append(" — she's answering…", style=theme.DIM)
            feed.write(t)
        except EngineOffline:
            from rich.text import Text
            t = Text("  ✗ ", style=theme.FAILED)
            t.append("send failed — engine offline", style=theme.FAILED)
            feed.write(t)

