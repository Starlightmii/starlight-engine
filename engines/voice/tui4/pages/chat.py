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
import re
import time
from collections import deque

from rich.text import Text
from textual import work  # 0.89.1: `textual.work` module does not exist
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Input, RichLog, Sparkline, Static

from ..engine import ENGINE, EngineOffline
from .. import theme
from ..persona import PERSONA, PERSONAS
from ..theme import STATUS_GLYPH
from .dash import _f   # one shared lenient /stats|/perf float reader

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

# Syslog, not conversation. These used to interleave with the transcript
# (a real session read: ASRSwapRestart, SysmonAlert, ASRRecovered x3 each)
# so the chat was half journal. They still arrive on the same ring and are
# still counted — they just render as ONE tally line, and `E` flushes the
# full text on demand (the hidden debug overlay).
SYS_NOISE = frozenset(("ASRSwapRestart", "SysmonAlert", "ASRRecovered",
                       "ConfigChanged", "DaemonRestart", "VRAMEvict"))
TURNS_SHOWN = 10
# `E` dump cap — the raw syslog tail, bounded so a long ring can't flood
# the transcript it is meant to keep clean.
DEBUG_TAIL = 12
# Leading-only, per line — mirrors voice_loop._WORKER_TAG_RE (issue #26).
_VOICE_TAG_RE = re.compile(r"^\s*\[voice:\s*[a-zA-Z_0-9]+\s*\]\s*", re.I)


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
    for ev, eid in zip(events, ids, strict=True):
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


def _metrics_line(data: dict, mode: str = "") -> Text | None:
    """P0 per-turn badge strip: measured truth from the turn's stage_ms
    (HOLO-DECK H2) plus the wall latency.

    Every field is optional. The engine only fills stage_ms on the voice
    loop, so a TYPED turn with no TTS join prints w/s + total instead of
    an empty strip — the old version returned None whenever stage_ms was
    empty, which is why F2 showed no timing at all. `w/s` is a token-rate
    PROXY (words/s), labelled honestly: the engine emits no token counts.
    """
    sm = data.get("stage_ms") or {}
    lat = _f(data.get("latency"))
    resp = data.get("response") or ""
    parts = []
    if sm.get("llm_ttft_ms") is not None:
        parts.append(f"⚡ ttft {sm['llm_ttft_ms']}ms")
    if lat and resp:
        parts.append(f"{len(resp.split()) / lat:.1f} w/s")
    if sm.get("tts_first_sentence_ms") is not None:
        parts.append(f"🔊 {sm['tts_first_sentence_ms'] / 1000:.2f}s")
    if sm.get("first_audio_out_ms") is not None:
        parts.append(f"audio {sm['first_audio_out_ms'] / 1000:.2f}s")
    if lat:
        parts.append(f"⏱ {lat * 1000:.0f}ms")
    if mode:
        parts.append(f"src {mode.upper()}")
    return Text("  ·  ".join(parts), style=theme.DIM) if parts else None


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


def _clean_reply(text: str) -> str:
    """Strip the engine's per-line `[voice: name]` routing directive from
    displayed text. The tag is a TTS-routing control line — voice_loop's
    own docstring: 'stripped and never spoken aloud' — but the engine
    logs the RAW LLM output in ReplyText / VoiceLoopComplete, so it was
    leaking into the transcript (live repro: `[voice: Qiqi] telemetry`).
    Leading-only per line, same shape as voice_loop._WORKER_TAG_RE:
    mid-sentence brackets are user text, not directives."""
    if "[voice:" not in text.lower():
        return text
    return "\n".join(
        _VOICE_TAG_RE.sub("", ln) for ln in text.splitlines())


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
        body = _clean_reply(data.get("text") or "")
        return Text.assemble((f"{p.glyph} {p.key}  ", p.accent), (body, ""))
    if name == "VoiceLoopComplete":
        p = PERSONAS.get(persona_key, PERSONAS["moonlight"])
        body = _clean_reply(data.get("response") or data.get("transcript") or "")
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
        with Horizontal(id="chat-body"):
            with Vertical(id="chat-main"):
                log = RichLog(id="chat-log", markup=True, highlight=False,
                              wrap=True, max_lines=SCROLLBACK)
                log.can_focus = False  # view-only scrollback; Tab → input
                yield log
                # Item-1: live turn-state line — listening→thinking→
                # speaking, updated in place every poll (the log stays a
                # transcript).
                yield Static("", id="chat-turn")
                with Horizontal(id="chat-bar"):
                    yield Input(placeholder=HINTS[0], id="chat-input")
            # P1: fills the empty right third. Values from /perf only —
            # no engine writes, and it degrades to the last render when
            # the endpoint is absent.
            with Vertical(id="chat-rail"):
                yield Static("", id="rail-body")
                yield Sparkline([], id="spark-lat")
                yield Sparkline([], id="spark-ttft")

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
        # P2: syslog tally (name → count) + dirty flag, flushed when the
        # conversation resumes.
        self._noise: dict = {}
        self._noise_dirty = False
        self._rail_cached = ""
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

    def _flush_noise(self, log: RichLog) -> None:
        """P2: collapse the syslog tally into one dim line.

        Ordered loudest-first so a recovery storm leads with what broke.
        Cleared after the write, so a quiet conversation shows one tally
        per burst instead of one per poll.
        """
        self._noise_dirty = False
        if not self._noise:
            return
        tally = " · ".join(f"{n} ×{c}" for n, c in
                           sorted(self._noise.items(),
                                  key=lambda kv: -kv[1]))
        self._noise.clear()
        log.write(Text(f"⚙ {tally}  ·  E for detail", style=theme.DIM))

    def _render_rail(self) -> None:
        """P1: right-hand TURN TELEMETRY from GET /perf (read-only).

        /perf is the only endpoint exposing stage_ms and the rolling
        avg/best/worst; /stats has no timings and /resources is a 404.
        Cached on rendered text so a 2 Hz poll against a static rail
        costs one comparison, not a repaint.
        """
        try:
            perf = ENGINE.perf() or {}
        except EngineOffline:
            return
        turns = perf.get("turns") or []
        avg = perf.get("avg_stage_ms") or {}
        rows = []
        if avg.get("llm_ttft_ms") is not None:
            rows.append(f"ttft   {avg['llm_ttft_ms']}ms")
        if avg.get("tts_first_sentence_ms") is not None:
            rows.append(f"tts    {avg['tts_first_sentence_ms']}ms")
        if avg.get("first_audio_out_ms") is not None:
            rows.append(f"audio  {avg['first_audio_out_ms']}ms")
        if perf.get("avg_total_ms"):
            rows.append(f"total  {perf['avg_total_ms']}ms")
        if perf.get("best_total_ms") and perf.get("worst_total_ms"):
            rows.append(f"       best {perf['best_total_ms']}"
                        f" / worst {perf['worst_total_ms']}")
        body = "\n".join(rows) if rows else "(no timed turns yet)"
        head = (f"TURN TELEMETRY\nn {perf.get('turn_count', 0)}"
                f"  ·  last {min(len(turns), TURNS_SHOWN)}\n")
        if body != self._rail_cached:
            self._rail_cached = body
            self.query_one("#rail-body", Static).update(head + body)
        # Sparklines: total latency + ttft over the last TURNS_SHOWN
        # turns (oldest→newest). Capped by the slice.
        recent = turns[-TURNS_SHOWN:]
        # Floats straight through — Sparkline takes numbers, so the int()
        # coercion (and its untrusted-JSON failure mode) is unnecessary.
        lat = [_f(t.get("total_ms")) for t in recent]
        ttft = [_f((t.get("stage_ms") or {}).get("llm_ttft_ms"))
                for t in recent]
        if lat:
            self.query_one("#spark-lat", Sparkline).data = lat
        if ttft and any(ttft):
            self.query_one("#spark-ttft", Sparkline).data = ttft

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
        self._render_rail()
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
            # P2 SYSLOG → TALLY: ASRSwapRestart / SysmonAlert /
            # ASRRecovered / ConfigChanged used to interleave with the
            # conversation, so the transcript read as half journal. They
            # still arrive on the same ring and are still counted — they
            # just collapse into one dim tally, flushed the moment real
            # conversation resumes. Full detail stays on F6 doctor.
            if name in SYS_NOISE:
                self._noise[name] = self._noise.get(name, 0) + 1
                self._noise_dirty = True
                continue
            if self._noise_dirty:
                self._flush_noise(log)
            speaker = "you" if name == "ChatText" else "companion" if name in (
                "VoiceLoopComplete", "ReplyText") else "sys"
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
                # F2 ORDERING: her text renders the moment the LLM
                # finishes (ReplyText, when the engine emits it — it
                # does NOT on the text-input path); the late
                # VoiceLoopComplete then contributes only the metrics
                # strip instead of repeating the text.
                #
                # ROOT CAUSE of "no per-turn timing in F2": this branch
                # only fired when _pending_reply was True, i.e. when a
                # ReplyText had arrived. The live engine emits
                # VoiceLoopComplete straight from the /chat text path
                # with NO ReplyText, so _pending_reply stayed False, the
                # branch fell through to the generic _line() render, and
                # the strip never printed for a typed turn. Detect the
                # first-completion case too, keyed on whether the reply
                # text already went out.
                data = ev.get("data") or {}
                if not self._pending_reply:
                    log.write(_line(ev, PERSONA.current.key))
                try:
                    mode = (ENGINE.stats() or {}).get("llm_mode") or ""
                except EngineOffline:
                    mode = ""
                stats = _metrics_line(data, mode)
                if stats is not None:
                    log.write(stats)
                detail = _metrics_detail(data)
                if detail is not None:
                    log.write(detail)
                self._pending_reply = False
                self._last_speaker = "companion"
                continue
            log.write(_line(ev, PERSONA.current.key))
            self._last_speaker = speaker
        # A burst of PURE syslog leaves the pane blank (the ring can be
        # 100% ConfigChanged/ASRSwapRestart — measured: 50/50 noise), and
        # `continue` on every event means the tally would sit unflushed
        # until real conversation resumes, i.e. never. That is the exact
        # "silent corpse" F2 must not become — so flush the tally at the
        # end of the pass instead of only on the next real line.
        if self._noise_dirty:
            self._flush_noise(log)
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
                   else _f((stats.get("vad") or {}).get("confidence")) > 0.5)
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
                    # ENGINE.config() reuses the shared JSON reader instead
                    # of a second raw urllib pair in the middle of the page.
                    from ..engine import _get as _eng_get
                    _st = _eng_get("/config") or {}
                    if not _st.get("voice_loop", True):
                        self.app.call_from_thread(
                            log.write,
                            f"{STATUS_GLYPH['idle']} ⚡ voice engine OFF — "
                            f"wake-word talk disabled; engine: "
                            f"{_st.get('tts_engine', '?')}")
                except Exception as e:
                    # non-fatal probe: the turn already went out
                    print(f"[chat] voice-state probe failed: {e}")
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
