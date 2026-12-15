"""Regression: TTS emotion cues must match WHOLE WORDS.

Bug (2026-10-17): emotion_router's lexicon used substring matching, so the
cue 'ugh' fired inside 'th-ough'. A calm caring line ("I'm feeling steady
right now-...th-ough part of me is resting...") was spoken with the
DISGUSTED reference clip (qiqi_..._Fallen_01.wav, "Don't want to be sealed
back up.") and sounded like garbage. qiqi aliases angry->disgusted, so an
innocent sentence got an angry voice."""
import importlib.util
import os
import unittest

_MODULE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "..", "emotion_router.py")
_spec = importlib.util.spec_from_file_location("emotion_router_under_test",
                                               os.path.normpath(_MODULE))
ER = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ER)


class TestEmotionWordBoundaries(unittest.TestCase):
    def test_cue_inside_word_does_not_fire(self):
        emo, _ = ER.detect(
            "I'm feeling steady right now\u2014vitality 89 is up, though part of "
            "me is resting in Jaipur (Pankaj) and our surroundings are calm. "
            "What would you like to talk about?")
        self.assertIsNone(emo, "'ugh' must not match inside 'though'")

    def test_real_cues_still_fire(self):
        for text, want in (
            ("ugh, that's gross", "disgusted"),
            # step 5c: 'ugh' is phrase-level only now, and one weak cue does
            # not clear MIN_ROUTE_SCORE, so a bare "ugh" must NOT move her
            # voice. This expectation changed on purpose in the step 5 pass.
            ("ugh", None),
            ("ugh, that is absolutely disgusting", "disgusted"),
            ("I'm furious about this garbage, you idiot", "angry"),
            ("I thought you might be through with me", None),
            ("[happy] I did it!", "happy"),
        ):
            emo, _ = ER.detect(text)
            self.assertEqual(emo, want, f"{text!r} -> {emo!r}, want {want!r}")


if __name__ == "__main__":
    unittest.main()
