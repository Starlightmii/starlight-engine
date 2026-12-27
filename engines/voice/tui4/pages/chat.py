"""F2 Chat & personas — conversation blocks + humanised Events card.

Data: GET /events → engine ring buffer (ChatText, VoiceLoopComplete,
VoiceLoopError …). Enter sends via POST /chat (speak in background).
/persona switches the outbound persona; /mute stops outbound audio.

Kit F2 (2026-10-19): the transcript is conversation-only, one block per
message in the kit's two lanes — `▎ you` indented 18 (cyan wide-border
tick), `▎ persona` flush left under a `$surface` band that stops 18 cells
before the right edge, text below in both. Blocks are back-to-back (the
kit's `margin-bottom: 1` is cancelled by Textual's margin-longhand
cascade, see _block). VoiceLoopComplete appends her
per-reply latency chips (e2e + asr/llm/tts, design number format,
stage-tinted values, band continued — written AFTER her text to keep the
ReplyText ordering fix). Every other ring event is humanised into the
Events card on the right — kind-coloured, cropped not wrapped (kit
EventList), consecutive repeats folded ×N (speech cyan · silence grey ·
wake pink · command lav · final mint · sysmon amber · config grey). `e`
hides the card, `shift+e` dumps the raw syslog tail into the transcript,
`y` copies her last reply.

Item-1 (round 5): the live turn state above the input —
listening → hearing → thinking (with T+ tick) → speaking, re-derived
from engine truth every poll and updated in place; the RichLog stays a
pure transcript. Hearing renders the kit PartialLine (round 2): `▎ ◉
hearing  live` over a two-line block in the you lane on the secondary
6% band — the prefix that persisted across partial updates is committed,
the fresh tail provisional + cyan `▍` (glued, the leading space lives in
the provisional, as in the kit render).

Realtime-UX pass (2026-10-19): barge-in aborts render a "⏹ interrupted"
frame (the engine publishes `aborted` on VoiceLoopComplete).

Scrollback cap: the RichLog keeps the last SCROLLBACK (400) rendered
lines — a gentle trim where the oldest lines fade out first. Nothing is
re-fetched or re-rendered; the widget just forgets lines past the cap.
"""
from __future__ import annotations

import os
import re
import time
from contextlib import suppress
from collections import deque

from rich.cells import cell_len
from rich.text import Text
from textual import work  # 0.89.1: `textual.work` module does not exist
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import Input, Static

from ..composer import Composer
from ..engine import ENGINE
from ..store import STORE
from .. import theme
from ..persona import PERSONA, PERSONAS
from ..theme import STATUS_GLYPH
from .dash import _f, _fmt_e2e   # shared lenient float reader + number format

# Gentle scrollback cap — same policy as dash's EventFeed. RichLog drops
# the OLDEST lines past this count (keep-last-N trim); 400 lines ≈ 100+
# turns with separators.
SCROLLBACK = 400

# Placeholder rotation — one hint at a time in the input line (kit copy).
HINTS = ("Press / or Enter to type a message",
         "F11 — power and wake lock",
         "/persona jarvis · cat · default",
         "/memory — what she remembers",
         "/mute — quiet her voice",
         "/help — all commands")
HINT_MS = 8000

# Message blocks (kit F2): `▎` (the kit's wide border-left glyph) under
# the committed-you cyan / her accent; the caption uses the same tick.
# Bar + space are 2 cells, so bodies sit 2 deeper than the bar edge.
# The transcript used to hard-code the night palette (70 sites) — so in
# dawn / nord / rose-dawn the bars, the caption and the event rows stayed
# night-coloured on a light page. The palette is now read from the app's
# CURRENT theme and refreshed on every paint.
_P: dict = {}
# The palette values as plain module constants — the render helpers are
# module-level, so they cannot reach pal(app) themselves.
_C_CYAN = theme.CYAN
_C_LAV = theme.LAV
_C_PINK = theme.PINK
_C_MINT = theme.MINT
_C_AMBER = theme.AMBER
_C_ROSE = theme.ROSE
_C_FAINT = theme.NIGHT_FAINT
_C_MUTED = theme.NIGHT_MUTED
_C_SURFACE = theme.NIGHT_SURFACE
_C_BG = theme.NIGHT_BG
_C_TEXT = theme.NIGHT_TEXT


def _sync_palette(app) -> None:
    """Refresh the module palette from the app's live theme."""
    from ..kitwidgets import pal
    p = pal(app)
    _P.update({
        "cyan": p["cyan"], "lav": p["lav"], "pink": p["pink"],
        "mint": p["mint"], "amber": p["amber"], "rose": p["rose"],
        "text": p["text"], "muted": p["muted"], "faint": p["faint"],
        "line": p["line"], "surface": p["surface"], "bg": p["bg"],
        "panel": p["panel"], "signature": p["signature"],
    })
    global _BAR_YOU, _C_CYAN, _C_LAV, _C_PINK, _C_MINT, _C_AMBER
    global _C_ROSE, _C_FAINT, _C_MUTED, _C_SURFACE, _C_BG, _C_TEXT
    _C_CYAN, _C_LAV, _C_PINK = p["cyan"], p["lav"], p["pink"]
    _C_MINT, _C_AMBER, _C_ROSE = p["mint"], p["amber"], p["rose"]
    _C_FAINT, _C_MUTED = p["faint"], p["muted"]
    _C_SURFACE, _C_BG, _C_TEXT = p["surface"], p["bg"], p["text"]
    _BAR_YOU = theme.blend(p["cyan"], p["bg"], .70)


_BAR_YOU = theme.blend(_C_CYAN, _C_BG, .70)
# Lane geometry (kit app.tcss): `.msg.you { margin-left: 18 }`,
# `.msg.her { margin-right: 18; background: $surface }`. RichLog has no
# per-row CSS boxes, so the lanes are painted into the Text: margins as
# padding, the her band as a base `on` style + right-fill to the lane
# edge (a band that ends mid-row reads as a bug, not a style).
_YOU_X = 18
_HER_MARGIN = 18
# The transcript's own chrome (theme.tcss `#chat-log`: no border, padding
# 0 3 — the kit's convo is borderless), left and right. In-log lanes are
# painted in the log's CONTENT frame; the #chat-turn Static sits outside
# the log, so its caption adds _LOG_X to line up with the blocks above it.
_LOG_X = 3

# Events card filter — the transcript renders the conversation, the card
# renders the bus. Conversation events never enter the card; per-sentence
# TTS/LLM chatter and partial spam never enter either.
_TRANSCRIPT_EVENTS = frozenset(
    ("ChatText", "ReplyText", "VoiceLoopComplete", "VoiceLoopError"))
_CARD_SKIP = _TRANSCRIPT_EVENTS | frozenset((
    "VoiceLoopStart", "ASRPartial", "LLMStarted", "LLMToken", "LLMFinished",
    "TTSStarted", "TTSFinished", "TTSSentencePlayed", "TurnComplete"))
# Card row budget — 30 rows ≈ the tallest card the 120×40 target fits.
EVENT_ROWS = 30


def _ts(ev: dict) -> str:
    """HH:MM:SS wall clock for a turn-opening line ('' when unstamped).

    Turn gutter: boundaries get a dim timestamp so a long transcript is
    scannable in time without stamping every metrics/detail row."""
    ts = _f(ev.get("timestamp"))
    return time.strftime("%H:%M:%S", time.localtime(ts)) if ts > 0 else ""


def _wrap_plain(text: str, width: int) -> list[str]:
    """Word-wrap plain text to `width` cells (hard-breaks long words).

    RichLog would wrap for us, but a wrapped row loses the lane's right
    fill — the her band would end mid-row. Message bodies are therefore
    pre-wrapped inside their lane and each row right-filled to the lane
    edge (cell_len, so emoji/CJK count what they occupy).
    """
    out: list[str] = []
    for logical in (text or "").split("\n"):
        cur = ""
        for word in logical.split(" "):
            cand = f"{cur} {word}" if cur else word
            if cell_len(cand) <= width:
                cur = cand
                continue
            if cur:
                out.append(cur)
            while cell_len(word) > width:
                out.append(word[:width])
                word = word[width:]
            cur = word
        out.append(cur)
    return out


def _lane_fill(line: Text, target: int, bg: str, start: int = 0) -> None:
    """Right-fill one lane row to `target` cells under the band colour
    (kit `.msg.her` background) — the fill is part of the band.

    The band is a span from `start`, not the Text's base style: the
    caption line is painted in the screen frame and its 21-cell inset
    must stay page-background (kit `.msg.you` margin, not band)."""
    pad = target - cell_len(line.plain)
    if pad > 0:
        line.append(" " * pad)
    if bg:
        line.stylize(f"on {bg}", start)


def _block_text(name: str, name_style: str, bar: str, bar_style: str,
                ts: str, body: str, *, width: int, left: int, right: int,
                bg: str, chips: Text | None = None) -> Text:
    """One message block: `bar name  HH:MM:SS` over the body at the
    lane's content edge, wrapped + right-filled to the lane boundary.

    Geometry mirrors the kit box: bar at `left`, content at `left + 2`
    (border + padding), band out to `width - right`. A width too small
    to lane (boot / unlaid-out page) degrades to the plain two-line form.
    """
    lane = width - left - right if width else 0
    lines: list[Text] = []
    head = Text(" " * left)
    head.append(f"{bar} ", style=bar_style)
    head.append(name, style=name_style)
    if ts:
        head.append(f"  {ts}", style=_C_FAINT)
    if chips is not None:
        # the kit inlines the latency chips on the header line
        head.append_text(chips)
    lines.append(head)
    lanned = lane >= 12
    rows = (_wrap_plain(body, lane - 2) if lanned
            else (body or "").split("\n"))
    # The kit's wide-left border paints the bar on EVERY row of the block
    # (verified goal-02 pixels: the you body row still carries `▎` at
    # col21) — so the body repeats bar + one-cell pad at `left`.
    for ln in rows:
        row = Text(" " * left)
        row.append(f"{bar} ", style=bar_style)
        row.append(ln)
        lines.append(row)
    if bg and lanned:
        for row in lines:
            _lane_fill(row, left + lane, bg)
    out = Text()
    for i, row in enumerate(lines):
        if i:
            out.append("\n")
        out.append_text(row)
    return out

# Syslog, not conversation. These used to interleave with the transcript
# (a real session read: ASRSwapRestart, SysmonAlert, ASRRecovered x3 each)
# so the chat was half journal. They still arrive on the same ring and are
# still counted — they just render as ONE tally line, and `E` flushes the
# full text on demand (the hidden debug overlay).
SYS_NOISE = frozenset(("ASRSwapRestart", "SysmonAlert", "ASRRecovered",
                       "ConfigChanged", "DaemonRestart", "VRAMEvict"))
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


def _lat_key(ms: float) -> str:
    """Kit latency budget: ≤1.5 s mint · ≤3 s amber · else rose."""
    return (_C_MINT if ms <= 1500 else
            _C_AMBER if ms <= 3000 else _C_ROSE)


def _metrics_line(data: dict) -> Text | None:
    """Per-reply latency chips (kit F2): the speech total + asr/llm/tts.

    The headline is the sum of the stages the chip lists, so the
    breakdown beside it adds up to the number above it; the engine's wall
    `latency` (which also carries the audio residual) is the fallback
    for a turn that reports no stages. The full turn is the dash
    waterfall's row, which shows the residual as its own lane.

    Stage values are tinted toward their stage colour, labels stay faint —
    one colour = one meaning. Returns None when nothing was measured: an
    empty strip would be noise.

    Written by VoiceLoopComplete AFTER her text block (the ReplyText
    ordering fix) — the chips land in her message's HEADER.
    """
    sm = data.get("stage_ms") or {}
    lat = _f(data.get("latency"))
    stages = (("asr", _f(sm.get("asr_ms")), _C_CYAN),
              ("llm", _f(sm.get("llm_ttft_ms")), _C_LAV),
              ("tts", _f(sm.get("tts_first_sentence_ms")), _C_PINK))
    # The headline is the sum of the stages the chip LISTS (kit F2:
    # '1.1 s  asr 31 ms  llm 702 ms  tts 388 ms' — 31+702+388), so the
    # breakdown beside it adds up to the number above it. The FULL turn
    # (the stages plus the audio residual) is the dash waterfall's row,
    # which shows that residual as its own lane.
    total = sum(v for _n, v, _c in stages if v > 0) or (
        lat * 1000 if lat > 0 else 0)
    parts: list = [("   ", "")]
    if total > 0:
        parts.append((_fmt_e2e(total), f"bold {_lat_key(total)}"))
    for name, v, col in stages:
        if v > 0:
            parts.append((f"  {name} ", _C_FAINT))
            parts.append((_fmt_e2e(v), theme.blend(col, _C_SURFACE,
                                                   .75)))
    if len(parts) == 1:
        return None
    return Text.assemble(*parts)


def _caption_split(prev: str, cur: str) -> tuple[str, str]:
    """Two-tone live caption (kit F2): the prefix of `cur` that survived
    the previous partial is committed (plain text), the fresh tail is
    provisional (italic muted) + `▍`. Snapped to a word boundary so the
    committed half never ends mid-word; the boundary space stays with the
    provisional (the kit's demo data has it there), which is why the
    caret hugs the last word. No previous partial → the whole caption is
    provisional (a first partial has proven nothing yet)."""
    if not prev or not cur:
        return "", cur
    n = 0
    for a, b in zip(prev, cur):
        if a != b:
            break
        n += 1
    cut = cur.rfind(" ", 0, min(n + 1, len(cur)))
    if cut < 0:
        return "", cur
    return cur[:cut], cur[cut:]


def _event_row(ev: dict) -> tuple[str, str, str] | None:
    """One ring event → (kind, colour, humanised detail) for the Events
    card, or None when the event belongs elsewhere (conversation,
    per-sentence chatter — see _CARD_SKIP). Rounded numbers, honest
    labels, one colour per kind; unknown events stay visible, quietly."""
    name = ev.get("event", "")
    if name in _CARD_SKIP:
        return None
    d = ev.get("data") or {}
    if name == "SpeechDetected":
        return "speech", _C_CYAN, f"conf {_f(d.get('confidence')):.2f}"
    if name == "SilenceDetected":
        sem = d.get("semantic_complete")
        tail = (" · complete" if sem else
                " · not complete") if sem is not None else ""
        return "silence", _C_FAINT, f"{_f(d.get('duration')):.2f} s{tail}"
    if name == "WakeDetected":
        return ("wake", _C_PINK,
                f"{d.get('persona', '?')} · {_f(d.get('confidence')):.2f}")
    if name == "ClapWake":
        return "wake", _C_PINK, f"{d.get('claps', '?')} claps"
    if name == "WakeMiss":
        heard = str(d.get("transcript") or "")[:20]
        return "wake", _C_PINK, f"miss · {heard}" if heard else "miss"
    if name == "SpeakerVerified":
        det = f"{_f(d.get('score')):.2f}" + (" · cached" if d.get("cached")
                                             else "")
        return "verify", _C_FAINT, det
    if name == "SpeakerRejected":
        return "verify", _C_ROSE, f"{_f(d.get('score')):.2f} rejected"
    if name == "CommandReady":
        dur = _f(d.get("duration"))
        det = f"{dur:.2f} s" if dur > 0 else "ready"
        smp = d.get("samples")
        if isinstance(smp, int) and smp > 0:
            det += f" · {smp:,}".replace(",", " ") + " samples"
        return "command", _C_LAV, det
    if name == "ASRCompleted":
        lat = _f(d.get("latency_ms")) or _f(d.get("latency")) * 1000
        return "final", _C_MINT, (f"{lat:.0f} ms · flush" if lat > 0
                                     else "flush")
    if name == "STTFinal":
        return "final", _C_MINT, "transcript received"
    if name == "ASRTimeout":
        return "asr", _C_AMBER, "timeout"
    if name == "ASRRetry":
        return "asr", _C_FAINT, "retry"
    if name == "ASRSwapRestart":
        return "asr", _C_FAINT, "swap restart"
    if name == "ASRRecovered":
        return "asr", _C_MINT, "recovered"
    if name == "UserInterrupted":
        return "barge", _C_AMBER, str(d.get("reason") or "interrupted")[:24]
    if name == "AgentProgress":
        return "agent", _C_LAV, str(d.get("text") or "working")[:60]
    if name == "VoiceLoopOff":
        heard = str(d.get("transcript") or "")[:20]
        return "voice", _C_AMBER, f"off · {heard}" if heard else "off"
    if name == "SysmonAlert":
        return ("sysmon", _C_AMBER,
                str(d.get("text") or d.get("key") or "")[:30])
    if name == "voice_load_alert":
        return "sysmon", _C_AMBER, str(d.get("text") or "load")[:30]
    if name == "ConfigChanged":
        if "changed" in d:
            changed = d["changed"]
            if isinstance(changed, dict):
                d = changed
            else:
                return "config", _C_MUTED, "settings updated"
        k = next(iter(d.items()), None)
        if k is None:
            return "config", _C_MUTED, "changed"
        # Settings can contain private text. Show the setting, never the value.
        return "config", _C_MUTED, f"{k[0]} changed"
    if name == "VRAMEvict":
        return "gpu", _C_AMBER, "vram evict"
    return "event", _C_FAINT, str(name)


def _idle_turn_line() -> Text:
    """Item-1: the turn state line's resting state — the engine idles
    listening. Rendered at mount so the compose-only frame (and the
    frozen golden, which never ticks a poll on a non-active page) shows
    a truthful state instead of a blank line; the first live poll
    re-derives it from engine truth. Leads with the log's own inset
    (_LOG_X) so every turn line sits in the transcript's text column."""
    return Text(" " * _LOG_X + "○ listening", style=_C_FAINT)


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


def _line(ev: dict, persona_key: str = "moonlight", width: int = 0,
          chips: Text | None = None) -> Text:
    """One conversation event → a styled message block (kit F2).

    Text objects (not markup strings) so user/engine text can never
    inject Rich markup — a stray `[x]` used to raise MarkupError.
    Header: `▎ you` cyan / `▎ persona` in the persona accent + faint
    HH:MM:SS; body under the bar. `width` is the transcript's content
    width in cells — lanes need it (you indented 18, her banded); 0
    degrades to the flush two-line form (boot / unlaid-out page)."""
    name = ev.get("event", "?")
    data = ev.get("data") or {}
    indent = min(_YOU_X, max(0, width // 4)) if width else _YOU_X
    margin = min(_HER_MARGIN, max(0, width // 4)) if width else _HER_MARGIN
    if name == "ChatText":
        return _block_text(
            "you", f"bold {_C_CYAN}", "▎", _BAR_YOU, _ts(ev),
            data.get("text") or "", width=width, left=indent, right=0,
            bg="")
    if name == "ReplyText":
        # F2 ORDERING FIX: reply text event, fired by voice_loop the moment
        # the LLM finishes — BEFORE TTS playback joins. Renders her block
        # immediately; the later VoiceLoopComplete AMENDS that same block
        # with the latency chips (kit: the chips sit in the header), so
        # the text never duplicates.
        p = PERSONAS.get(persona_key, PERSONAS["moonlight"])
        return _block_text(
            p.key, f"bold {_C_PINK if _P.get('signature') else p.accent}", "▎", _C_PINK, _ts(ev),
            _clean_reply(data.get("text") or ""), width=width, left=0,
            right=margin, bg=_C_SURFACE, chips=chips)
    if name == "VoiceLoopComplete":
        p = PERSONAS.get(persona_key, PERSONAS["moonlight"])
        response = data.get("response") or ""
        if not response:
            # Empty turn (wake-miss / dropped utterance): the payload's
            # transcript is what the ENGINE HEARD from the user — never her
            # reply. Rendering it under her name+accent made the user's own
            # STT read as "zero_two speaking" (2026-10-18). It is still
            # the user's voice, so it sits in the you lane.
            heard = _clean_reply(data.get("transcript") or "")
            if heard:
                head = Text(" " * indent)
                head.append("▎ ", style=_BAR_YOU)
                head.append("◉ heard", style=_C_FAINT)
                head.append(f"  {heard}", style=_C_MUTED)
                if chips is not None:
                    # the turn's own timing — this note is the only trace
                    # of a turn she did not answer
                    head.append_text(chips)
                return head
            return Text("○  No transcript or reply", style=_C_FAINT)
        return _block_text(
            p.key, f"bold {_C_PINK if _P.get('signature') else p.accent}", "▎", _C_PINK, _ts(ev),
            _clean_reply(response), width=width, left=0,
            right=margin, bg=_C_SURFACE, chips=chips)
    if name == "VoiceLoopError":
        return Text.assemble(("✗ ", _C_ROSE),
                             (data.get("error") or "", _C_MUTED))
    misc = " ".join(f"{k}={v}" for k, v in list(data.items())[:2])
    return Text(f"· {name} {misc[:60]}", style=_C_FAINT)


class _Message(Static):
    """Keep just the fields needed to repaint a turn without replaying events."""

    def __init__(self, event, width, metrics=None):
        data = event.get("data") or {}
        self.event = {"event": event["event"], "timestamp": event.get("timestamp"),
                      "data": {k: data[k] for k in ("text", "response", "transcript", "error") if k in data}}
        self.speaker = PERSONA.current.key
        self.lane_width = width
        self.metrics = metrics
        super().__init__(self.formatted())

    def formatted(self):
        chips = _metrics_line(self.metrics) if self.metrics else None
        return _line(self.event, self.speaker, self.lane_width, chips=chips)


class _Transcript(VerticalScroll):
    """Keep the original messages and timing chips when the lane width changes."""

    def on_resize(self):
        width = self.scrollable_content_region.width
        if width < 1 or width == getattr(self, "_last_width", None):
            return
        self._last_width = width
        at_tail = self.scroll_y >= self.max_scroll_y - 1
        for block in self.query(_Message):
            if block.lane_width != width:
                block.lane_width = width
                block.update(block.formatted())
        if at_tail:
            self.call_after_refresh(self.scroll_end, animate=False)


class ChatPage(Widget):
    """Conversation + direct speak, bus in the Events card.

    Keys: Enter sends · e events (hide card) · y copy reply ·
    ↑↓ scroll the transcript · shift+E raw syslog (app binding)."""

    # Focusable page (not Input): smoke presses digit keys with the page
    # focused — Input would swallow them as text. Tab cycle = the input
    # only (the log sets can_focus=False in compose).
    can_focus = True

    BINDINGS = [
        ("slash", "compose_message", "Type"),
        ("e", "toggle_events", "events"),
        ("y", "copy_reply", "copy reply"),
        ("up", "scroll_log(-1)", "scroll up"),
        ("down", "scroll_log(1)", "scroll down"),
        # Enter on the PAGE: send what the field holds, else open it.
        # The field submits on its own Enter (the Input's own binding) —
        # this one only runs while the page has the focus.
        ("enter", "chat_enter", "Send"),
    ]

    def compose(self) -> ComposeResult:
        # max_lines=SCROLLBACK: gentle keep-last-400 trim (module doc).
        with Horizontal(id="chat-body"):
            with Vertical(id="chat-main"):
                # Kit F2: the transcript is a scroll of per-message
                # widgets (kit pages.py: a VerticalScroll of Message
                # widgets), NOT one append-only log. A widget per block
                # is what lets the late VoiceLoopComplete AMEND her last
                # message — the latency chips belong in its header, the
                # way the kit draws them.
                log = _Transcript(id="chat-log")
                log.can_focus = False  # view-only scrollback; Tab → input
                yield log
                # Item-1: live turn-state line — listening→hearing→
                # thinking→speaking, updated in place every poll (the log
                # stays a transcript).
                yield Static("", id="chat-turn")
                with Composer(id="chat-bar"):
                    yield Input(placeholder=HINTS[0], id="chat-input")
                    yield Static("", id="chat-submit", classes="send-action")
            # Kit F2: the Events card — the humanised bus (conversation
            # lives in the transcript). Fed by _poll from the same ring.
            with Vertical(id="chat-rail", classes="card") as rail:
                yield Static("", id="chat-events")
            rail.border_title = "Live events"
            rail.border_subtitle = "E hide  ·  Shift+E raw"

    def on_mount(self) -> None:
        _sync_palette(self.app)
        from .. import cadence
        self._last_id = 0
        self._seen = deque(maxlen=64)   # fingerprint ring ≥ engine's 50
        self._welcome = None
        self._pending_reply = False      # F2 ordering: ReplyText → VLC dedupe
        # her last message (widget, persona, ts, body) — the late
        # VoiceLoopComplete amends it with the latency chips
        self._last_her = None
        # the live caption (kit PartialLine) — a widget in the transcript
        # scroll, always the LAST item, updated in place
        self._caption = None
        self._hint_i = 0
        # Kit F2 state: Events card rows + cached render, her last reply
        # (y copy), the hearing caption's previous partial (two-tone split).
        self._card_rows: deque = deque(maxlen=EVENT_ROWS)
        self._card_cached = ""
        self._events_on = True
        self._events_override: bool | None = None
        self.sync_shell_layout()
        self._last_reply = ""
        self._last_partial = ""
        # Item-1: turn state machine (listening→thinking→speaking→idle)
        self._turn_active = False      # a turn is in flight
        self._turn_start = 0.0         # wall time the turn opened
        self._llm_done = False         # LLM finished (text is out)
        self._turn_cached = ""         # last rendered state-line text
        self._welcome = Static(self._welcome_text(), id="chat-welcome")
        self.query_one("#chat-log").mount(self._welcome)
        self._turn_refresh(time.time())
        self._render_card()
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
        if not self.display or self.query_one("#chat-input", Input).has_focus:
            return
        self._hint_i = (self._hint_i + 1) % len(HINTS)
        self.query_one("#chat-input", Input).placeholder = HINTS[self._hint_i]

    def _sys(self, msg: str, glyph: str = "○",
             color: str | None = None) -> None:
        self._append(Text.assemble((f"{glyph} ", color or _C_FAINT), (msg, _C_MUTED)))

    def _welcome_text(self):
        text = Text(justify="center")
        text.append("✦  Start a conversation", style="bold " + _C_CYAN)
        text.append("\n\nPress / to type a message or describe a task.", style=_C_MUTED)
        text.append("\n\nF9", style="bold " + _C_LAV)
        text.append("  Activity     ", style=_C_MUTED)
        text.append("F11", style="bold " + _C_LAV)
        text.append("  Power     ", style=_C_MUTED)
        text.append("?", style="bold " + _C_LAV)
        text.append("  Help", style=_C_MUTED)
        return text

    def _log_width(self) -> int:
        """Transcript content width in cells (inside border + padding).

        Layout size when the page has been laid out; computed fallback
        for the frozen harness, where the chat page is display-flipped
        and polled before its first layout pass (size would read 0 and
        every block would render in the unlanned form).
        chat-main = page − rail 46 − 1 gutter; the log loses 6 horizontal
        padding inside it (theme.tcss: borderless convo, 0 3)."""
        w = self.query_one("#chat-log").scrollable_content_region.width
        if w > 0:
            return w
        return max(0, self.app.size.width - 53)

    def _main_width(self) -> int:
        """chat-main width — the partial-caption band spans the full
        column (kit `.msg.partial` has margin-left only)."""
        w = self.query_one("#chat-main").content_size.width
        if w > 0:
            return w
        return max(0, self.app.size.width - 47)

    def _caption_block(self, committed: str, provisional: str) -> Text:
        """Kit PartialLine: `▎ ◉ hearing  live` over the two-tone text
        in the you lane on the secondary 6% band (`.msg.partial`).

        Painted in the transcript's content frame (_LOG_X) so the live
        caption lines up with the `▎ you` blocks above it; the band runs
        out to the content's right edge (partial has no margin-right).
        The band starts at the bar (margin-left is page bg in the kit),
        so `_lane_fill` spans from `left`, never the Text's base style.
        The kit's `border-left` spans the whole PartialLine, so the bar
        repeats on the body row."""
        bg = theme.blend(_C_CYAN, _C_BG, .06)
        # the caption now lives INSIDE the transcript (kit PartialLine),
        # so it is painted in the log's own frame — no _LOG_X offset
        # (that inset belongs to #chat-turn, which sits outside the log)
        left = _YOU_X
        end = max(left, self._log_width())
        head = Text(" " * left)
        head.append("▎ ", style=f"{_C_CYAN} on {bg}")
        head.append("◉ hearing", style=f"bold {_C_CYAN} on {bg}")
        head.append("  live", style=f"{_C_FAINT} on {bg}")
        _lane_fill(head, end, bg, start=left)
        body = Text(" " * left)
        body.append("▎ ", style=f"{_C_CYAN} on {bg}")
        body.append(committed)
        body.append(provisional, style=f"italic {_C_MUTED}")
        body.append("▍", style=_C_CYAN)
        _lane_fill(body, end, bg, start=left)
        out = Text()
        out.append_text(head)
        out.append("\n")
        out.append_text(body)
        return out

    def _block(self, log, line: Text | _Message):
        """Mount one conversation block; blocks are back-to-back.

        kit app.tcss says `.msg { margin-bottom: 1 }`, but `.msg.you` and
        `.msg.her` set `margin-left/right` in a more specific rule and
        Textual 8's cascade replaces the WHOLE margin spacing from the
        winning rule — so the kit (and the reference PNG) renders with
        bottom=0. Verified in the kit's exported SVG: every block starts
        on the row after the previous body.

        One WIDGET per block (kit F2): the kit's transcript is a
        VerticalScroll of Message widgets, and a widget is what lets the
        late VoiceLoopComplete amend her last message with the latency
        chips in its header."""
        at_bottom = log.scroll_offset.y >= log.max_scroll_y - 1
        if self._welcome is not None:
            self._welcome.remove()
            self._welcome = None
        st = line if isinstance(line, _Message) else Static(line)
        if self._caption is not None:
            # the live caption stays the LAST item (kit: the PartialLine
            # follows the last message)
            log.mount(st, before=self._caption)
        else:
            log.mount(st)
        self._trim(log)
        if at_bottom:
            # stay pinned to the tail (what RichLog's auto_scroll did)
            self.call_after_refresh(self._scroll_tail)
        return st

    def _append(self, line: Text) -> None:
        """A plain transcript line (status, syslog, offline notice)."""
        log = self.query_one("#chat-log")
        self._block(log, line)

    def _trim(self, log) -> None:
        """Gentle keep-last-N trim — the old RichLog max_lines policy."""
        kids = list(log.children)
        if len(kids) > SCROLLBACK:
            for k in kids[:len(kids) - SCROLLBACK]:
                k.remove()

    def _set_caption(self, line: Text | None) -> None:
        """The live caption (kit PartialLine) as the transcript's last
        item — mounted while she is hearing you, removed when she is
        not, and updated in place while it lives."""
        log = self.query_one("#chat-log")
        if self._welcome is not None:
            self._welcome.display = line is None
        if line is None:
            if self._caption is not None:
                self._caption.remove()
                self._caption = None
            return
        if self._caption is None:
            # no id: the widget is replaced when the state flips, and a
            # re-used id would collide with the removal still in flight
            self._caption = Static(line, classes="chat-caption")
            log.mount(self._caption)
        else:
            self._caption.update(line)

    def _scroll_tail(self) -> None:
        with suppress(Exception):
            self.query_one("#chat-log").scroll_end(animate=False)

    def _clear_transcript(self) -> None:
        """Drop every block (the old RichLog.clear())."""
        log = self.query_one("#chat-log")
        for k in list(log.children):
            k.remove()
        self._welcome = None
        self._last_her = None
        # the live caption (kit PartialLine) — a widget in the transcript
        # scroll, always the LAST item, updated in place
        self._caption = None

    def _amend_her(self, metrics: dict) -> bool:
        if self._last_her is None:
            return False
        self._last_her.metrics = metrics
        self._last_her.update(self._last_her.formatted())
        return True

    def refresh_theme(self):
        # Only recolor mounted conversation blocks. Never re-consume events,
        # reset the transcript, or move a reader to the latest message.
        _sync_palette(self.app)
        if self._welcome is not None:
            self._welcome.update(self._welcome_text())
        for message in self.query(_Message):
            message.update(message.formatted())
        self._card_key = None
        self._card_cached = self._turn_cached = ""
        self._render_card()
        if self.display:
            self._turn_refresh(time.time())

    def _push_card(self, ev: dict, kind: str, color: str,
                   detail: str) -> None:
        """Add a humanised bus row; consecutive identical kinds fold into
        one row with the newest detail (kit F2: `config … · ×8`)."""
        ts = _ts(ev)
        rows = self._card_rows
        color = next((role for role, ink in _P.items() if ink == color), color)
        if rows and rows[-1][1] == kind:
            # the row keeps the time it FIRST appeared (the kit's folded
            # config row is stamped 24:58 — the first of its eight) and
            # carries the newest detail
            rows[-1] = (rows[-1][0], kind, color, detail, rows[-1][4] + 1)
        else:
            rows.append((ts, kind, color, detail, 1))

    def _render_card(self) -> None:
        """Skip formatting when the visible rows and viewport are unchanged.
        `no_wrap` + ellipsis (kit EventList): a long sysmon/probe detail
        is cropped at the card edge instead of wrapping a second line."""
        events = self.query_one("#chat-events", Static)
        width = max(1, events.size.width or 42)
        count = max(1, events.size.height or EVENT_ROWS)
        rows = tuple(self._card_rows)[-count:]
        key = (width, count, rows)
        if getattr(self, "_card_key", None) == key:
            return
        self._card_key = key
        t = Text(no_wrap=True, overflow="ellipsis")
        if not self._card_rows:
            t.append("No recent events", style=_C_FAINT)
        for ts, kind, color, detail, n in rows:
            if t:
                t.append("\n")
            counter = f" · ×{n}" if n > 1 else ""
            head = f"{ts[3:] if ts else '--:--'} "
            label = f"{kind:<8} "
            room = max(0, width - cell_len(head + label + counter))
            message = Text(" ".join(str(detail).split()), style=_C_MUTED)
            message.truncate(room, overflow="ellipsis")
            t.append(head, style=_C_FAINT)
            t.append(label, style=f"bold {_P.get(color, color)}")
            t.append_text(message)
            t.append(counter, style=_C_FAINT)
        self._card_cached = t.plain
        events.update(t)

    def _poll(self) -> None:
        if not self.display:
            return  # hidden page — don't poll or render
        _sync_palette(self.app)
        log = self.query_one("#chat-log")
        w = self._log_width()
        payload = STORE.get("events") or {}
        if not payload:
            self._turn_refresh(time.time())
            self._render_card()
            return
        events = payload.get("events", [])
        # P8.7: restart-safe dedupe; `seen` covers the live engine's
        # id-less ring (see new_events) so polls never double-render.
        fresh, self._last_id = new_events(events, self._last_id, self._seen)
        if not fresh:
            self._turn_refresh(time.time())
            self._render_card()
            return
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
                # F1/T4-001: this flag means "a ReplyText already went out
                # for the turn in flight". VoiceLoopComplete must READ it
                # before clearing (the branch below dedupes her text); it
                # clears at the end of that branch. VoiceLoopError has no
                # VLC branch, so it clears here — otherwise it would leak
                # into the next turn's VLC and swallow its text.
                if name == "VoiceLoopError":
                    self._pending_reply = False
            # Kit F2: the transcript is conversation-only — every other
            # ring event (SpeechDetected, syslog, config …) is humanised
            # into the Events card instead of interleaving dim rows. The
            # raw ring stays one key away (shift+E, app.action_debug_dump).
            if name not in _TRANSCRIPT_EVENTS:
                row = _event_row(ev)
                if row is not None:
                    self._push_card(ev, *row)
                continue
            if name == "ChatText":
                self._block(log, _Message(ev, w))
                continue
            if name == "ReplyText":
                # F2 ORDERING: her text, rendered the moment the LLM
                # finished — before TTS. The late VoiceLoopComplete for
                # this turn then prints only the latency chips.
                data = ev.get("data") or {}
                self._pending_reply = True
                self._last_reply = _clean_reply(data.get("text") or "")
                widget = self._block(log, _Message(ev, w))
                # remember it: the turn's metrics arrive later and amend
                # this very block with the chips (kit F2 header)
                self._last_her = widget
                continue
            if name == "VoiceLoopComplete":
                # F2 ORDERING: her text renders the moment the LLM
                # finishes (ReplyText, when the engine emits it — it
                # does NOT on the text-input path); the late
                # VoiceLoopComplete then contributes only the latency
                # chips instead of repeating the text.
                data = ev.get("data") or {}
                metrics = {key: data[key] for key in ("stage_ms", "latency") if key in data}
                chips = _metrics_line(metrics)
                resp = _clean_reply(data.get("response") or "")
                if not self._pending_reply:
                    # No ReplyText for this turn: the engine answered
                    # without one (the text path), or the turn was never
                    # answered (a voice-path turn — those words are the
                    # USER's, and they must never sit under her name).
                    if resp:
                        self._last_reply = resp
                    if resp or data.get("transcript"):
                        widget = self._block(log, _Message(ev, w, metrics))
                    else:
                        self._push_card(ev, "turn", _C_FAINT, "no transcript or reply")
                    # only a block that carries HER reply can be amended
                    # with the chips later
                    self._last_her = widget if resp else None
                # Barge-in frame: the engine publishes `aborted` on turns
                # the user interrupted (voice_loop result → VLC payload).
                # Without it the transcript showed a normal, mysteriously
                # truncated reply. Absent key on old engines = False.
                if data.get("aborted"):
                    self._append(Text.assemble(
                        ("⏹ ", _C_AMBER),
                        ("interrupted — she stopped mid-reply", _C_FAINT)))
                if chips is not None and self._pending_reply:
                    # The kit inlines the chips on her message HEADER. Her
                    # text lands before the metrics (the turn completes
                    # after TTS), so the block is re-rendered now that the
                    # numbers are known — the text never moves.
                    if not self._amend_her(metrics):
                        # no block to amend (a turn the engine reported
                        # without a reply event) — fall back to a chips
                        # line in her lane
                        row = Text("▎ ", style=_C_PINK)
                        row.append_text(chips)
                        _lane_fill(row, w - _HER_MARGIN, _C_SURFACE)
                        self._append(row)
                self._pending_reply = False
                continue
            # VoiceLoopError
            self._block(log, _Message(ev, w))
        self._turn_refresh(time.time())
        self._render_card()
        # no scroll_end call: RichLog auto_scroll pins the tail while
        # we're at the bottom, and leaves you alone when scrolled up.

    def _turn_refresh(self, now: float) -> None:
        """Item-1: visible turn state machine as a live one-line state.

        listening → (gate truth) hearing you → thinking → speaking,
        with the LLM-done moment and a T+ tick while thinking. Re-derived
        from engine truth every poll; the #chat-turn Static updates in
        place, so the transcript log stays a transcript (no flicker, no
        log flooding). The hearing state carries the live two-tone
        caption (kit F2): the prefix that survived the previous partial
        is committed (plain), the fresh tail provisional (italic muted)
        + cyan `▍` — the split is heuristic (_caption_split), the stats
        carry only the whole partial. Mirrors the dash panel's gate-truth
        treatment (vad_gate.is_speech from /debug/wake), degrading to the
        stats.vad confidence heuristic when no gate data arrives.
        """
        from ..activity_view import active,view,phase_label,elapsed
        sample, gate = STORE.voice_sample()
        stats = sample.value or {}
        if STORE.get("core_up") is False or not stats or STORE.sample_age("stats") > 6:
            self._last_partial = ""
            self._set_caption(None)
            text, color = (("× Voice loop offline · F6 diagnostics", _C_ROSE)
                           if STORE.get("core_up") is False else
                           ("○ Voice signal lost · F6 diagnostics", _C_AMBER)
                           if stats else ("○ Waiting for voice status", _C_MUTED))
            self._set_turn_line(Text(" " * _LOG_X + text, style=color))
            return
        av=view(stats)
        task=active(av)
        asleep=bool(av and not av.get("stale") and av.get("assistant",{}).get("sleeping"))
        tts = STORE.playing(stats)
        if not gate.get("vad_gate") and stats.get("vad_gate"):
            gate = stats
        in_speech = bool((gate.get("vad_gate") or {}).get("is_speech"))
        gate_present = bool(gate.get("vad_gate") or stats.get("vad_gate"))
        hearing = (in_speech if gate_present
                   else _f((stats.get("vad") or {}).get("confidence")) > 0.5)
        if tts:
            self._set_caption(None)
        from ..power import input_block, voice_state
        power_state = voice_state(stats)
        blocked = input_block(stats)
        if power_state and (not tts or power_state[0] in ("Locked", "Switching")):
            self._set_caption(None)
            line = Text(" " * _LOG_X + "☾ " + " · ".join(power_state), style=_C_LAV)
        elif self._turn_active and not self._llm_done and tts:
            # Interleaved truth: TTS is speaking the first sentences while
            # the LLM is still generating the rest.
            line = Text.assemble(
                (" " * _LOG_X + "✧ thinking ", _C_LAV),
                ("· ", _C_FAINT),
                ("♪ speaking…", _C_PINK))
        elif tts:
            line = Text(" " * _LOG_X + "♪ speaking…", style=_C_PINK)
        elif asleep:
            self._set_caption(None)
            line=Text(" " * _LOG_X + "☾ sleeping · say or type Moonlight wake up",style=_C_LAV)
        elif task:
            self._set_caption(None)
            line=Text(" " * _LOG_X + f"◉ {phase_label(task)} · {task.get('label','')} · T+{elapsed(task,now):.1f}s",style=_C_LAV)
        elif self._turn_active and not self._llm_done:
            self._set_caption(None)
            turn_elapsed = max(0.0, now - self._turn_start)
            line = Text.assemble(
                (" " * _LOG_X + "✧ thinking… ", _C_LAV),
                (f"T+{turn_elapsed:.1f}s", _C_FAINT))
        elif blocked:
            self._set_caption(None)
            label = "microphone paused" if blocked[0] == "Mic paused" else blocked[0]
            line = Text(" " * _LOG_X + "○ " + label + " · " + blocked[1], style=_C_MUTED)
        elif hearing:
            partial = str((stats.get("live_asr") or {})
                          .get("last_partial") or "").strip()
            committed, provisional = _caption_split(self._last_partial,
                                                    partial)
            self._last_partial = partial
            # the two-tone live caption is the kit's PartialLine — it
            # lives IN the transcript, as the last item, and it IS the
            # hearing readout. The state line below stays empty while the
            # caption is up, so the state is never announced twice.
            self._set_caption(self._caption_block(committed, provisional))
            line = Text("")
        elif stats.get("post_wake"):
            line = Text(" " * _LOG_X + "… processing turn", style=_C_MUTED)
            self._set_caption(None)
        else:
            line = _idle_turn_line()
            self._set_caption(None)
        if self._caption is None:
            # The caption's history is per-utterance: stale across states.
            self._last_partial = ""
        self._set_turn_line(line)

    def _set_turn_line(self, line):
        if self.size.width:
            line.truncate(max(1, self._main_width()), overflow="ellipsis")
        rendered = line.plain
        if rendered != self._turn_cached:
            self._turn_cached = rendered
            self.query_one("#chat-turn", Static).update(line)

    def sync_shell_layout(self) -> None:
        """Prefer the transcript on compact terminals; honor explicit E toggles."""
        if not hasattr(self, "_events_override"):
            return
        desired = self._events_override
        if desired is None:
            desired = not self.app.has_class("compact")
        self._events_on = desired
        rail = self.query_one("#chat-rail")
        if rail.display != desired:
            rail.display = desired
            self.call_after_refresh(self._render_card)

    def action_compose_message(self):
        self.query_one("#chat-input", Input).focus()

    def action_toggle_events(self) -> None:
        """Show or hide Events, without letting a later resize undo the choice."""
        self._events_override = not self._events_on
        self.sync_shell_layout()

    async def action_chat_enter(self) -> None:
        """Enter on the PAGE: send what the field holds, else open it.

        The field submits on its own Enter (the Input's own binding) —
        this only runs while the PAGE has the focus, which is where the
        page's other keys live.

        The page keeps the focus by default (like the dash and the
        memory page): a focused Input DELETES every printable-key
        binding from the chain above it (Input.check_consume_key), so
        the "e events" and "y copy reply" chips were dead the moment
        the field took the focus — and the kit's own F2 frame shows an
        UNFOCUSED field, so this is the kit's shape too.
        """
        with suppress(Exception):
            field = self.query_one("#chat-input", Input)
            if field.has_focus:
                return
            if (field.value or "").strip():
                await field.action_submit()
            else:
                field.focus()

    def action_copy_reply(self) -> None:
        """Kit F2 `y`: her last reply → clipboard (OSC52 — the terminal
        forwards it; works over SSH, no pbcopy/xclip hop)."""
        if not self._last_reply:
            self.app.flash("no reply to copy yet")
            return
        self.app.copy_to_clipboard(self._last_reply)
        self.app.flash("reply copied")

    def action_scroll_log(self, step: int) -> None:
        """Kit F2 ↑↓: scroll the transcript from the page (the log is not
        focusable — Tab owns the input)."""
        log = self.query_one("#chat-log")
        (log.scroll_up if step < 0 else log.scroll_down)(animate=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "chat-input":
            return
        composer = self.query_one(Composer)
        text = composer.take_submission(event)
        if text is None:
            return
        # ── B5: slash commands (local logic; engine commands POST /chat) ──
        if text == "/help":
            self._append(Text.from_markup(
                "[b]commands[/b]\n"
                f"  [{_C_FAINT}]/help[/]    this list\n"
                f"  [{_C_FAINT}]/power[/]   status · save · balanced · boost · stt/tts/llm on/off\n"
                f"  [{_C_FAINT}]/lock[/]    followed by your unlock phrase · /unlock to resume\n"
                f"  [{_C_FAINT}]/persona[/] jarvis · cat · default (session only)\n"
                f"  [{_C_FAINT}]/persona[/] show · /persona <moonlight|"
                "zero_two> set\n"
                f"  [{_C_FAINT}]/mute[/]     toggle outbound audio\n"
                f"  [{_C_FAINT}]/memory[/]   what she remembers (live)\n"
                f"  [{_C_FAINT}]/clear[/]    clear transcript"))
            return
        if text == "/persona" or text.startswith("/persona "):
            # one persona code path: PERSONA engine (persist + crossfade +
            # engine /config notify) — the page keeps no drifting copy.
            from ..power import persona_command, live_power
            want = text[9:].strip().lower()
            request = persona_command(text)
            if not want:
                preset = live_power().get("persona", "default")
                self._append(Text(
                    f"{STATUS_GLYPH['idle']} persona is {PERSONA.current.key} · session style {preset}"))
            elif request:
                composer.send(ENGINE, request, speak=not getattr(self.app, "_muted", False))
            elif want not in PERSONAS:
                # user text → Text object, never a markup string
                self._append(Text.assemble(
                    ("▲ ", _C_AMBER),
                    (f"unknown persona {want!r} — jarvis | cat | cat off | default | mi | moonlight | zero_two",
                     _C_MUTED)))
            else:
                # PERSONA.set does file persist + engine /config POST
                # (2s timeout) — off the UI thread; the ack lands async.
                self._persona_worker(want)
            return
        if text == "/mute":
            # Shared with the dashboard: one outbound-audio flag on the app.
            muted = not getattr(self.app, "_muted", False)
            setter = getattr(self.app, "set_outbound_muted", None)
            if callable(setter):
                setter(muted, announce=False)
            else:
                self.app._muted = muted
            state = "muted" if muted else "voice on"
            glyph = STATUS_GLYPH["warn"] if muted else STATUS_GLYPH["ok"]
            self._append(Text(f"{glyph} {state}"))
            return
        if text == "/memory":
            # live /memory read (2s HTTP) — off the UI thread
            self._memory_worker()
            return
        if text == "/clear":
            self._clear_transcript()
            self._append(Text(
                f"{STATUS_GLYPH['idle']} transcript cleared"))
            return
        # ChatText in the engine event stream remains the source of the echo.
        composer.send(ENGINE, text, speak=not getattr(self.app, "_muted", False))

    @work(thread=True, exclusive=True)
    def _persona_worker(self, want: str) -> None:
        """/persona <key> — PERSONA.set POSTs /config (2s) off the UI thread."""
        try:
            PERSONA.set(want)
        except OSError as exc:
            state = "save result unconfirmed" if getattr(exc,"committed",False) else "save failed"
            self.app.call_from_thread(
                self._append, Text(f"✗ Persona {state}. Review the current preference before retrying."))
            return
        self.app.call_from_thread(
            self._append,
            Text(f"{STATUS_GLYPH['ok']} persona → {PERSONA.current.key}"))

    @work(thread=True, exclusive=True)
    def _memory_worker(self) -> None:
        """/memory — 2s HTTP read rendered off the UI thread."""
        mem = STORE.ensure("memory") or {}
        if mem:
            keys = [(k, v) for k, v in mem.items()
                    if not isinstance(v, (dict, list))]
            body = "  ".join(f"{k}={v}" for k, v in keys[:8]) \
                or "(empty)"
            line = Text.assemble(("◉ ", _C_MINT),
                                 ("memory — ", _C_MUTED),
                                 (body, ""))
        else:
            line = Text.assemble(("✗ ", _C_ROSE),
                                 ("memory — engine offline", _C_MUTED))
        self.app.call_from_thread(self._append, line)
