"""Regression: the TTS model must load ONCE, not on every reply.

THE 12 GB LEAK (2026-10-22). The box ran out of RAM: the gsv-lite TTS
server held 11.5 GiB RSS after 31 hours, the ASR 3.6 GiB, and the whole
machine thrashed (201 MiB free, 117M major faults, 30-65% IO wait).

The cause was NOT a per-load allocation leak. It was an ALIAS
FLIP-FLOP between the two callers of the engine:

  * `/say` canonicalizes the voice first → `ensure_loaded("moonlight")`
  * `/preload` did NOT            → `ensure_loaded("qiqi")`

`_STATE["voices_loaded"]` holds CANONICAL keys, so the cache check
`voice in _STATE["voices_loaded"]` was True for /say and False for
/preload — and the two paths alternated, each unloading the other's
model and loading its own. 1,373 loads in 31 hours (679 moonlight + 678
qiqi), each leaking ~80 MiB of host memory torch never returned.

The fix canonicalizes ONCE, inside `ensure_loaded` — the single choke
point every caller passes through — so every spelling of a voice hits
the same cache key.

These tests pin the INVARIANT, not the implementation: whatever name a
caller uses, the engine must consider the voice already loaded if it
holds that voice. They run without loading a model: `ensure_loaded` is
exercised against a stubbed `_load_voice`/`_canary`.
"""
import importlib.util
import os
import unittest

_MODULE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "..", "lite_server.py")


def _load_module():
    spec = importlib.util.spec_from_file_location("lite_server_under_test",
                                                   os.path.normpath(_MODULE))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestVoiceCacheKeyIsCanonical(unittest.TestCase):
    """The engine must not reload a voice it already holds."""

    def setUp(self):
        self.mod = _load_module()
        self.loaded = []

        def fake_load(voice):
            self.loaded.append(voice)
            return (object(), "/tmp/ref.wav", "ref text")

        def fake_canary(tts, ref, ref_text, voice):
            return {"ok": True, "seconds": 0.1}

        self.mod._load_voice = fake_load
        self.mod._canary = fake_canary
        self.mod._release_previous_voice = lambda keep: None
        self.mod._STATE.update(model=object(), ready=True, voices_loaded=[],
                                current_voice=None, loading=False, error=None)
        self.addCleanup(self._reset)

    def _reset(self):
        self.mod._STATE.update(model=None, ready=False, voices_loaded=[],
                                current_voice=None, loading=False, error=None)

    def test_an_alias_of_a_loaded_voice_is_a_cache_hit(self):
        """`qiqi` and `moonlight` are the SAME voice — one load, not two."""
        self.mod.ensure_loaded("moonlight")
        self.assertEqual(len(self.loaded), 1)

        # the alias must be a cache hit, not a reload
        res = self.mod.ensure_loaded("qiqi")
        self.assertTrue(res.get("cached"),
                        f"qiqi must hit the loaded moonlight: {res}")
        self.assertEqual(len(self.loaded), 1,
                         f"the model was reloaded: {self.loaded}")

    def test_the_loaded_name_is_canonical(self):
        """Loading by alias records the CANONICAL key, so the next
        request from either spelling is a hit."""
        self.mod.ensure_loaded("qiqi")
        self.assertEqual(self.mod._STATE["voices_loaded"], ["moonlight"],
                         "the state must hold the canonical persona key")

    def test_a_different_voice_still_loads(self):
        """The fix must not turn the cache into a permanent hit."""
        self.mod.ensure_loaded("moonlight")
        self.mod.ensure_loaded("zero_two")
        self.assertEqual(len(self.loaded), 2,
                         f"a real voice switch must still load: {self.loaded}")

    def test_the_preload_and_say_paths_agree(self):
        """The two callers that used to disagree must now agree.

        This is the flip-flop itself: /preload asked for "qiqi" and /say
        asked for "moonlight", and the engine reloaded between them.
        """
        self.mod.ensure_loaded("qiqi")     # what /preload did
        self.mod.ensure_loaded("moonlight")  # what /say did
        self.assertEqual(len(self.loaded), 1,
                         f"the two paths must share one cache key: {self.loaded}")

    def test_health_publishes_the_alias_map(self):
        """A caller speaking voice ids needs the server's vocabulary."""
        self.assertTrue(self.mod.VOICE_ALIASES,
                        "the alias map must exist")
        self.assertEqual(self.mod.resolve_voice("qiqi"), "moonlight")
        self.assertEqual(self.mod.resolve_voice("moonlight"), "moonlight")
        self.assertEqual(self.mod.resolve_voice("zero_two"), "zero_two")


if __name__ == "__main__":
    unittest.main()
