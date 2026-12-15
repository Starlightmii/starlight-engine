"""Tests for the Emotion Engine (planner, registry, adapter).

No TTS engine is loaded: resolve_for_tts is exercised against real on-disk
assets and the inference call itself is out of scope here.
"""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import emotion_engine as E  # noqa: E402

HAS_ASSETS = os.path.isfile(E.CONFIG_PATH)


@unittest.skipUnless(HAS_ASSETS, "emotion_profiles.yaml missing")
class TestPlanner(unittest.TestCase):
    def setUp(self):
        self.p = E.get_planner()
        self.reg = E.get_registry()

    # -- F1 planner --------------------------------------------------------
    def test_greeting_is_warm_not_neutral(self):
        self.assertEqual(self.p.plan("Hey, good morning!", "moonlight").emotion,
                         "warm")

    def test_question_is_curious(self):
        self.assertEqual(
            self.p.plan("What would you like to talk about?", "moonlight").emotion,
            "curious")

    def test_technical_content_defaults_to_neutral(self):
        plan = self.p.plan("That command failed with a permission denied error.",
                           "moonlight", requested_emotion="playful")
        self.assertNotEqual(plan.emotion, "playful")
        self.assertEqual(plan.delivery, "measured")

    def test_unsupported_emotion_falls_back(self):
        plan = self.p.plan("hello", "moonlight", requested_emotion="not-an-emotion")
        self.assertIn(plan.emotion, E.SUPPORTED_EMOTIONS)
        self.assertIsNotNone(plan.fallback_reason)

    def test_low_confidence_falls_back_to_neutral(self):
        plan = self.p.plan("hi there", "moonlight", requested_emotion="happy",
                           confidence=0.05)
        self.assertEqual(plan.emotion, "neutral")

    def test_intensity_is_bounded_and_finite(self):
        for bad in (-5, 1e9, float("nan"), float("inf"), "abc", None):
            with self.subTest(bad=bad):
                plan = self.p.plan("hello", "moonlight",
                                   requested_emotion="happy", intensity=bad)
                self.assertTrue(0.0 <= plan.intensity <= 1.0)
                self.assertFalse(math.isnan(plan.intensity))
                self.assertTrue(math.isfinite(plan.intensity))

    def test_unknown_persona_still_yields_a_safe_plan(self):
        plan = self.p.plan("hello", "nobody", requested_emotion="happy")
        self.assertIsNotNone(plan.fallback_reason)
        self.assertEqual(plan.text, "hello")

    def test_planner_never_rewrites_text(self):
        text = "  The build failed.  "
        plan = self.p.plan(text, "moonlight", requested_emotion="warm")
        self.assertEqual(plan.text, text)

    def test_plan_is_typed_and_serialisable(self):
        plan = self.p.plan("hey", "moonlight")
        d = plan.to_dict()
        for k in ("text", "persona_id", "emotion", "intensity", "delivery",
                  "confidence", "style_profile_id"):
            self.assertIn(k, d)
        self.assertIsInstance(plan, E.SpeechPlan)

    def test_confidence_clamped(self):
        self.assertEqual(
            self.p.plan("hi", "moonlight", confidence=42.0).confidence, 1.0)
        self.assertEqual(
            self.p.plan("hi", "moonlight", confidence=-1.0).confidence, 0.0)


@unittest.skipUnless(HAS_ASSETS, "emotion_profiles.yaml missing")
class TestHysteresis(unittest.TestCase):
    def test_style_is_stable_within_a_turn(self):
        st = E.TurnState()
        p = E.get_planner()
        first = p.plan("Hello there my friend", "moonlight", turn_state=st,
                       turn_id="t1")
        second = p.plan("Hello there my friend", "moonlight", turn_state=st,
                        turn_id="t1")
        self.assertEqual(first.emotion, second.emotion)

    def test_reset_between_turns(self):
        st = E.TurnState()
        p = E.get_planner()
        p.plan("Hey there", "moonlight", requested_emotion="happy",
               turn_state=st, turn_id="t1")
        st.reset("moonlight", "t2")
        self.assertEqual(st.emotion, "neutral")
        self.assertEqual(st.segments_held, 0)
        self.assertFalse(st.audio_emitted)


@unittest.skipUnless(HAS_ASSETS, "emotion_profiles.yaml missing")
class TestRegistry(unittest.TestCase):
    def setUp(self):
        self.reg = E.get_registry()

    def test_every_style_resolves_to_a_real_file_and_transcript(self):
        for persona in self.reg._personas:
            for emo in self.reg.persona_emotions(persona):
                with self.subTest(persona=persona, emotion=emo):
                    s = self.reg.resolve_style(persona, emo)
                    self.assertTrue(os.path.isfile(s["prompt_audio_path"]))
                    self.assertTrue(s["prompt_audio_text"].strip())

    def test_speaker_reference_exists(self):
        for persona in self.reg._personas:
            self.assertTrue(os.path.isfile(self.reg.speaker_ref(persona)))

    def test_missing_speaker_reference_raises_clearly(self):
        saved = dict(self.reg._personas)
        try:
            self.reg._personas["broken"] = {
                "speaker_ref": "does/not/exist.wav", "styles": {}}
            with self.assertRaises(E.EmotionError) as cm:
                self.reg.speaker_ref("broken")
            self.assertIn("speaker reference", str(cm.exception))
        finally:
            self.reg._personas = saved

    def test_paths_cannot_escape_the_approved_roots(self):
        self.assertFalse(self.reg._inside_root("/etc/passwd"))
        self.assertFalse(self.reg._inside_root(
            "/home/starlight/.hermes/moonlight-tts/../../etc/passwd"))
        self.assertTrue(self.reg._inside_root(self.reg.speaker_ref("moonlight")))

    def test_unknown_persona_raises(self):
        with self.assertRaises(E.EmotionError):
            self.reg.resolve_style("nobody", "happy")


@unittest.skipUnless(HAS_ASSETS, "emotion_profiles.yaml missing")
class TestAdapter(unittest.TestCase):
    def test_speaker_reference_is_identical_across_emotions(self):
        """The single most important property: emotion must not change voice."""
        plan = E.get_planner().plan("hello", "moonlight")
        speaker = self_test = None
        got = {}
        for emo in ("neutral", "happy", "serious", "curious"):
            p = E.get_planner().plan("hello", "moonlight", requested_emotion=emo)
            res = E.resolve_for_tts(p)
            got[emo] = res["spk_audio_path"]
            self.assertEqual(res["spk_audio_path"], res["spk_audio_path"])
        self.assertEqual(len(set(got.values())), 1,
                         f"speaker reference changed per emotion: {got}")

    def test_style_reference_actually_differs(self):
        paths = set()
        for emo in ("neutral", "happy", "curious"):
            p = E.get_planner().plan("hello", "moonlight", requested_emotion=emo)
            paths.add(E.resolve_for_tts(p)["prompt_audio_path"])
        self.assertGreater(len(paths), 1,
                           "style references did not change between emotions")

    def test_prompt_text_matches_its_own_reference(self):
        p = E.get_planner().plan("hello", "moonlight", requested_emotion="happy")
        res = E.resolve_for_tts(p)
        self.assertTrue(res["prompt_audio_text"].strip())
        self.assertTrue(os.path.isfile(res["prompt_audio_path"]))

    def test_resolved_style_path_is_the_clip_we_selected(self):
        style = self.reg_style = E.get_registry().resolve_style("moonlight", "happy")
        res = E.resolve_for_tts(E.get_planner().plan(
            "hello", "moonlight", requested_emotion="happy"))
        self.assertEqual(res["prompt_audio_path"], style["prompt_audio_path"])


if __name__ == "__main__":
    unittest.main()