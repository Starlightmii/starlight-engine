"""Degenerate LLM output guard (2026-10-18).

Measured live: MiniCPM5-2B returned a literal "``" for short zero_two
queries; the runner saw zero sentences, played nothing and the user heard
the apology ("I'm sorry, I couldn't generate a response right now").
llm_stream_guarded holds the first chunks back until real text appears and
retries once when the whole reply was non-lexical.
"""
import os
import sys
import unittest
from unittest.mock import patch

VOICE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, VOICE)

import voice_loop  # noqa: E402


class TestDegenerateRetry(unittest.TestCase):
    def setUp(self):
        self.orig = voice_loop.llm_stream
        legacy = patch("brain.universal.enabled", return_value=False)
        legacy.start()
        self.addCleanup(legacy.stop)

    def tearDown(self):
        voice_loop.llm_stream = self.orig

    def _fake(self, chunks):
        def gen(*a, **k):
            for c in chunks:
                yield c
        return gen

    def test_normal_stream_passes_through_in_order(self):
        voice_loop.llm_stream = self._fake(["He", "llo", "!"])
        out = "".join(voice_loop.llm_stream_guarded("hi", "moonlight"))
        self.assertEqual(out, "Hello!")

    def test_degenerate_reply_is_retried_once(self):
        calls = {"n": 0}

        def gen(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                yield "``"
            else:
                yield "Hello darling."

        voice_loop.llm_stream = gen
        out = "".join(voice_loop.llm_stream_guarded("why", "zero_two"))
        self.assertEqual(calls["n"], 2)
        self.assertEqual(out, "Hello darling.")

    def test_double_degenerate_flushes_the_text(self):
        calls = {"n": 0}

        def gen(*a, **k):
            calls["n"] += 1
            yield "``"

        voice_loop.llm_stream = gen
        out = "".join(voice_loop.llm_stream_guarded("why", "zero_two"))
        self.assertEqual(calls["n"], 2, "at most one retry")
        self.assertEqual(out, "``", "second sample must surface, not vanish")

    def test_empty_stream_is_retried_once(self):
        calls = {"n": 0}

        def gen(*a, **k):
            calls["n"] += 1
            return
            yield  # pragma: no cover

        voice_loop.llm_stream = gen
        out = "".join(voice_loop.llm_stream_guarded("", "moonlight"))
        self.assertEqual(calls["n"], 2)
        self.assertEqual(out, "")

    def test_leading_emoji_does_not_trigger_retry(self):
        voice_loop.llm_stream = self._fake(["\U0001F60A ", "Hi!"])
        out = "".join(voice_loop.llm_stream_guarded("hi", "moonlight"))
        self.assertEqual(out, "\U0001F60A Hi!")

    def test_retry_gets_a_corrective_nudge(self):
        seen = []

        def gen(text, *a, **k):
            seen.append(text)
            if len(seen) == 1:
                yield "``"
            else:
                yield "Hello."

        voice_loop.llm_stream = gen
        out = "".join(voice_loop.llm_stream_guarded("why", "zero_two"))
        self.assertEqual(out, "Hello.")
        self.assertEqual(seen[0], "why", "first attempt uses the raw text")
        self.assertIn("one short, natural spoken sentence", seen[1])

    def test_soft_fallback_lines_are_in_character(self):
        for p in ("moonlight", "zero_two", "mi"):
            line = voice_loop._soft_fallback(p)
            self.assertTrue(line.strip())
            self.assertNotIn("couldn't generate", line.lower())
            self.assertNotIn("sorry, i couldn't", line.lower())
        self.assertEqual(voice_loop._soft_fallback("nobody"),
                         voice_loop.SOFT_FALLBACK_LINES["moonlight"])


if __name__ == "__main__":
    unittest.main()
