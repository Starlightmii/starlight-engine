"""F2 Chat & personas — transcript pane over the engine event log (v1 parity).

Data: GET /events → engine ring buffer (ChatText, VoiceLoopComplete,
VoiceLoopError …). Enter sends via POST /chat (speak in background).
/persona switches the outbound persona; /mute stops outbound audio.

Item-1 (round 5): a live one-line turn state machine (#chat-turn) above
the input — listening → hearing you (gate truth) → thinking (with T+
tick) → speaking, re-derived from engine truth every poll and updated
in place; the RichLog stays a pure transcript. Item-2: a dim "↳"
detail line under the metrics strip carrying the measured stages the
strip doesn't (asr_ms, word count; grows with the engine payload).

Scrollback cap: the RichLog keeps the last SCROLLBACK (400) rendered
lines — a gentle trim where the oldest lines fade out first. Nothing is
re-fetched or re-rendered; the widget just forgets lines past the cap.
"""
from __future__ import annotations

import os
import time
from collections import deque

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widget import Widget
from textual.widgets import Input, RichLog, Static
from textual import work  # 0.89.1: `textual.work` module does not exist

from ..engine import ENGINE, EngineOffline
from .. import theme
from ..persona import PERSONA, PERSONAS
from ..theme import STATUS_GLYPH

# Gentle scrollback cap — same policy as dash's EventFeed. RichLog drops
# the OLDEST lines past this count (keep-last-N trim); 400 lines ≈ 100+
# turns with separators.
SCROLLBACK = 400

# Placeholder rotation — one hint at a time in the input line.
HINTS = ("speak — she replies out loud · Enter sends",
         "/persona moonlight | zero_two",
         "/memory — what she remembers",
         "/mute — quiet her voice",
         "/help — all commands")
HINT_MS = 8000

# Subtle turn break — written before a user line that follows a reply.
_SEP = Text("· · ·", style=theme.TRACK)


def new_events(events: list, last_id: int, seen: deque | None = None,
               passthrough: bool = False) -> tuple[list, int]:
    """P8.7: restart-safe event dedupe (dash EventFeed parity).

    Id path: events carrying a monotonic `id` drop against the watermark;
    an id regress means the engine restarted (ring ids reset, start over).

    The LIVE engine emits no ids (main.py log_event → {event,timestamp,
    data}). Callers that pass a `seen` deque (maxlen ≥ ring size) get
    fingerprint dedupe for id-less events: (event, timestamp) pairs
    already shown are dropped; entries fall out of the deque naturally
    once the ring has rotated past them.

    With neither ids nor a `seen` deque the OLD id-based contract was to
    drop id-less events (seen == None and no ids ⇒ nothing fresh). This
    rewrite made them passthrough — which re-appended the whole 50-entry
    ring on EVERY dash poll (measured: 200 dup lines in 2.6s).
    Passthrough stays only for callers that opt in with `passthrough=True`
    (a deliberate "show me the raw tail" read); every poll path passes
    `seen` or gets drops.
    """
    fresh = []
    hi = last_id
    ids = [ev.get("id", 0) for ev in events]
    live = [i for i in ids if i]
    if live and max(live) < hi:
        hi = 0  # engine restarted — ring ids reset, start over
    for ev, eid in zip(events, ids):
        if eid:
            if eid > hi:
                hi = eid
                fresh.append(ev)
            continue
        if seen is None:
            if passthrough:
                fresh.append(ev)  # deliberate raw-tail read
            continue  # no ids, no seen → drop (P8.7 id contract)
        fp = (ev.get("event"), ev.get("timestamp"))
        if fp not in seen:
            seen.append(fp)
            fresh.append(ev)
    return fresh, hi


def _metrics_line(data: dict) -> Text | None:
    """F2 live metrics strip (user request): dim stats line under her reply.

    llm ttft · tts 1st-sentence · first audio out · tok/s · total — all
    from the engine's stage_ms timeline (HOLO-DECK H2), so the numbers are
    measured truth, not estimates.
    """
    sm = data.get("stage_ms") or {}
    lat = data.get("latency") or 0
    parts = []
    if sm.get("llm_ttft_ms") is not None:
        parts.append(f"llm {sm['llm_ttft_ms']}ms")
    if sm.get("tts_first_sentence_ms") is not None:
        parts.append(f"tts 1st {sm['tts_first_sentence_ms']}ms")
    if sm.get("first_audio_out_ms") is not None:
        parts.append(f"audio {sm['first_audio_out_ms']}ms")
    if lat and data.get("response"):
        wps = len(data["response"].split()) / lat
        parts.append(f"{wps:.1f} w/s" if wps >= 1
                     else f"{wps * 1000:.0f} mw/s")
    if lat:
        parts.append(f"total {lat * 1000:.0f}ms")
    return Text("  · ".join(parts), style=theme.DIM) if parts else None


def _metrics_detail(data: dict) -> Text | None:
    """Item-2: dim detail line under the metrics strip — the measured
    stages the strip does not already carry: ASR latency
    (stage_ms.asr_ms) and the turn's word count. Grows as the engine's
    VoiceLoopComplete payload gains fields (prompt/completion tokens,
    tps, TTS engine + voice — pending engine-side add, spec on the
    round-5 board); reads them defensively, shows nothing it lacks."""
    sm = data.get("stage_ms") or {}
    parts = []
    if sm.get("asr_ms") is not None:
        parts.append(f"asr {sm['asr_ms']}ms")
    words = len((data.get("response") or "").split())
    if words:
        parts.append(f"{words} w")
    return Text("↳ " + " · ".join(parts), style=theme.DIM) if parts else None


def _idle_turn_line() -> Text:
    """Item-1: the turn state line's resting state — the engine idles
    listening. Rendered at mount so the compose-only frame (and the
    frozen golden, which never ticks a poll on a non-active page) shows
    a truthful state instead of a blank line; the first live poll
    re-derives it from engine truth."""
    return Text("○ listening", style=theme.DIM)


def _line(ev: dict, persona_key: str = "moonlight") -> Text:
    """One event → a styled Text row.

    Text objects (not markup strings) so user/engine text can never
    inject Rich markup — a stray `[x]` used to raise MarkupError.
    Speaker styles are distinct: cyan `▸ you` vs the persona accent
    (purple moonlight / pink zero_two) on her reply.
    """
    name = ev.get("event", "?")
    data = ev.get("data") or {}
    if name == "ChatText":
        return Text.assemble(
            ("▸ you  ", theme.ACCENT), (data.get("text") or "", ""))
    if name == "ReplyText":
        # F2 ORDERING FIX: reply text event, fired by voice_loop the moment
        # the LLM finishes — BEFORE TTS playback joins. Renders her line
        # immediately; the later VoiceLoopComplete renders metrics only
        # (see ChatPage._poll) so the text never duplicates.
        p = PERSONAS.get(persona_key, PERSONAS["moonlight"])
        body = data.get("text") or ""
        return Text.assemble((f"{p.glyph} {p.key}  ", p.accent), (body, ""))
    if name == "VoiceLoopComplete":
        p = PERSONAS.get(persona_key, PERSONAS["moonlight"])
        body = data.get("response") or data.get("transcript") or ""
        return Text.assemble((f"{p.glyph} {p.key}  ", p.accent), (body, ""))
    if name == "VoiceLoopError":
        return Text.assemble(("✗ ", theme.FAILED),
                             (data.get("error") or "", theme.MUTED))
    misc = " ".join(f"{k}={v}" for k, v in list(data.items())[:2])
    return Text(f"· {name} {misc[:60]}", style=theme.DIM)


class ChatPage(Widget):
    """Transcript of engine events + direct speak. Keys: Enter sends."""

    # Focusable page (not Input): smoke presses digit keys with the page
    # focused — Input would swallow them as text. Tab cycle = the input
    # only (the log sets can_focus=False in compose).
    can_focus = True

    def compose(self) -> ComposeResult:
        # max_lines=SCROLLBACK: gentle keep-last-400 trim (module doc).
        log = RichLog(id="chat-log", markup=True, highlight=False,
                      wrap=True, max_lines=SCROLLBACK)
        log.can_focus = False  # view-only scrollback; Tab must reach input
        yield log
        # Item-1: live turn-state line — listening→thinking→speaking,
        # updated in place every poll (the log stays a transcript).
        yield Static("", id="chat-turn")
        with Horizontal(id="chat-bar"):
            yield Input(placeholder=HINTS[0], id="chat-input")

    def on_mount(self) -> None:
        from .. import cadence
        self._last_id = 0
        self._seen = deque(maxlen=64)   # fingerprint ring ≥ engine's 50
        self._muted = False
        self._offline_shown = False
        self._primed = True              # boot hint still alone in the log
        self._last_speaker = None
        self._pending_reply = False      # F2 ordering: ReplyText → VLC dedupe
        self._cfg_run = 0                # ConfigChanged run counter (flood)
        self._cfg_pending = False        # run open → flush before next line
        self._hint_i = 0
        # Item-1: turn state machine (listening→thinking→speaking→idle)
        self._turn_active = False      # a turn is in flight
        self._turn_start = 0.0         # wall time the turn opened
        self._llm_done = False         # LLM finished (text is out)
        self._turn_cached = ""         # last rendered state-line text
        # Item-1: seed the state line with the resting state so the
        # compose-only frame is never blank (the first poll re-derives it
        # from engine truth; see _idle_turn_line).
        self.query_one("#chat-turn", Static).update(_idle_turn_line())
        self._turn_cached = "○ listening"
        self._sys("No messages yet — type below or /help")
        # P15: frozen mode (snapshot gate) skips every repeating timer so
        # goldens stay deterministic — the poll is NOT idempotent across
        # fire counts (first fire swaps the boot hint for event lines),
        # and the rotating placeholder would differ between runs.
        if os.environ.get("TUI4_FROZEN") == "1":
            return
        self._timer = self.set_interval(cadence.MS / 1000, self._poll)
        self._hint_timer = self.set_interval(
            HINT_MS / 1000, self._rotate_hint)

    def reschedule(self, period_s: float) -> None:
        """P8.3: rebuild the poll timer at the new UI cadence."""
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()
        self._timer = self.set_interval(period_s, self._poll)

    def _rotate_hint(self) -> None:
        self._hint_i = (self._hint_i + 1) % len(HINTS)
        self.query_one("#chat-input", Input).placeholder = HINTS[self._hint_i]

    def _sys(self, msg: str, glyph: str = "○",
             color: str = theme.DIM) -> None:
        self.query_one("#chat-log", RichLog).write(
            Text.assemble((f"{glyph} ", color), (msg, theme.MUTED)))

    def _poll(self) -> None:
        if not self.display:
            return  # hidden page — don't poll or render
        log = self.query_one("#chat-log", RichLog)
        try:
            payload = ENGINE.events()
        except EngineOffline:
            if not self._offline_shown:
                self._offline_shown = True
                log.write(Text.assemble(
                    ("✗ ", theme.FAILED),
                    ("Engine offline — messages cannot be sent", theme.MUTED)))
            return
        self._offline_shown = False
        # Item-1: the live turn-state line runs on every poll — even with
        # no new events — so state transitions and the T+ tick stay live
        # while the transcript below only grows when the engine emits.
        self._turn_refresh(time.time())
        events = payload.get("events", [])
        # P8.7: restart-safe dedupe; `seen` covers the live engine's
        # id-less ring (see new_events) so polls never double-render.
        fresh, self._last_id = new_events(events, self._last_id, self._seen)
        if not fresh:
            return
        if self._primed:
            log.clear()          # drop the boot hint on the first events
            self._primed = False
        for ev in fresh:
            name = ev.get("event", "")
            # Item-1: turn state machine — ChatText/VoiceLoopStart open a
            # turn; ReplyText marks the LLM done; Complete/Error close it.
            # TTS may already be speaking the first sentences while the
            # LLM finishes the rest — _turn_refresh renders that
            # thinking·speaking interleave honestly.
            if name in ("ChatText", "VoiceLoopStart") and not self._turn_active:
                self._turn_active = True
                self._turn_start = time.time()
                self._llm_done = False
            elif name == "ReplyText":
                self._llm_done = True
            elif name in ("VoiceLoopComplete", "VoiceLoopError"):
                self._turn_active = False
                self._llm_done = False
            # CONFIG-FLOOD COLLAPSE (user report: 25+ ConfigChanged rows
            # drown the conversation): consecutive config events count into
            # ONE dim line "⚙ config ×N"; any other event flushes the open
            # run first. Single config event still collapses to one line.
            if name == "ConfigChanged":
                self._cfg_run += 1
                continue
            if self._cfg_run:
                log.write(Text(f"⚙ config ×{self._cfg_run}",
                               style=theme.DIM))
                self._cfg_run = 0
            speaker = ("you" if name == "ChatText"
                       else "companion" if name in ("VoiceLoopComplete",
                                                    "ReplyText")
                       else "sys")
            if (name == "ChatText"
                    and self._last_speaker not in (None, "you")):
                log.write(_SEP)   # subtle break between turns
            if name == "ReplyText":
                # F2 ORDERING: her text, rendered the moment the LLM
                # finished — before TTS. The late VoiceLoopComplete for
                # this turn then prints only the metrics strip.
                self._pending_reply = True
                self._last_speaker = "companion"
                log.write(_line(ev, PERSONA.current.key))
                continue
            if name == "VoiceLoopComplete":
                # F2 ORDERING: the reply bubble already printed (ReplyText);
                # this late event carries the measured stage timings, so
                # render the dim metrics strip instead of repeating text.
                # _pending_reply survives across polls (TTS join can take
                # longer than one poll cycle).
                if self._pending_reply:
                    data = ev.get("data") or {}
                    stats = _metrics_line(data)
                    if stats is not None:
                        log.write(stats)
                    # Item-2: measured stages the strip doesn't carry.
                    detail = _metrics_detail(data)
                    if detail is not None:
                        log.write(detail)
                    self._pending_reply = False
                    self._last_speaker = "companion"
                    continue
            log.write(_line(ev, PERSONA.current.key))
            self._last_speaker = speaker
        # no scroll_end call: RichLog auto_scroll pins the tail while
        # we're at the bottom, and leaves you alone when scrolled up.

    def _turn_refresh(self, now: float) -> None:
        """Item-1: visible turn state machine as a live one-line state.

        listening → (gate truth) hearing you → thinking → speaking,
        with the LLM-done moment and a T+ tick while thinking. Re-derived
        from engine truth every poll; the #chat-turn Static updates in
        place, so the transcript log stays a transcript (no flicker, no
        log flooding). Mirrors the dash panel's gate-truth treatment
        (vad_gate.is_speech from /debug/wake), degrading to the
        stats.vad confidence heuristic when no gate data arrives.
        """
        try:
            tts = bool(ENGINE.tts_playing())
        except EngineOffline:
            tts = False
        try:
            stats = ENGINE.stats() or {}
        except EngineOffline:
            stats = {}
        try:
            gate = ENGINE.vad_debug() or {}
        except EngineOffline:
            gate = {}
        if not isinstance(gate, dict):
            gate = {}
        if not gate.get("vad_gate") and stats.get("vad_gate"):
            gate = stats
        in_speech = bool((gate.get("vad_gate") or {}).get("is_speech"))
        gate_present = bool(gate.get("vad_gate") or stats.get("vad_gate"))
        hearing = (in_speech if gate_present
                   else float((stats.get("vad") or {}).get("confidence", 0) or 0) > 0.5)
        if self._turn_active and not self._llm_done and tts:
            # Interleaved truth: TTS is speaking the first sentences while
            # the LLM is still generating the rest.
            line = Text.assemble(
                ("✧ thinking ", theme.ACCENT),
                ("· ", theme.DIM),
                ("♪ speaking…", theme.HEALTHY))
        elif tts:
            line = Text("♪ speaking…", style=theme.HEALTHY)
        elif self._turn_active and not self._llm_done:
            elapsed = max(0.0, now - self._turn_start)
            line = Text.assemble(
                ("✧ thinking… ", theme.ACCENT),
                (f"T+{elapsed:.1f}s", theme.DIM))
        elif hearing:
            line = Text("◉ hearing you", style=theme.WAITING)
        else:
            line = _idle_turn_line()
        rendered = line.plain
        if rendered != self._turn_cached:
            self._turn_cached = rendered
            self.query_one("#chat-turn", Static).update(line)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "chat-input":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        log = self.query_one("#chat-log", RichLog)
        if self._primed:
            log.clear()
            self._primed = False
        # ── B5: slash commands (local logic; engine commands POST /chat) ──
        if text == "/help":
            log.write(
                "[b]commands[/b]\n"
                f"  [{theme.DIM}]/help[/]    this list\n"
                f"  [{theme.DIM}]/persona[/] show · /persona <moonlight|"
                "zero_two> set\n"
                f"  [{theme.DIM}]/mute[/]     toggle outbound audio\n"
                f"  [{theme.DIM}]/memory[/]   what she remembers (live)\n"
                f"  [{theme.DIM}]/clear[/]    clear transcript")
            return
        if text == "/persona" or text.startswith("/persona "):
            # one persona code path: PERSONA engine (persist + crossfade +
            # engine /config notify) — the page keeps no drifting copy.
            want = text[9:].strip().lower()
            if not want:
                log.write(f"{STATUS_GLYPH['idle']} persona is "
                          f"{PERSONA.current.key}")
            elif want not in PERSONAS:
                # user text → Text object, never a markup string
                log.write(Text.assemble(
                    ("▲ ", theme.WAITING),
                    (f"unknown persona {want!r} — moonlight | zero_two",
                     theme.MUTED)))
            else:
                # PERSONA.set does file persist + engine /config POST
                # (2s timeout) — off the UI thread; the ack lands async.
                self._persona_worker(log, want)
            return
        if text == "/mute":
            # Per-session override; the F5 board row "Chat audio replies"
            # sets the engine default this starts from.
            self._muted = not self._muted
            state = "muted" if self._muted else "voice on"
            glyph = STATUS_GLYPH["warn"] if self._muted else STATUS_GLYPH["ok"]
            log.write(f"{glyph} {state}")
            return
        if text == "/memory":
            # live /memory read (2s HTTP) — off the UI thread
            self._memory_worker(log)
            return
        if text == "/clear":
            log.clear()
            self._last_speaker = None
            log.write(f"{STATUS_GLYPH['idle']} transcript cleared")
            return
        # user echo arrives via the poll (ChatText) — the engine ring is
        # the single source of truth for the transcript. wait=False → the
        # engine 202s immediately; the 2s HTTP timeout is the worst case,
        # still off the UI thread (see _send_worker below).
        self._send_worker(log, text)

    @work(thread=True, exclusive=True)
    def _send_worker(self, log: RichLog, text: str) -> None:
        """Blocking engine POST — never on the UI thread (UI-freeze fix).

        `log` is captured on the UI thread in on_input_submitted —
        widgets are never queried from worker threads.
        """
        try:
            ENGINE.chat(text, persona=PERSONA.current.key,
                        speak=not self._muted, wait=False)
            # LINKED SIGNAL (2026-09-13): the panels are one body — if the
            # wake/voice engine is OFF while chatting, say so here instead
            # of silently text-only (user: "if voice off ... persona tell
            # that engine off").
            if not self._muted:
                try:
                    import json as _json, urllib.request as _ur
                    with _ur.urlopen("http://127.0.0.1:8760/config",
                                     timeout=1) as _r:
                        _st = _json.loads(_r.read())
                    if not _st.get("voice_loop", True):
                        self.app.call_from_thread(
                            log.write,
                            f"{STATUS_GLYPH['idle']} ⚡ voice engine OFF — "
                            f"wake-word talk disabled; engine: "
                            f"{_st.get('tts_engine', '?')}")
                except Exception:
                    pass
        except EngineOffline:
            self.app.call_from_thread(
                log.write,
                f"{STATUS_GLYPH['err']} send failed — engine offline")

    @work(thread=True, exclusive=True)
    def _persona_worker(self, log: RichLog, want: str) -> None:
        """/persona <key> — PERSONA.set POSTs /config (2s) off the UI thread."""
        PERSONA.set(want)  # no-op if already active
        self.app.call_from_thread(
            log.write,
            f"{STATUS_GLYPH['ok']} persona → {PERSONA.current.key}")

    @work(thread=True, exclusive=True)
    def _memory_worker(self, log: RichLog) -> None:
        """/memory — 2s HTTP read rendered off the UI thread."""
        try:
            mem = ENGINE.memory() or {}
            keys = [(k, v) for k, v in mem.items()
                    if not isinstance(v, (dict, list))]
            body = "  ".join(f"{k}={v}" for k, v in keys[:8]) \
                or "(empty)"
            line = Text.assemble(("◉ ", theme.HEALTHY),
                                 ("memory — ", theme.MUTED),
                                 (body, ""))
        except EngineOffline:
            line = Text.assemble(("✗ ", theme.FAILED),
                                 ("memory — engine offline", theme.MUTED))
        self.app.call_from_thread(log.write, line)
