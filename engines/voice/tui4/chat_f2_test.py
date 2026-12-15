"""F2 chat contract tests — the per-message transcript (2026-07-20).

The transcript is a scroll of per-message widgets (the kit's own
design), not one append-only log. That is what lets the turn's metrics
AMEND her last message: the latency chips belong in her message HEADER
(kit goal-02), and the reply text lands before the numbers do.

These tests pin the parts that are easy to break:
  * a turn renders TWO blocks (you + her), never three — the chips are
    an amendment of her block, not a new row;
  * the amended header carries the e2e + the stage chips;
  * the live caption is the transcript's LAST item (kit PartialLine) and
    leaves again when she stops hearing you.
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4.app import StarlightApp  # noqa: E402
from engines.voice.tui4.store import STORE  # noqa: E402

_T0 = 1750000000.0

_TURN = [
    {"event": "ChatText", "timestamp": _T0 + 1,
     "data": {"text": "hey hi"}},
    {"event": "ReplyText", "timestamp": _T0 + 2,
     "data": {"text": "still here."}},
    {"event": "VoiceLoopComplete", "timestamp": _T0 + 3,
     "data": {"transcript": "hey hi", "response": "",
              "latency": 1.184,
              "stage_ms": {"asr_ms": 31, "llm_ttft_ms": 702,
                           "tts_first_sentence_ms": 388}}},
]


def _blocks(page):
    """The transcript's blocks (conversation + the live caption)."""
    log = page.query_one("#chat-log")
    return list(log.children)


def _conv(page):
    """The conversation blocks — the live caption is not one of them."""
    return [b for b in _blocks(page)
            if "chat-caption" not in (b.classes or ())]


def _plain(block):
    r = getattr(block, "renderable", "")
    return r.plain if hasattr(r, "plain") else str(r)


def _feed(pilot, events):
    STORE._set("events", {"events": events}, "test")
    page = pilot.app.query_one("#page-chat")
    page.display = True
    page._poll()


async def _chips_amend():
    app = StarlightApp(no_login=True)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("f2")
        await pilot.pause(0.2)
        page = pilot.app.query_one("#page-chat")
        # 1) the reply arrives (no metrics yet) — ONE her block, no chips
        _feed(pilot, _TURN[:2])
        await pilot.pause(0.1)
        blocks = _conv(page)
        before = len(blocks)
        assert before >= 2, "you + her"
        assert "still here." in _plain(blocks[-1])
        assert "asr" not in _plain(blocks[-1]), "no metrics yet"
        # 2) the metrics land — the SAME block grows the chips, in its
        #    header (kit goal-02: 'zero_two  22:24:15  1.1 s  asr 31 ms …')
        _feed(pilot, _TURN)
        await pilot.pause(0.1)
        blocks = _conv(page)
        assert len(blocks) == before, "the chips amend, they do not add a row"
        head = _plain(blocks[-1])
        assert "still here." in head
        # the headline is the sum of the stages the chip lists
        # (kit F2: 31+702+388 = 1.1 s), so the breakdown adds up
        assert "1.1 s" in head and "asr 31 ms" in head
        assert "llm 702 ms" in head and "tts 388 ms" in head
        # the chips sit on the HEADER line, before the body
        lines = head.splitlines()
        assert "asr 31 ms" in lines[0], lines
        assert "still here." in lines[1], lines
        # Previewing a new palette must keep the mounted reply and chips.
        for name in ("zero-two", "pitch-black", "moonlight"):
            app.theme = name
            await pilot.pause(.08)
            assert blocks == _conv(page)
            assert _plain(blocks[-1]) == head
            spans = blocks[-1].renderable.spans
            assert any(app.current_theme.accent in str(span.style) for span in spans)


async def _caption_last():
    app = StarlightApp(no_login=True)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("f2")
        await pilot.pause(0.2)
        page = pilot.app.query_one("#page-chat")
        stats = dict(STORE.get("stats") or {})
        stats["live_asr"] = {"active": True, "last_partial": "what are you"}
        STORE._set("stats", stats, "test")
        STORE._set("vad_debug", {"vad_gate": {"is_speech": True}}, "test")
        # no conversation yet — she is only HEARING you (the caption's
        # state). A turn in flight would show the thinking line instead.
        STORE._set("events", {"events": []}, "test")
        page.display = True
        page._poll()
        await pilot.pause(0.1)
        blocks = _blocks(page)
        assert blocks, "the transcript has blocks"
        assert "hearing" in _plain(blocks[-1]).lower(), _plain(blocks[-1])
        # she stops hearing you → the caption leaves the transcript
        STORE._set("vad_debug", {"vad_gate": {"is_speech": False}}, "test")
        page._poll()
        await pilot.pause(0.1)
        blocks = _blocks(page)
        assert "hearing" not in _plain(blocks[-1]).lower(), _plain(blocks[-1])


async def _voice_path():
    """A turn she did not answer: the user's own words, in the you lane,
    with the turn's timing — and it must NOT amend the previous reply."""
    app = StarlightApp(no_login=True)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("f2")
        await pilot.pause(0.2)
        page = pilot.app.query_one("#page-chat")
        # 1) an exchange she answered
        _feed(pilot, [{"event": "ChatText", "timestamp": _T0 + 1,
                       "data": {"text": "hey hi"}},
                      {"event": "ReplyText", "timestamp": _T0 + 2,
                       "data": {"text": "still here."}},
                      {"event": "VoiceLoopComplete", "timestamp": _T0 + 3,
                       "data": {"transcript": "hey hi", "response": "",
                                "latency": 1.121,
                                "stage_ms": {"asr_ms": 31,
                                             "llm_ttft_ms": 702,
                                             "tts_first_sentence_ms": 388}}}])
        # 2) a turn with no reply — the voice path
        _feed(pilot, [{"event": "VoiceLoopComplete", "timestamp": _T0 + 9,
                       "data": {"transcript": "I want to make it.",
                                "response": "", "latency": 1.039,
                                "stage_ms": {"asr_ms": 28,
                                             "llm_ttft_ms": 655,
                                             "tts_first_sentence_ms": 301}}}])
        await pilot.pause(0.1)
        blocks = _conv(page)
        # you · her · the heard note
        assert len(blocks) == 3, [ _plain(b) for b in blocks ]
        heard = _plain(blocks[-1])
        # the user's words, in the you lane — never under her name
        assert "heard" in heard.lower(), heard
        assert "I want to make it." in heard, heard
        assert "zero_two" not in heard, heard
        # the turn's own timing rides along
        assert "655 ms" in heard, heard
        # and her earlier reply keeps ITS chips (1.1 s), not this turn's
        her_block = _plain(blocks[1])
        assert "1.1 s" in her_block, her_block
        assert "1.0 s" not in her_block, her_block


def test_voice_path_turn_is_heard_not_amended():
    asyncio.run(_voice_path())


def test_chips_amend_her_block_not_a_new_row():
    asyncio.run(_chips_amend())


def test_live_caption_is_the_last_item_and_leaves():
    asyncio.run(_caption_last())
