"""F2 Chat & personas — transcript pane over the engine event log (v1 parity).

Data: GET /events → engine ring buffer (ChatText, VoiceLoopComplete,
VoiceLoopError …). Enter sends via POST /chat (speak in background).
/persona switches the outbound persona; /mute stops outbound audio.

Scrollback cap: the RichLog keeps the last SCROLLBACK (400) rendered
lines — a gentle trim where the oldest lines fade out first. Nothing is
re-fetched or re-rendered; the widget just forgets lines past the cap.
"""
from __future__ import annotations

import os
from collections import deque

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widget import Widget
from textual.widgets import Input, RichLog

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


def new_events(events: list, last_id: int,
               seen: deque | None = None) -> tuple[list, int]:
    """P8.7: restart-safe event dedupe (dash EventFeed parity).

    Id path: events carrying a monotonic `id` drop against the watermark;
    an id regress means the engine restarted (ring ids reset, start over).

    The LIVE engine emits no ids (main.py log_event → {event,timestamp,
    data}), which used to make every poll return the whole ring as
    "fresh" and re-render it. Callers that pass a `seen` deque (maxlen ≥
    ring size) get fingerprint dedupe for id-less events instead:
    (event, timestamp) pairs already shown are dropped; entries fall out
    of the deque naturally once the ring has rotated past them.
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
            fresh.append(ev)  # no ids, no seen → passthrough
            continue
        fp = (ev.get("event"), ev.get("timestamp"))
        if fp not in seen:
            seen.append(fp)
            fresh.append(ev)
    return fresh, hi


def _line(ev: dict, persona_key: str) -> Text:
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
    if name == "VoiceLoopComplete":
        p = PERSONAS.get(persona_key, PERSONAS["moonlight"])
        body = data.get("response") or data.get("transcript") or ""
        bits = [(f"{p.glyph} {p.key}  ", p.accent), (body, "")]
        lat = data.get("latency")
        if lat:
            bits.append((f"  {lat * 1000:.0f}ms", theme.DIM))
        return Text.assemble(*bits)
    if name == "VoiceLoopError":
        return Text.assemble(("✗ ", theme.FAILED),
                             (data.get("error") or "", theme.MUTED))
    misc = " ".join(f"{k}={v}" for k, v in list(data.items())[:2])
    return Text(f"· {name} {misc[:60]}", style=theme.DIM)


class ChatPage(Widget):
    can_focus = True
    """Transcript of engine events + direct speak. Keys: Enter sends."""

    def compose(self) -> ComposeResult:
        # max_lines=SCROLLBACK: gentle keep-last-400 trim (module doc).
        log = RichLog(id="chat-log", markup=True, highlight=False,
                      wrap=True, max_lines=SCROLLBACK)
        log.can_focus = False  # view-only scrollback; Tab must reach input
        yield log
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
        self._hint_i = 0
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
            speaker = ("you" if name == "ChatText"
                       else "companion" if name == "VoiceLoopComplete"
                       else "sys")
            if speaker == "you" and self._last_speaker not in (None, "you"):
                log.write(_SEP)   # subtle break between turns
            log.write(_line(ev, PERSONA.current.key))
            self._last_speaker = speaker
        # no scroll_end call: RichLog auto_scroll pins the tail while
        # we're at the bottom, and leaves you alone when scrolled up.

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
                PERSONA.set(want)  # no-op ack if already active
                log.write(f"{STATUS_GLYPH['ok']} persona → "
                          f"{PERSONA.current.key}")
            return
        if text == "/mute":
            self._muted = not self._muted
            state = "muted" if self._muted else "voice on"
            glyph = STATUS_GLYPH["warn"] if self._muted else STATUS_GLYPH["ok"]
            log.write(f"{glyph} {state}")
            return
        if text == "/memory":
            # live /memory read (same 2s-timeout HTTP as the poll path)
            try:
                mem = ENGINE.memory() or {}
                keys = [(k, v) for k, v in mem.items()
                        if not isinstance(v, (dict, list))]
                body = "  ".join(f"{k}={v}" for k, v in keys[:8]) \
                    or "(empty)"
                log.write(Text.assemble(("◉ ", theme.HEALTHY),
                                         ("memory — ", theme.MUTED),
                                         (body, "")))
            except EngineOffline:
                log.write(Text.assemble(("✗ ", theme.FAILED),
                                         ("memory — engine offline",
                                          theme.MUTED)))
            return
        if text == "/clear":
            log.clear()
            self._last_speaker = None
            log.write(f"{STATUS_GLYPH['idle']} transcript cleared")
            return
        # user echo arrives via the poll (ChatText) — the engine ring is
        # the single source of truth for the transcript
        try:
            ENGINE.chat(text, persona=PERSONA.current.key,
                        speak=not self._muted, wait=False)
        except EngineOffline:
            log.write(f"{STATUS_GLYPH['err']} send failed — engine "
                      f"offline")
