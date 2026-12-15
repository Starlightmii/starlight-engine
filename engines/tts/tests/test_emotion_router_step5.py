"""Step 5: emotion routing must be conservative, and never guess on a thin library.

Two separate failures are pinned here.

1. The 'ugh' in 'though' bug: cues matched inside bigger words, so a calm
   caring line was spoken with the DISGUSTED reference clip.
2. Thin coverage: the library stores ONE clip per emotion, so keyword
   routing has nothing real to choose between. auto_emotion must refuse.
"""
import importlib.util
import os
import unittest

_MODULE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "..", "emotion_router.py")
_spec = importlib.util.spec_from_file_location("emotion_router_step5",
                                               os.path.normpath(_MODULE))
ER = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ER)


class TestMustNotRoute(unittest.TestCase):
    """Every one of these must return None. Each contains a word that used to
    fire a cue as a substring."""

    def test_words_that_contain_cues(self):
        cases = [
            "I thought about it.",
            "Though it rained, we walked through the quiet neighbourhood.",
            "That shell was laughing at me.",
            "The terrain was rough enough already.",
            "She had a lovely dark green coat.",
            "It was a great day, surprisingly.",
            "He loves nothing more than a good heart.",
            "I waited again in the quiet.",
        ]
        for text in cases:
            emo, _ = ER.detect(text)
            self.assertIsNone(emo, f"{text!r} routed to {emo!r}")

    def test_the_reported_sentence(self):
        emo, _ = ER.detect(
            "I'm feeling steady right now—vitality 89 is up, though part of "
            "me is resting in Jaipur (Pankaj) and our surroundings are calm. "
            "What would you like to talk about?")
        self.assertIsNone(emo)

    def test_single_weak_cue_does_not_move_her_voice(self):
        # score floor: one cue is not enough
        for text in ("I love this.", "Wait.", "Really?", "Again."):
            emo, _ = ER.detect(text)
            self.assertIsNone(emo, f"{text!r} routed to {emo!r}")


class TestRealEmotionsStillWork(unittest.TestCase):
    def test_phrase_cues_fire(self):
        for text, want in (
            ("ugh, that is absolutely disgusting", "disgusted"),
            ("Ugh. Yuck.", "disgusted"),
            ("[happy] I did it!", "happy"),
            ("I am so furious, you idiot", "angry"),
        ):
            emo, _ = ER.detect(text)
            self.assertEqual(emo, want, f"{text!r} -> {emo!r}, want {want!r}")

    def test_explicit_tag_wins_and_is_stripped(self):
        emo, clean = ER.detect("[sad] I miss you.")
        self.assertEqual(emo, "sad")
        self.assertNotIn("[sad]", clean)

    def test_score_floor_counts_repeated_evidence(self):
        # two independent cues for the same emotion may cross the floor
        emo, _ = ER.detect("It was wonderful. Fantastic and amazing.")
        self.assertIn(emo, ("happy", None))   # allowed, not required


class TestThinLibraryRefusesAutoRouting(unittest.TestCase):
    def setUp(self):
        # Keep coverage tests independent of the installed personal voice library.
        from unittest.mock import patch
        clips = {voice: {"happy": {"path": "fixture.wav", "text": "sample"}}
                 for voice in ("qiqi", "hutao")}
        replacement = patch.object(ER, "_refs", clips)
        replacement.start()
        self.addCleanup(replacement.stop)

    def test_absent_library_has_no_coverage(self):
        ER._refs = {}
        self.assertEqual(ER.clips_for("qiqi", "happy"), 0)
        self.assertFalse(ER.auto_emotion_allowed("qiqi"))


    def test_one_clip_per_emotion_is_not_enough(self):
        self.assertEqual(ER.MIN_REFS_PER_EMOTION, 3)
        self.assertEqual(ER.clips_for("qiqi", "happy"), 1)

    def test_auto_emotion_refused_for_known_voices(self):
        for voice in ("qiqi", "zero_two", "mi"):
            self.assertFalse(ER.auto_emotion_allowed(voice),
                             f"{voice} should refuse auto routing on 1 clip/emotion")

    def test_auto_emotion_would_be_allowed_when_covered(self):
        # guard the logic itself: a voice with 3 clips for an emotion passes
        saved = ER.refs()
        try:
            import types
            fake = {"qiqi": {"happy": {"path": "a", "text": "t"},
                             "sad": {"path": "b", "text": "t"},
                             "angry": [1, 2, 3]}}
            ER._refs = fake
            self.assertEqual(ER.clips_for("qiqi", "angry"), 3)
            self.assertTrue(ER.auto_emotion_allowed("qiqi"))
            self.assertFalse(ER.auto_emotion_allowed("zero_two"))
        finally:
            ER._refs = saved


if __name__ == "__main__":
    unittest.main()